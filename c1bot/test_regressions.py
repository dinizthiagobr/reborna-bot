import asyncio
import io
import json
import os
import random
import subprocess
import unittest
from contextlib import asynccontextmanager, redirect_stdout
from pathlib import Path
from queue import Empty, SimpleQueue
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import ANY, AsyncMock, Mock, call, patch

from .__main__ import _parser, _run
from .boundary import BoundaryExitGuard, FarmBoundary, FarmRadius
from .farm import (AGGRO_PRIORITY_MARGIN, DEFAULT_AGGRO_RADIUS, DEFAULT_MONSTER_Z_TOLERANCE, DEFAULT_RETREAT_DISTANCE,
                   DEFAULT_SOCIAL_RADIUS, FarmProfile, FarmReport, FightOutcome, _fight, _loot, _loot_sources,
                   _aggro_safety_radius, _pick_target, _retreat_destination, _retreat_route_is_clear, _retreat_threats,
                   _same_social_name_group, _side_step_after_failed_attack, _wait_for_target, farm)
from .client_agent import build_agent_source
from .client_hooks import WINDOW_LOOKUP
from .client_session import NativeClientEvents, NativeClientSession
from .item_wiki import ItemDetails, ItemWiki, parse_item_page
from .monster_wiki import MonsterDetails, MonsterDrop, MonsterWiki, MonsterWikiError, parse_monster_page
from .paths import (MAX_LEG_DISTANCE, SavedRoute, calibrate_path, load_paths, load_routes, replay_path, save_path,
                    simplify_path, waypoint_distance)
from .panic import disconnect_until_accepted, escape_heading, flee_until_disconnected, panic_trigger
from .scripting import ScriptBot, ScriptError, load_scripts, run_script
from .session import SocialTargetLimit
from .ui import (DEFAULT_FARM_RADIUS, FarmWindow, _load_farm_settings, _load_panic_settings, _load_rest_settings,
                 _load_skill_conditions, _load_skill_priorities, _load_social_settings, _save_farm_settings)
from .ui_inventory import InventoryRow, inventory_rows
from .ui_map import AreaMap
from .ui_runner import (RunActivity, RunCalibrationProgress, RunClientEvent, RunFinished, RunMovementCalibration,
                        RunPanic, RunPanicResumed, RunReady, RunSnapshot, RunWorker)
from .ui_targets import NpcDetails, display_details
from .world import BowAttack, Character, CombatSkill, Drop, MonsterBehavior, Npc, Position, SkillConditions, World


class ScriptedSession:
    def __init__(self):
        position = Position(0, 0, 0)
        self.world = World(Character(1, "Test", position, 1, 100, 100, 50, 50))
        self.world.npcs[2] = Npc(2, 1, position, True)
        self.events = []
        self.movement_boundary = None
        self.movement_ready = True
        self.moving = False
        self.movement_starts = 0
        self.movement_destination = None
        self.sampled_position = None
        self.disconnected = False
        self.disconnect_results = []
        self.sit_requests = 0

    async def observe(self, seconds):
        while self.events:
            self.events.pop(0)()

    async def wait(self, predicate, timeout):
        while self.events and not predicate():
            self.events.pop(0)()

        if not predicate():
            await asyncio.sleep(timeout)

        return predicate()

    async def select(self, object_id, *, force=False):
        if self.disconnected:
            raise ConnectionError("test disconnect")

        self.world.target_id = object_id

    async def attack(self, object_id, *, social_limit=None):
        world = self.world
        hits = world.attacks.get(object_id, 0)
        world.record_attack(world.character.object_id, object_id, True)
        self.events.extend((
            lambda: setattr(world.npcs[object_id], "dead", True),
            lambda: world.deaths.update({object_id: 1}),
            lambda: world.drops.update({3: Drop(3, 57, world.character.position, 8, object_id)}),
        ))

        return hits

    async def pickup(self, object_id):
        drop = self.world.drops[object_id]
        self.world.pickups.add(object_id)
        self.world.inventory[object_id] = (drop.item_id, drop.count)

    async def recover_client_actions(self, selection_failures):
        return False

    async def cancel_target(self, *, force=False):
        self.world.target_id = None

    async def ground_height(self, point):
        return None

    async def request_disconnect(self):
        return self.disconnect_results.pop(0) if self.disconnect_results else False

    async def move_to(self, destination):
        self.events.append(lambda: setattr(self.world.character, "position", destination))

    async def stop_movement(self):
        self.moving = False

    async def stop_farm_movement(self):
        await self.stop_movement()
        await self.cancel_target()

    async def rest(self, sitting):
        if sitting:
            self.sit_requests += 1

            if self.sit_requests == 1:
                return

            self.events.append(lambda: setattr(self.world.character, "hp", 100))

        self.world.sitting = sitting


class RegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_client_events_publish_received_event_names_and_payloads(self):
        notified = []
        events = NativeClientEvents(lambda name, payload: notified.append((name, payload)))
        attack = {"type": "player-update", "reason": "attack-start", "target": {"user": "0x2000"}}
        death = {"type": "npc-death", "user": "0x2000"}

        events.message({"type": "send", "payload": attack}, None)
        events.message({"type": "send", "payload": death}, None)
        await asyncio.sleep(0)

        self.assertEqual(notified, [("attack-start", attack), ("npc-death", death)])

    async def test_cli_inspects_and_farms_without_backend_selection(self):
        session = ScriptedSession()
        session.world.npcs[2].display_id = 20325
        session.world.npcs[2].name = "Kaboo Orc A"

        @asynccontextmanager
        async def attach(*, character, on_waiting):
            self.assertEqual(character, "Test")
            on_waiting()
            yield session

        parser = _parser()
        with patch("c1bot.__main__.connect_client", attach):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(await _run(parser.parse_args(["inspect", "--character", "Test"])), 0)

            self.assertEqual(json.loads(output.getvalue())["nearby_attackable_npc_display_ids"], {"20325": 1})

            session.world.add_npc(Npc(4, 20325, Position(300, 0, 0), True, name="Kaboo Orc A"))
            session.world.add_npc(Npc(5, 20326, Position(20, 0, 0), True, name="Kaboo Orc B",
                                      behavior=MonsterBehavior(social=True)))
            session.attack = AsyncMock(wraps=session.attack)
            options = parser.parse_args(["farm", "--character", "Test", "--target-id", "20325", "--kills", "1",
                                         "--social-radius", "100", "--social-count", "1"])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(await _run(options), 0)

            self.assertEqual(json.loads(output.getvalue())["kills"], 1)
            session.attack.assert_awaited_once_with(4, social_limit=SocialTargetLimit(100, 1, 500, (20326,)))

    async def test_cli_disconnects_after_human_check_or_death(self):
        for reason in ("human-check detected", "character died"):
            with self.subTest(reason=reason):
                session = ScriptedSession()
                report = FarmReport(stop_reason=reason)

                @asynccontextmanager
                async def attach(*, character, on_waiting):
                    on_waiting()
                    yield session

                parser = _parser()
                options = parser.parse_args(["farm", "--target-id", "1"])
                with (patch("c1bot.__main__.connect_client", attach),
                      patch("c1bot.__main__.farm", AsyncMock(return_value=report)),
                      patch("c1bot.__main__.disconnect_until_accepted", AsyncMock()) as disconnect,
                      redirect_stdout(io.StringIO())):
                    self.assertEqual(await _run(options), 1)

                disconnect.assert_awaited_once_with(session)

    async def test_client_can_stop_and_start_on_one_attachment(self):
        session = ScriptedSession()
        session.stop_farm_movement = AsyncMock()
        runs = SimpleQueue()
        attachments = []

        async def observe(_seconds):
            await asyncio.sleep(0.01)

        session.observe = observe

        @asynccontextmanager
        async def attach(*, on_waiting, on_event):
            attachments.append(session)
            on_waiting()
            on_event("attack-start", {"type": "player-update", "reason": "attack-start"})
            yield session

        async def run_farm(active_session, profile, *, report, selected_targets):
            runs.put((active_session, selected_targets(), active_session.world.human_check_pending))

            if profile.kill_limit is None:
                await asyncio.Future()

            report.kills = 1
            report.stop_reason = "kill limit"

            return report

        first = FarmProfile(frozenset({1}), 500, 10, None, 0.55)
        second = FarmProfile(frozenset({2}), 500, 10, 1, 0.55)

        async def next_event(event_type):
            async with asyncio.timeout(3):
                while True:
                    event = await asyncio.to_thread(worker.events.get, True, 2)

                    if isinstance(event, event_type):
                        return event

        with patch("c1bot.ui_runner.connect_client", attach), patch("c1bot.ui_runner.farm", run_farm):
            worker = RunWorker(first)

            try:
                client_event = await next_event(RunClientEvent)
                self.assertEqual(client_event.name, "attack-start")
                self.assertEqual(client_event.payload, {"type": "player-update", "reason": "attack-start"})
                self.assertEqual(await asyncio.to_thread(runs.get, True, 2), (session, first.target_ids, False))
                worker.stop_farming()
                stopped = await next_event(RunReady)
                self.assertEqual(stopped.report.stop_reason, "stopped by operator")
                self.assertEqual(session.stop_farm_movement.await_count, 1)

                worker.begin_farming(second)
                self.assertEqual(await asyncio.to_thread(runs.get, True, 2), (session, second.target_ids, False))
                completed = await next_event(RunReady)
                self.assertEqual(completed.report.kills, 1)
                self.assertEqual(session.stop_farm_movement.await_count, 2)
                self.assertEqual(attachments, [session])
            finally:
                worker.detach()
                finished = await next_event(RunFinished)
                self.assertIsNone(finished.error)

    async def test_script_waits_for_inventory_then_sequences_operations(self):
        session = ScriptedSession()
        stop_farming = AsyncMock()
        run_route = AsyncMock(return_value="destination reached")
        waits = 0

        async def wait(_seconds):
            nonlocal waits
            waits += 1

            if waits == 2:
                session.world.inventory[-57] = (57, 10)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "inventory-route.py"
            path.write_text(
                "ITEM_ID = 57\n"
                "ROUTE = 'Road to town'\n\n"
                "async def main(bot):\n"
                "    await bot.wait_until(lambda: bot.inventory.count(ITEM_ID) >= 10)\n"
                "    await bot.stop_farming()\n"
                "    await bot.run_route(ROUTE)\n",
                encoding="utf-8",
            )
            bot = ScriptBot(session.world, wait=wait, stop_farming=stop_farming,
                            run_route=run_route, log=lambda _message: None)

            await run_script(path, bot)

        self.assertGreaterEqual(waits, 2)
        stop_farming.assert_awaited_once_with()
        run_route.assert_awaited_once_with("Road to town")

    async def test_scripted_farm_stops_and_runs_saved_route_on_same_session(self):
        session = ScriptedSession()
        session.world.inventory[-57] = (57, 10)
        session.observe = AsyncMock(wraps=session.observe)
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._stop_requested = Event()
        worker._detach_requested = Event()
        worker._operation_task = None
        worker._script_task = None
        profile = FarmProfile(frozenset({1}), 500, None, None, 0.55)
        worker._target_ids = profile.target_ids
        route = (Position(0, 0, 0), Position(100, 0, 0))

        with TemporaryDirectory() as directory:
            path = Path(directory) / "inventory-route.py"
            path.write_text(
                "async def main(bot):\n"
                "    await bot.wait_until(lambda: bot.inventory.count(57) >= 10)\n"
                "    await bot.stop_farming()\n"
                "    await bot.wait_seconds(0)\n"
                "    result = await bot.run_route('Road to town')\n"
                "    bot.log(result)\n",
                encoding="utf-8",
            )

            with patch("c1bot.ui_runner.load_routes", return_value={"Road to town": SavedRoute(route)}):
                report = await worker._run_scripted_farm(session, profile, path)

        self.assertEqual(session.world.character.position, route[-1])
        self.assertEqual(report.stop_reason, "script completed · destination reached")
        session.observe.assert_awaited_with(0)
        activity = []
        while True:
            try:
                event = worker.events.get_nowait()
            except Empty:
                break

            if isinstance(event, RunActivity):
                activity.append(event.message)

        self.assertIn("Script · destination reached", activity)

    async def test_script_cannot_run_an_uncalibrated_manually_drawn_route(self):
        session = ScriptedSession()
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._stop_requested = Event()
        worker._detach_requested = Event()
        worker._operation_task = None
        worker._script_task = None
        worker._target_ids = frozenset({1})
        worker._run_replay = AsyncMock()
        profile = FarmProfile(frozenset({1}), 500, None, None, 0.55)
        route = SavedRoute(
            (Position(0, 0, 0), Position(100, 0, 0)),
            manually_created=True,
            calibrated=False,
        )

        with TemporaryDirectory() as directory:
            path = Path(directory) / "uncalibrated-route.py"
            path.write_text(
                "async def main(bot):\n"
                "    await bot.stop_farming()\n"
                "    await bot.run_route('Drawn route')\n",
                encoding="utf-8",
            )

            with patch("c1bot.ui_runner.load_routes", return_value={"Drawn route": route}):
                report = await worker._run_scripted_farm(session, profile, path)

        self.assertEqual(
            report.stop_reason,
            'script failed: Route "Drawn route" needs calibration in the Routes tab.',
        )
        worker._run_replay.assert_not_awaited()

    async def test_scripted_farm_never_clears_human_check_to_run_route(self):
        session = ScriptedSession()
        session.world.human_check_pending = True
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._stop_requested = Event()
        worker._detach_requested = Event()
        worker._operation_task = None
        worker._script_task = None
        worker._run_replay = AsyncMock()
        profile = FarmProfile(frozenset({1}), 500, None, None, 0.55)
        worker._target_ids = profile.target_ids

        with TemporaryDirectory() as directory:
            path = Path(directory) / "unsafe-route.py"
            path.write_text(
                "async def main(bot):\n"
                "    await bot.stop_farming()\n"
                "    await bot.run_route('Road to town')\n",
                encoding="utf-8",
            )
            report = await worker._run_scripted_farm(session, profile, path)

        self.assertTrue(session.world.human_check_pending)
        self.assertEqual(report.stop_reason, "human-check detected")
        worker._run_replay.assert_not_awaited()

    def test_script_discovery_lists_public_python_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "Inventory Route.py"
            first.write_text("", encoding="utf-8")
            (root / "_helper.py").write_text("", encoding="utf-8")
            (root / "notes.txt").write_text("", encoding="utf-8")

            scripts = load_scripts(root)

        self.assertEqual(dict(scripts), {"Inventory Route": first})

    def test_script_selector_is_a_dashboard_tab(self):
        window = FarmWindow.__new__(FarmWindow)
        window.tabs = Mock()
        window.script_name = Mock()
        window._refresh_scripts = Mock()
        scripts = Mock()
        script_choice = Mock()
        refresh_button = Mock()

        with (
            patch("c1bot.ui.ttk.Frame", return_value=scripts),
            patch("c1bot.ui.ttk.Label"),
            patch("c1bot.ui.ttk.Combobox", return_value=script_choice),
            patch("c1bot.ui.ttk.Button", return_value=refresh_button),
        ):
            window._script_controls()

        window.tabs.add.assert_called_once_with(scripts, text="Scripts")
        self.assertIs(window.script_choice, script_choice)
        self.assertIs(window.refresh_scripts_button, refresh_button)
        window._refresh_scripts.assert_called_once_with()

    async def test_script_requires_async_main(self):
        session = ScriptedSession()
        bot = ScriptBot(session.world, wait=AsyncMock(), stop_farming=AsyncMock(), run_route=AsyncMock(),
                        log=lambda _message: None)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.py"
            path.write_text("def main(bot):\n    return None\n", encoding="utf-8")

            with self.assertRaisesRegex(ScriptError, "must be async"):
                await run_script(path, bot)

    async def test_client_returns_disconnected_report_before_resuming_idle_reads(self):
        worker = RunWorker.__new__(RunWorker)
        worker._detach_requested = Event()
        report = FarmReport(kills=3, stop_reason="connection ended: detached")
        worker._run_farm = AsyncMock(return_value=report)
        session = Mock(stop_farm_movement=AsyncMock(), observe=AsyncMock(side_effect=ConnectionError("detached")))
        profile = FarmProfile(frozenset({1}), 500, None, None, 0.55)

        self.assertIs(await worker._run_attached(session, profile), report)
        session.stop_farm_movement.assert_not_awaited()
        session.observe.assert_not_awaited()

    async def test_emergency_farm_outcomes_disconnect_after_operation_cleanup(self):
        for reason in ("human-check detected", "character died"):
            with self.subTest(reason=reason):
                worker = RunWorker.__new__(RunWorker)
                worker.events = SimpleQueue()
                worker._detach_requested = Event()
                report = FarmReport(kills=2, stop_reason=reason)
                order = []

                async def run_farm(_session, _profile):
                    order.append("operation finished")

                    return report

                async def stop_farm_movement():
                    order.append("movement stopped")

                async def request_disconnect():
                    order.append("disconnect requested")

                    return True

                worker._run_farm = AsyncMock(side_effect=run_farm)
                session = ScriptedSession()
                session.stop_farm_movement = AsyncMock(side_effect=stop_farm_movement)
                session.request_disconnect = AsyncMock(side_effect=request_disconnect)
                profile = FarmProfile(frozenset({1}), 500, None, None, 0.55)

                result = await worker._run_attached(session, profile)

                self.assertIs(result, report)
                self.assertEqual(order, ["operation finished", "movement stopped", "disconnect requested"])
                session.request_disconnect.assert_awaited_once_with()

    async def test_idle_attached_client_disconnects_on_human_check_or_death(self):
        for reason in ("human-check detected", "character died"):
            with self.subTest(reason=reason):
                worker = RunWorker.__new__(RunWorker)
                worker.events = SimpleQueue()
                worker._detach_requested = Event()
                session = ScriptedSession()

                async def observe(_seconds):
                    if reason == "human-check detected":
                        session.world.human_check_pending = True
                    else:
                        session.world.character.hp = 0

                session.observe = AsyncMock(side_effect=observe)
                session.stop_farm_movement = AsyncMock()
                session.request_disconnect = AsyncMock(return_value=True)

                report = await worker._run_attached(session, None)

                self.assertEqual(report.stop_reason, reason)
                session.stop_farm_movement.assert_awaited_once_with()
                session.request_disconnect.assert_awaited_once_with()

    def test_recorded_path_keeps_turns_and_short_legs_and_survives_reload(self):
        samples = [Position(x, 0, 0) for x in range(0, 601, 10)]
        samples.extend(Position(600, y, 0) for y in range(10, 401, 10))
        path = simplify_path(samples)

        self.assertEqual(path[0], samples[0])
        self.assertIn(Position(600, 0, 0), path)
        self.assertEqual(path[-1], samples[-1])
        self.assertTrue(all(waypoint_distance(a, b) <= MAX_LEG_DISTANCE for a, b in zip(path, path[1:])))
        self.assertLess(len(path), 10)

        with TemporaryDirectory() as directory:
            saved = Path(directory)
            save_path("Road to town", path, saved)
            save_path("From town", tuple(reversed(path)), saved)
            (saved / "incomplete.json").write_text('{"name":', encoding="utf-8")

            self.assertEqual(load_paths(saved), {"Road to town": path, "From town": tuple(reversed(path))})

    def test_manual_route_metadata_is_replaced_when_calibration_is_saved(self):
        draft = (Position(0, 0, 0), Position(800, 0, 0))
        calibrated = (Position(0, 0, 10), Position(400, 0, 20), Position(800, 0, 30))

        with TemporaryDirectory() as directory:
            saved = Path(directory)
            save_path("Drawn route", draft, saved, manually_created=True, calibrated=False)
            self.assertEqual(
                load_routes(saved),
                {"Drawn route": SavedRoute(draft, manually_created=True, calibrated=False)},
            )

            partial = (Position(0, 0, 10), Position(400, 0, 20), Position(800, 0, 0))
            save_path(
                "Drawn route",
                partial,
                saved,
                manually_created=True,
                calibrated=False,
                calibration_index=2,
            )
            self.assertEqual(
                load_routes(saved),
                {
                    "Drawn route": SavedRoute(
                        partial,
                        manually_created=True,
                        calibrated=False,
                        calibration_index=2,
                    ),
                },
            )

            save_path("Drawn route", calibrated, saved, manually_created=True, calibrated=True)

            self.assertEqual(len(tuple(saved.glob("*.json"))), 1)
            self.assertEqual(
                load_routes(saved),
                {"Drawn route": SavedRoute(calibrated, manually_created=True, calibrated=True)},
            )

    async def test_manual_route_calibration_chunks_long_legs_and_captures_live_z(self):
        session = ScriptedSession()
        session.world.character.position = Position(0, 0, 10)
        session.move_to = AsyncMock(wraps=session.move_to)
        session.ground_height = AsyncMock(side_effect=(20, 30, 40, 50))
        draft = (Position(0, 0, 0), Position(900, 0, 0), Position(900, 300, 0))

        result = await calibrate_path(session, draft)

        self.assertEqual(result.message, "destination reached; route calibrated")
        self.assertIsNone(result.failed_waypoint)
        self.assertEqual(result.points, (
            Position(0, 0, 10),
            Position(300, 0, 20),
            Position(600, 0, 30),
            Position(900, 0, 40),
            Position(900, 300, 50),
        ))
        self.assertTrue(all(
            waypoint_distance(first, second) <= MAX_LEG_DISTANCE
            for first, second in zip(result.points, result.points[1:])
        ))

    async def test_manual_route_calibration_uses_an_unsaved_chunked_approach_to_the_first_waypoint(self):
        session = ScriptedSession()
        session.world.character.position = Position(0, 0, 10)
        session.move_to = AsyncMock(wraps=session.move_to)
        draft = (Position(1_600, 0, 0), Position(1_800, 0, 0))

        result = await calibrate_path(session, draft)

        self.assertEqual(result.points, (Position(1_600, 0, 10), Position(1_800, 0, 10)))
        self.assertEqual(
            session.move_to.await_args_list,
            [call(Position(x, 0, 10)) for x in (400, 800, 1_200, 1_600, 1_800)],
        )

    async def test_manual_route_calibration_resumes_after_its_checkpoint(self):
        session = ScriptedSession()
        session.world.character.position = Position(400, 0, 20)
        session.move_to = AsyncMock(wraps=session.move_to)
        session.ground_height = AsyncMock(side_effect=(30, 40))
        points = (
            Position(0, 0, 10),
            Position(400, 0, 20),
            Position(800, 0, 0),
            Position(1_200, 0, 0),
        )
        checkpoints = []

        result = await calibrate_path(
            session,
            points,
            calibration_index=2,
            progress=lambda route, index: checkpoints.append((route, index)),
        )

        self.assertTrue(result.complete)
        self.assertEqual(result.points, (
            Position(0, 0, 10),
            Position(400, 0, 20),
            Position(800, 0, 30),
            Position(1_200, 0, 40),
        ))
        self.assertEqual(session.move_to.await_args_list, [call(Position(800, 0, 30)), call(Position(1_200, 0, 40))])
        self.assertEqual(checkpoints[0], (points, 2))
        self.assertEqual(checkpoints[-1], (result.points, 4))

    async def test_manual_route_calibration_reports_the_stalled_draft_waypoint(self):
        session = ScriptedSession()
        session.move_to = AsyncMock()
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        draft = (Position(0, 0, 0), Position(200, 0, 0), Position(400, 0, 0))

        with patch("c1bot.paths.LEG_STALL_TIMEOUT", 0.01):
            result = await calibrate_path(session, draft)

        self.assertEqual(result.points, ())
        self.assertEqual(result.failed_waypoint, 1)
        self.assertEqual(result.message, "C1 reported no movement toward calibration waypoint 2 of 3")
        session.stop_movement.assert_awaited_once_with()

    def test_manual_route_waypoint_can_be_replaced_with_the_live_character_position(self):
        route_map = AreaMap.__new__(AreaMap)
        route_map.path_editing = True
        route_map.selected_waypoint = 1
        route_map.path = [Position(0, 0, 0), Position(200, 0, 0), Position(400, 0, 0)]
        route_map.path_changed = Mock()
        route_map._draw = Mock()
        character_position = Position(183, 27, 44)

        self.assertTrue(route_map.replace_selected_path_point(character_position))
        self.assertEqual(route_map.path[1], character_position)
        route_map.path_changed.assert_called_once_with(tuple(route_map.path), 1)

    def test_first_replay_of_a_manual_route_starts_calibration_in_recorded_direction(self):
        window = FarmWindow.__new__(FarmWindow)
        route = SavedRoute(
            (Position(0, 0, 0), Position(500, 0, 0)),
            manually_created=True,
            calibrated=False,
        )
        window.replaying = False
        window.path_name = Mock(get=Mock(return_value="Drawn route"))
        window.saved_routes = {"Drawn route": route}
        window.saved_paths = {"Drawn route": route.points}
        window.reverse_path = Mock(get=Mock(return_value=True))
        window.ready_to_farm = True
        window.recording = None
        window.manual_path_name = None
        window.inputs = {"monster_z_tolerance": Mock(get=Mock(return_value="160"))}
        window.notice = Mock()
        window._set_status = Mock()
        window._set_controls = Mock()
        window.worker = Mock()

        window._toggle_path_replay()

        window.reverse_path.set.assert_called_once_with(False)
        window.worker.begin_replay.assert_called_once_with(
            "Drawn route",
            route.points,
            160,
            calibrate=True,
        )
        window._set_status.assert_called_once_with("Calibrating", "Active.State.TLabel")

    def test_failed_manual_route_calibration_reopens_the_failed_waypoint(self):
        window = FarmWindow.__new__(FarmWindow)
        window.worker = Mock(events=SimpleQueue())
        window.worker.events.put(RunReady(
            replay_result="stalled at calibration waypoint 2 of 3",
            replay_route="Drawn route",
            failed_waypoint=1,
        ))
        window.closing = False
        window.status = Mock(get=Mock(return_value="Calibrating"))
        window.notice = Mock()
        window._append_log = Mock()
        window._edit_manual_path = Mock()
        window._set_controls = Mock()
        window.root = Mock()

        window._poll()

        window._edit_manual_path.assert_called_once_with("Drawn route", 1)
        self.assertIn("Replace the selected waypoint", window.notice.set.call_args.args[0])
        window.root.after.assert_called_once_with(100, window._poll)

    def test_successful_manual_route_calibration_replaces_the_saved_draft(self):
        window = FarmWindow.__new__(FarmWindow)
        calibrated = (Position(0, 0, 10), Position(300, 0, 20), Position(600, 0, 30))
        window.worker = Mock(events=SimpleQueue())
        window.worker.events.put(RunReady(
            replay_result="destination reached; route calibrated",
            replay_route="Drawn route",
            calibrated_points=calibrated,
        ))
        window.closing = False
        window.status = Mock(get=Mock(return_value="Calibrating"))
        window.notice = Mock()
        window.saved_routes = {}
        window.saved_paths = {}
        window.path_name = Mock()
        window.reverse_path = Mock()
        window._set_status = Mock()
        window._append_log = Mock()
        window._show_selected_path = Mock()
        window._set_controls = Mock()
        window.root = Mock()

        with patch("c1bot.ui.save_path") as persist:
            window._poll()

        expected = SavedRoute(calibrated, manually_created=True, calibrated=True)
        self.assertEqual(window.saved_routes, {"Drawn route": expected})
        self.assertEqual(window.saved_paths, {"Drawn route": calibrated})
        persist.assert_called_once_with(
            "Drawn route",
            calibrated,
            manually_created=True,
            calibrated=True,
        )
        window._show_selected_path.assert_called_once_with()

    def test_manual_route_calibration_progress_is_saved_before_the_run_finishes(self):
        window = FarmWindow.__new__(FarmWindow)
        points = (Position(0, 0, 10), Position(400, 0, 20), Position(800, 0, 0))
        window.worker = Mock(events=SimpleQueue())
        window.worker.events.put(RunCalibrationProgress("Drawn route", points, 2))
        window.closing = False
        window.saved_routes = {}
        window.saved_paths = {}
        window._append_log = Mock()
        window.root = Mock()

        with patch("c1bot.ui.save_path") as persist:
            window._poll()

        expected = SavedRoute(points, manually_created=True, calibrated=False, calibration_index=2)
        self.assertEqual(window.saved_routes, {"Drawn route": expected})
        self.assertEqual(window.saved_paths, {"Drawn route": points})
        persist.assert_called_once_with(
            "Drawn route",
            points,
            manually_created=True,
            calibrated=False,
            calibration_index=2,
        )
        window.root.after.assert_called_once_with(100, window._poll)

    async def test_replay_joins_closest_waypoint_on_our_floor_and_continues_in_order(self):
        session = ScriptedSession()
        session.world.character.position = Position(215, 0, 0)
        session.moving = True
        session.move_to = AsyncMock(wraps=session.move_to)
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        joined = Mock()
        path = (Position(215, 0, 180), Position(200, 0, 0), Position(400, 0, 0), Position(400, 200, 0))

        self.assertEqual(await replay_path(session, path, z_tolerance=160, joined=joined), "destination reached")

        joined.assert_called_once_with(1)
        self.assertEqual(session.move_to.await_args_list, [call(path[2]), call(path[3])])
        session.stop_movement.assert_not_awaited()

    async def test_replay_looks_ahead_at_a_gentle_intermediate_waypoint(self):
        session = ScriptedSession()
        session.move_to = AsyncMock()
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        path = (Position(0, 0, 0), Position(200, 0, 0), Position(400, 0, 0))
        positions_at_dispatch = []

        async def move_to(destination):
            positions_at_dispatch.append(session.world.character.position)
            position = Position(125, 0, 0) if destination == path[1] else destination
            session.events.append(lambda: setattr(session.world.character, "position", position))

        session.move_to.side_effect = move_to

        self.assertEqual(await replay_path(session, path, z_tolerance=160, joined=Mock()), "destination reached")

        self.assertEqual(session.move_to.await_args_list, [call(path[1]), call(path[2])])
        self.assertEqual(positions_at_dispatch, [path[0], Position(125, 0, 0)])
        session.stop_movement.assert_not_awaited()

    async def test_replay_reaches_sharp_and_elevated_waypoints_before_advancing(self):
        paths = (
            (Position(0, 0, 0), Position(200, 0, 0), Position(200, 200, 0)),
            (Position(0, 0, 0), Position(200, 0, 100), Position(400, 0, 100)),
        )

        for path in paths:
            with self.subTest(path=path):
                session = ScriptedSession()
                positions_at_dispatch = []

                async def move_to(destination):
                    positions_at_dispatch.append(session.world.character.position)
                    if destination == path[1]:
                        session.events.extend((
                            lambda: setattr(session.world.character, "position", Position(125, 0, path[1].z)),
                            lambda: setattr(session.world.character, "position", path[1]),
                        ))
                    else:
                        session.events.append(lambda: setattr(session.world.character, "position", destination))

                session.move_to = move_to

                self.assertEqual(
                    await replay_path(session, path, z_tolerance=160, joined=Mock()),
                    "destination reached",
                )
                self.assertEqual(positions_at_dispatch, [path[0], path[1]])

    async def test_reverse_replay_joins_mid_route_and_walks_back_to_recorded_start(self):
        session = ScriptedSession()
        session.world.character.position = Position(415, 0, 0)
        session.move_to = AsyncMock(wraps=session.move_to)
        joined = Mock()
        path = (Position(0, 0, 0), Position(200, 0, 0), Position(400, 0, 0), Position(400, 200, 0))

        self.assertEqual(await replay_path(session, path[::-1], z_tolerance=160, joined=joined), "destination reached")

        joined.assert_called_once_with(1)
        self.assertEqual(session.move_to.await_args_list, [call(path[1]), call(path[0])])

    async def test_replay_uses_the_configured_z_tolerance_for_its_entry(self):
        path = (Position(100, 0, 180), Position(300, 0, 180))

        narrow = ScriptedSession()
        self.assertEqual(
            await replay_path(narrow, path, z_tolerance=160, joined=Mock()),
            "no waypoint within the configured Z tolerance (160)",
        )

        wide = ScriptedSession()
        joined = Mock()
        self.assertEqual(await replay_path(wide, path, z_tolerance=200, joined=joined), "destination reached")
        joined.assert_called_once_with(0)

    async def test_replay_builds_movement_sized_pre_route_legs_for_a_distant_entry(self):
        session = ScriptedSession()
        session.move_to = AsyncMock(wraps=session.move_to)
        joined = Mock()
        approaching = Mock()
        path = (Position(1_600, 0, 0), Position(1_800, 0, 0))

        self.assertEqual(
            await replay_path(session, path, z_tolerance=160, joined=joined, approaching=approaching),
            "destination reached",
        )

        approaching.assert_called_once_with(0, 4, 1_600)
        joined.assert_called_once_with(0)
        self.assertEqual(
            session.move_to.await_args_list,
            [call(Position(x, 0, 0)) for x in (400, 800, 1_200, 1_600, 1_800)],
        )

    async def test_replay_tries_next_entry_and_keeps_walking_during_combat(self):
        session = ScriptedSession()
        path = (Position(100, 0, 0), Position(220, 100, 0), Position(400, 100, 0), Position(640, 100, 0))
        joined = Mock()
        session.stop_movement = AsyncMock(wraps=session.stop_movement)

        def attacked():
            session.world.record_attack(2, session.world.character.object_id, True)
            session.world.combat_busy = True

        async def move_to(point):
            if point == path[0]:
                return

            if point == path[2]:
                session.events.append(attacked)

            await ScriptedSession.move_to(session, point)

        session.move_to = AsyncMock(side_effect=move_to)
        with patch("c1bot.paths.LEG_STALL_TIMEOUT", 0.01):
            outcome = await replay_path(session, path, z_tolerance=160, joined=joined)

        self.assertEqual(outcome, "destination reached")
        joined.assert_called_once_with(1)
        self.assertEqual(session.move_to.await_args_list, [call(point) for point in path])
        session.stop_movement.assert_awaited_once_with()

    async def test_replay_stops_when_movement_stalls_or_the_character_dies(self):
        path = (Position(0, 0, 0), Position(200, 0, 0), Position(400, 0, 0))

        for dies in (False, True):
            with self.subTest(dies=dies):
                session = ScriptedSession()
                session.move_to = AsyncMock()
                session.stop_movement = AsyncMock(wraps=session.stop_movement)
                if dies:
                    session.events.append(lambda: setattr(session.world.character, "hp", 0))

                with patch("c1bot.paths.LEG_STALL_TIMEOUT", 0.01):
                    outcome = await replay_path(session, path, z_tolerance=160, joined=Mock())

                self.assertEqual(outcome, "character died" if dies else "C1 reported no movement toward waypoint 2 of 3")
                session.move_to.assert_awaited_once_with(path[1])
                session.stop_movement.assert_awaited_once_with()

    async def test_replay_reports_when_join_moves_produce_no_movement(self):
        path = (Position(100, 0, 0), Position(220, 0, 0), Position(400, 0, 0))
        for moves in (False, True):
            with self.subTest(moves=moves):
                session = ScriptedSession()
                joined = Mock()

                async def move_short(_point):
                    if moves:
                        origin = session.world.character.position
                        await ScriptedSession.move_to(session, Position(origin.x + 10, 0, 0))

                session.move_to = AsyncMock(side_effect=move_short)
                with patch("c1bot.paths.LEG_STALL_TIMEOUT", 0.01):
                    result = await replay_path(session, path, z_tolerance=160, joined=joined)

                self.assertEqual(result, "could not reach a nearby waypoint" if moves
                                 else "C1 reported no movement toward nearby waypoints")
                self.assertEqual(session.move_to.await_args_list, [call(point) for point in path])
                joined.assert_not_called()

    async def test_path_replay_can_stop_and_restart_on_the_same_attachment(self):
        session = ScriptedSession()
        moves = SimpleQueue()
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        path = (Position(0, 0, 0), Position(200, 0, 0))

        async def observe(_seconds):
            await asyncio.sleep(0.01)

        async def move_to(destination):
            moves.put(destination)
            if session.stop_movement.await_count:
                await ScriptedSession.move_to(session, destination)

        session.observe = observe
        session.move_to = move_to

        @asynccontextmanager
        async def attach(**_kwargs):
            yield session

        async def next_event(event_type):
            async with asyncio.timeout(3):
                while True:
                    event = await asyncio.to_thread(worker.events.get, True, 2)
                    if isinstance(event, event_type):
                        return event

        with patch("c1bot.ui_runner.connect_client", attach):
            worker = RunWorker(None)
            try:
                await next_event(RunReady)
                worker.begin_replay("Road to town", path, 160)
                self.assertEqual(await asyncio.to_thread(moves.get, True, 2), path[1])
                worker.stop_operation()
                self.assertEqual((await next_event(RunReady)).replay_result, "stopped by operator")
                session.stop_movement.assert_awaited_once_with()

                worker.begin_replay("Road to town", path, 160)
                self.assertEqual((await next_event(RunReady)).replay_result, "destination reached")
            finally:
                worker.detach()
                self.assertIsNone((await next_event(RunFinished)).error)

    async def test_panic_supervisor_cancels_the_operation_and_starts_latched_escape(self):
        session = ScriptedSession()
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._detach_requested = Event()
        operation_cancelled = Event()

        async def operation():
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                operation_cancelled.set()

                return "operation stopped"

        async def lower_hp():
            await asyncio.sleep(0)
            session.world.character.hp = 14

        lower_task = asyncio.create_task(lower_hp())
        with patch("c1bot.ui_runner.flee_until_disconnected", AsyncMock(return_value="panic restart accepted")) as flee:
            result, reason = await worker._run_with_panic(session, 0.15, operation())

        await lower_task
        self.assertEqual((result, reason), ("operation stopped", "panic restart accepted"))
        self.assertTrue(operation_cancelled.is_set())
        flee.assert_awaited_once_with(session, interrupted=worker._detach_requested.is_set)
        events = []
        while not worker.events.empty():
            events.append(worker.events.get_nowait())

        self.assertIn(RunPanic(14, 100, 15), events)

    async def test_panic_rearm_allows_safe_recovery_before_watching_low_health_again(self):
        session = ScriptedSession()
        session.world.character.hp = 10
        worker = RunWorker.__new__(RunWorker)
        watcher = asyncio.create_task(worker._wait_for_panic(session.world, 0.15, rearming=True))

        await asyncio.sleep(0.06)
        self.assertFalse(watcher.done())

        session.world.character.hp = 20
        await asyncio.sleep(0.06)
        session.world.character.hp = 10
        trigger = await asyncio.wait_for(watcher, 0.2)

        self.assertEqual(trigger.hp, 10)

    async def test_panic_resume_waits_then_reenters_and_refreshes_movement(self):
        session = ScriptedSession()
        session.reenter_world = AsyncMock()
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._resume_profile = None
        profile = FarmProfile(frozenset({1}), 500, 10, 1, 0.55)

        with patch("c1bot.ui_runner.asyncio.sleep", AsyncMock()) as sleep:
            await worker._resume_after_panic(session, profile)

        sleep.assert_awaited_once_with(1.0)
        session.reenter_world.assert_awaited_once_with("Test")
        self.assertIs(worker._resume_profile, profile)
        events = []
        while not worker.events.empty():
            events.append(worker.events.get_nowait())

        self.assertIn(RunPanicResumed(), events)

    async def test_panic_escape_repeats_legs_away_from_attackers_until_death(self):
        session = ScriptedSession()
        player = session.world.character
        attacker = session.world.npcs[2]
        attacker.position = Position(100, 0, 0)
        session.world.record_attack(attacker.object_id, player.object_id, False)
        session.world.target_id = attacker.object_id
        session.disconnect_results = [False, False, True]
        session.request_disconnect = AsyncMock(wraps=session.request_disconnect)
        session.movement_boundary = FarmRadius(player.position, 50)
        session.ground_height = AsyncMock(return_value=None)
        session.cancel_target = AsyncMock(wraps=session.cancel_target)
        destinations = []

        async def move_to(destination):
            self.assertIsNone(session.movement_boundary)
            destinations.append(destination)
            session.movement_starts += 1
            session.moving = True
            player.position = destination

            if len(destinations) == 2:
                player.hp = 0

        session.move_to = AsyncMock(side_effect=move_to)
        reason = await flee_until_disconnected(session, random_source=random.Random(1))

        self.assertEqual(reason, "panic restart accepted after character died")
        self.assertEqual(len(destinations), 2)
        self.assertLess(destinations[0].x, 0)
        self.assertLess(destinations[1].x, destinations[0].x)
        self.assertEqual(session.request_disconnect.await_count, 3)
        session.cancel_target.assert_awaited_once_with(force=True)
        self.assertIsInstance(session.movement_boundary, FarmRadius)

    async def test_panic_escape_keeps_moving_until_restart_is_accepted(self):
        session = ScriptedSession()
        session.disconnect_results = [False, True]
        session.request_disconnect = AsyncMock(wraps=session.request_disconnect)
        destinations = []

        async def move_to(destination):
            destinations.append(destination)
            session.world.character.position = destination
            session.movement_starts += 1

        session.move_to = AsyncMock(side_effect=move_to)

        reason = await flee_until_disconnected(session, random_source=random.Random(1))

        self.assertEqual(reason, "panic restart accepted")
        self.assertEqual(len(destinations), 2)
        self.assertEqual(session.request_disconnect.await_count, 2)

    async def test_disconnect_retries_without_moving_until_restart_is_accepted(self):
        session = ScriptedSession()
        session.disconnect_results = [False, False, True]
        session.request_disconnect = AsyncMock(wraps=session.request_disconnect)

        with patch("c1bot.panic.DISCONNECT_RETRY_DELAY", 0):
            reason = await disconnect_until_accepted(session)

        self.assertEqual(reason, "restart accepted")
        self.assertEqual(session.request_disconnect.await_count, 3)

    def test_panic_threshold_is_strict_and_ignores_dead_characters(self):
        world = ScriptedSession().world
        self.assertIsNone(panic_trigger(world, None))

        world.character.hp = 15
        self.assertIsNone(panic_trigger(world, 0.15))

        world.character.hp = 14
        self.assertEqual(panic_trigger(world, 0.15).percent, 15)

        world.character.hp = 0
        self.assertIsNone(panic_trigger(world, 0.15))

    def test_panic_escape_heading_maximizes_distance_from_all_attackers(self):
        position = Position(0, 0, 0)
        threats = (
            Npc(2, 1, Position(100, -40, 0), True),
            Npc(3, 1, Position(100, 40, 0), True),
        )
        heading = escape_heading(position, threats, 0)

        self.assertAlmostEqual(abs(heading - 3.141592653589793), 0, places=6)

    async def test_client_run_waits_for_movement_calibration(self):
        session = ScriptedSession()
        session.movement_ready = False
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()

        async def observe(_seconds):
            session.movement_ready = True

        session.observe = observe
        await worker._await_movement_calibration(session)
        events = []
        while not worker.events.empty():
            events.append(worker.events.get_nowait())

        calibration = [event for event in events if isinstance(event, RunMovementCalibration)]
        self.assertEqual(calibration, [RunMovementCalibration(False), RunMovementCalibration(True)])

    async def test_client_events_populate_shared_world_and_dispatch_native_actions(self):
        events = NativeClientEvents()
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(events, exports)
        session._apply({"type": "agent-ready"})
        session._apply({
            "type": "player-update",
            "reason": "user-info",
            "user": "0x1000",
            "name": "Test",
            "position": {"x": 10.4, "y": -20.6, "z": 30.2},
            "hp": 90,
            "maxHp": 100,
            "mp": 40,
            "maxMp": 50,
            "level": 8,
            "experience": 12_345,
            "target": None,
            "state": "idle",
        })
        self.assertIsNone(session.world.character.experience)

        session._apply({"type": "experience-update", "experience": 12_456})
        session._apply({
            "type": "npc-info",
            "user": "0x2000",
            "npcId": 7,
            "name": "Wolf",
            "attackable": False,
            "position": {"x": 40.0, "y": -20.0, "z": 30.0},
        })
        session._apply({
            "type": "player-update",
            "reason": "attack-start",
            "user": "0x1000",
            "name": "Test",
            "position": {"x": 10.0, "y": -20.0, "z": 30.0},
            "hp": 90,
            "maxHp": 100,
            "mp": 40,
            "maxMp": 50,
            "experience": 2_309,
            "target": {"user": "0x2000", "npcId": 7, "name": "Wolf"},
            "state": "attacking",
        })
        self.assertNotIn(0x2000, session.world.attacks)
        session._apply({"type": "attack-hit", "attacker": "0x1000", "target": "0x2000", "hit": True})
        session._apply({"type": "npc-death", "user": "0x2000"})
        session._apply({
            "type": "drop-info",
            "objectId": 0x4000,
            "itemId": 57,
            "count": 92,
            "position": {"x": 12.0, "y": -18.0, "z": 30.0},
            "source": "0x2000",
        })
        session._apply({
            "type": "drop-info",
            "objectId": 0x4000,
            "itemId": 57,
            "count": 92,
            "position": {"x": 12.0, "y": -18.0, "z": 30.0},
            "source": None,
        })

        self.assertTrue(session.ready)
        self.assertEqual(session.world.character.level, 8)
        self.assertEqual(session.world.character.experience, 12_456)
        self.assertEqual(
            (
                session.world.character.hp,
                session.world.character.max_hp,
                session.world.character.mp,
                session.world.character.max_mp,
            ),
            (90, 100, 40, 50),
        )
        self.assertEqual(session.world.character.position, Position(10, -20, 30))
        self.assertEqual(session.world.npcs[0x2000].display_id, 7)
        self.assertEqual(session.world.npcs[0x2000].name, "Wolf")
        self.assertFalse(session.world.npcs[0x2000].attackable)
        self.assertTrue(session.world.npcs[0x2000].dead)
        self.assertEqual(session.world.deaths[0x2000], 1)
        self.assertEqual(session.world.attacks[0x2000], 1)
        self.assertEqual(
            session.world.drops[0x4000],
            Drop(0x4000, 57, Position(12, -18, 30), 92, 0x2000),
        )

        session._apply({"type": "npc-delete", "user": "0x2000"})
        self.assertNotIn(0x2000, session.world.npcs)
        self.assertIsNone(session.world.target_id)
        session._apply({
            "type": "npc-info",
            "user": "0x2000",
            "npcId": 7,
            "name": "Wolf",
            "attackable": True,
            "position": {"x": 40.0, "y": -20.0, "z": 30.0},
        })
        self.assertFalse(session.world.npcs[0x2000].dead)
        self.assertNotIn(0x2000, session.world.attacks)

        session._apply({"type": "drop-delete", "objectId": 0x4000})
        session._apply({"type": "drop-pickup", "objectId": 0x4000})
        session._apply({
            "type": "inventory-snapshot",
            "items": [
                {"objectId": 3, "itemId": 57, "count": 100},
                {"objectId": 4, "itemId": 10, "count": 1},
            ],
        })
        self.assertTrue(session.inventory_ready)
        self.assertEqual(session.world.inventory, {3: (57, 100), 4: (10, 1)})

        session._apply({"type": "inventory-count", "itemId": 57, "count": 118})
        self.assertNotIn(0x4000, session.world.drops)
        self.assertIn(0x4000, session.world.pickups)
        self.assertEqual(session.world.inventory, {-57: (57, 118), 4: (10, 1)})

        await session.select(0x3000)
        session.world.target_id = 0x3000
        await session.cancel_target()
        self.assertIsNone(session.world.target_id)
        await session.cancel_target()
        await session.cancel_target(force=True)
        await session.move_to(Position(30, 40, 50))
        await session.stop_movement()
        await session.rest(True)
        self.assertFalse(session.world.sitting)
        session._apply({"type": "stance", "sitting": True})
        self.assertTrue(session.world.sitting)
        self.assertEqual(exports.perform.await_args_list, [
            call("select", [0x3000], 1, ANY),
            call("cancel", [], 2, ANY),
            call("cancel", [], 3, ANY),
            call("move", [30, 40, 50], 4, ANY),
            call("stop", [], 5, ANY),
            call("stance", [0], 6, ANY),
        ])

    async def test_client_native_action_replaces_empty_rpc_error(self):
        exports = Mock(perform=AsyncMock(side_effect=RuntimeError("None")))
        session = NativeClientSession(NativeClientEvents(), exports)
        session.world.target_id = 0x2000

        with self.assertRaisesRegex(ConnectionError, r"C1 attack failed \(RuntimeError\)"):
            await session.attack(0x2000)

    async def test_client_restart_waits_for_an_accepted_server_response(self):
        events = NativeClientEvents()
        responses = iter((False, True))

        async def perform(command, _arguments, _command_id, _expires_at):
            self.assertEqual(command, "restart")
            events._enqueue({"type": "restart-response", "accepted": next(responses)})

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)

        self.assertFalse(await session.request_disconnect())
        self.assertTrue(await session.request_disconnect())
        self.assertTrue(await session.request_disconnect())
        self.assertEqual(exports.perform.await_args_list, [
            call("restart", [], 1, ANY),
            call("restart", [], 2, ANY),
        ])

    async def test_client_reenters_after_restart_with_fresh_world_inventory_and_movement(self):
        events = NativeClientEvents()

        async def perform(command, _arguments, _command_id, _expires_at):
            self.assertEqual(command, "reenter")
            events._enqueue({"type": "movement-calibrated", "actor": "0x5000", "reason": "world-entry"})
            events._enqueue({
                "type": "player-update",
                "reason": "user-info",
                "user": "0x4000",
                "name": "Test",
                "position": {"x": 10, "y": 20, "z": 30},
                "hp": 20,
                "maxHp": 100,
                "mp": 10,
                "maxMp": 50,
                "level": 8,
                "target": None,
            })
            events._enqueue({
                "type": "player-update",
                "reason": "player-info",
                "user": "0x4000",
                "name": "Test",
                "position": {"x": 10, "y": 20, "z": 30},
                "hp": 20,
                "maxHp": 100,
                "mp": 10,
                "maxMp": 50,
                "level": 8,
                "target": None,
            })
            events._enqueue({"type": "inventory-snapshot", "items": [
                {"objectId": "0x6000", "itemId": 17, "count": 45},
            ]})

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)
        session.in_world = True
        session.world_entry_cycle = 1
        session.inventory_ready = True
        session.movement_ready = True
        session.world.npcs[2] = Npc(2, 1, Position(0, 0, 0), True)
        session.world.inventory[3] = (57, 100)
        session._apply({"type": "restart-response", "accepted": True})

        self.assertFalse(session.in_world)
        self.assertFalse(session.inventory_ready)
        self.assertFalse(session.movement_ready)
        self.assertEqual(session.world.npcs, {})
        self.assertEqual(session.world.inventory, {})

        await session.reenter_world("Test")

        self.assertTrue(session.in_world)
        self.assertTrue(session.inventory_ready)
        self.assertTrue(session.movement_ready)
        self.assertFalse(session.restart_accepted)
        self.assertEqual(session.world.character.position, Position(10, 20, 30))
        self.assertEqual(session.world.inventory, {0x6000: (17, 45)})
        exports.perform.assert_awaited_once_with("reenter", [], 1, ANY)

    async def test_client_can_force_selection_of_the_current_target_without_canceling(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        session.world.target_id = 0x2000

        await session.select(0x2000)
        await session.select(0x2000, force=True)

        exports.perform.assert_awaited_once_with("select", [0x2000], 1, ANY)

    async def test_client_action_recovery_refreshes_focus_and_confirms_self_selection(self):
        events = NativeClientEvents()
        probes = 0

        async def perform(command, _arguments, _command_id, _expires_at):
            nonlocal probes
            if command == "probe-self-selection":
                probes += 1
                if probes == 2:
                    events._enqueue({
                        "type": "player-update",
                        "reason": "target-selected",
                        "user": "0x1000",
                        "name": "Test",
                        "position": {"x": 0, "y": 0, "z": 0},
                        "hp": 100,
                        "maxHp": 100,
                        "target": {"user": "0x1000"},
                    })

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)
        session.world.character.object_id = 0x1000
        with patch("c1bot.client_session.SELF_SELECTION_RECOVERY_TIMEOUT", 0.01):
            recovered = await session.recover_client_actions(3)

        self.assertTrue(recovered)
        self.assertEqual(exports.perform.await_args_list, [
            call("refresh-input-context", [1], 1, ANY),
            call("probe-self-selection", [], 2, ANY),
            call("refresh-input-context", [2], 3, ANY),
            call("probe-self-selection", [], 4, ANY),
        ])

    async def test_client_action_recovery_reports_stall_after_two_failed_probes(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        session.world.character.object_id = 0x1000
        with patch("c1bot.client_session.SELF_SELECTION_RECOVERY_TIMEOUT", 0.01):
            recovered = await session.recover_client_actions(3)

        self.assertFalse(recovered)
        self.assertEqual(exports.perform.await_args_list, [
            call("refresh-input-context", [1], 1, ANY),
            call("probe-self-selection", [], 2, ANY),
            call("refresh-input-context", [2], 3, ANY),
            call("probe-self-selection", [], 4, ANY),
            call("report-action-stall", [3, 2], 5, ANY),
        ])

    async def test_client_cancels_stalled_actions_on_stop_and_deadline(self):
        for duration, reason in ((None, "stopped by operator"), (0.08, "time limit")):
            with self.subTest(reason=reason):
                started = asyncio.Event()

                async def stalled(command, arguments, command_id, expires_at):
                    started.set()

                    return await asyncio.get_running_loop().create_future()

                exports = Mock(perform=AsyncMock(side_effect=stalled), cancel_command=AsyncMock())
                session = NativeClientSession(NativeClientEvents(), exports)
                session.world.npcs[2] = Npc(2, 1, Position(100, 0, 0), True)
                session.movement_ready = True
                profile = FarmProfile(frozenset({1}), 500, duration, None, 0.55)

                with patch("c1bot.client_session.FARM_STOP_TIMEOUT", 0.02):
                    async with asyncio.timeout(0.5):
                        task = asyncio.create_task(farm(session, profile))
                        await started.wait()

                        if duration is None:
                            task.cancel()

                        report = await task

                await asyncio.sleep(0)
                self.assertEqual(report.stop_reason, reason)
                self.assertEqual(exports.perform.await_args_list, [call("select", [2], 1, ANY), call("stop", [], 2, ANY)])
                self.assertEqual(exports.cancel_command.await_args_list, [call(1), call(2)])

    async def test_client_native_timeout_cancels_its_queue_entry(self):
        async def stalled(*_arguments):
            return await asyncio.get_running_loop().create_future()

        exports = Mock(perform=AsyncMock(side_effect=stalled), cancel_command=AsyncMock())
        session = NativeClientSession(NativeClientEvents(), exports)

        with patch("c1bot.client_session.NATIVE_ACTION_TIMEOUT", 0.02):
            with self.assertRaisesRegex(ConnectionError, "C1 select timed out"):
                await session.select(2)

        await asyncio.sleep(0)
        exports.cancel_command.assert_awaited_once_with(1)

    async def test_client_disconnect_keeps_report_when_cleanup_races_detachment(self):
        for already_detached in (True, False):
            with self.subTest(already_detached=already_detached):
                events = NativeClientEvents()
                exports = Mock(perform=AsyncMock(side_effect=RuntimeError("script destroyed")))
                session = NativeClientSession(events, exports)
                session.movement_ready = True
                error = ConnectionError("test disconnect")

                if already_detached:
                    events._enqueue(error)
                else:
                    session.wait = AsyncMock(side_effect=[True, error])

                report = await farm(session, FarmProfile(frozenset({1}), 500, 1, None, 0.55))

                self.assertEqual(report.stop_reason, "connection ended: test disconnect")
                if already_detached:
                    exports.perform.assert_not_awaited()
                else:
                    exports.perform.assert_awaited_once_with("stop", [], 1, ANY)

    async def test_client_tracks_multiple_mobs_attacking_the_player(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        world = session.world
        world.character.object_id = 1
        world.target_id = 2
        first = Npc(2, 20325, Position(25, 0, 0), True, name="Goblin Raider")
        second = Npc(3, 20325, Position(50, 0, 0), True, name="Goblin Raider")
        near = Npc(4, 20326, Position(3, 0, 0), True)
        world.npcs = {npc.object_id: npc for npc in (first, second, near)}

        session._apply({"type": "attack-hit", "attacker": 1, "target": 2, "hit": True})
        session._apply({"type": "attack-hit", "attacker": 4, "target": 2, "hit": True})
        session._apply({"type": "incoming-attack", "attacker": 99, "target": 1, "hit": True})
        session._apply({"type": "incoming-attack", "attacker": 2, "target": 1, "hit": True})
        session._apply({"type": "incoming-attack", "attacker": 3, "target": 1, "hit": False})

        self.assertEqual(world.recent_attackers(), (first, second))
        self.assertEqual(world.attacks, {2: 1})
        self.assertEqual(world.other_hits, {2: 1})
        self.assertEqual(world.target_id, 2)
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._publish(world)
        self.assertEqual(worker.events.get_nowait().attackers, (
            ("Goblin Raider", first.position), ("Goblin Raider", second.position),
        ))

    async def test_client_recent_attackers_expire_and_clear_on_death_or_removal(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        world = session.world
        world.character.object_id = 1
        for object_id in (2, 3, 4, 5):
            world.add_npc(Npc(object_id, 20325, Position(20, 0, 0), True))

        def attack(object_id):
            session._apply({"type": "incoming-attack", "attacker": object_id, "target": 1, "hit": False})

        with patch("c1bot.world.monotonic", return_value=100.0) as clock:
            for object_id in world.npcs:
                attack(object_id)

            clock.return_value = 108.0
            attack(3)
            session._apply({"type": "npc-death", "user": 4})
            session._apply({"type": "npc-delete", "user": 5})
            world.add_npc(Npc(5, 20325, Position(20, 0, 0), True))
            self.assertEqual([npc.object_id for npc in world.recent_attackers()], [2, 3])

            clock.return_value = 110.0
            self.assertEqual([npc.object_id for npc in world.recent_attackers()], [3])
            session._apply({"type": "player-update", "user": 1, "hp": 0, "position": {"x": 0, "y": 0, "z": 0}})
            self.assertEqual(world.recent_attackers(), ())

    async def test_client_attack_receipt_excludes_queued_hits_from_before_dispatch(self):
        events = NativeClientEvents()
        hit = {"type": "attack-hit", "attacker": 1, "target": 2, "hit": True}

        async def attack(command, arguments, command_id, expires_at):
            events._enqueue(hit)
            events._enqueue({"type": "attack-dispatched", "commandId": command_id})
            events._enqueue(hit)

            return True

        session = NativeClientSession(events, Mock(perform=AsyncMock(side_effect=attack)))
        session.world.character.object_id = 1
        session.world.target_id = 2

        self.assertEqual(await session.attack(2), 1)
        self.assertTrue(await session.wait(lambda: session.world.attacks[2] == 2, 0.1))

    async def test_client_cast_tracks_reported_cooldown_for_any_learned_active_skill(self):
        events = NativeClientEvents()
        skill_id = 32042

        async def cast(_command, _arguments, command_id, _expires_at):
            events._enqueue({"type": "skill-dispatched", "commandId": command_id, "target": 2})
            events._enqueue({"type": "skill-cooldown", "skillId": skill_id, "durationMs": 24706})
            events._enqueue({"type": "skill-started", "commandId": command_id, "hitTimeMs": 30000})
            events._enqueue({"type": "skill-resolved", "commandId": command_id, "reason": "cast-ended"})

            return True

        exports = Mock(perform=AsyncMock(side_effect=cast))
        session = NativeClientSession(events, exports)
        session._apply({"type": "skill-list", "skills": [
            {"skillId": skill_id, "name": "Learned skill", "level": 1, "mpCost": None, "castRange": None},
        ]})
        session.world.target_id = 2
        before = events.loop.time()
        on_start = Mock(side_effect=lambda: self.assertIsNone(session.last_skill_resolution))

        self.assertEqual(await session.cast_skill(skill_id, 2, on_start=on_start), 0)
        on_start.assert_called_once_with()
        self.assertEqual(session.world.combat_skills[skill_id], CombatSkill(skill_id, "Learned skill", 1, None, None))
        self.assertGreaterEqual(session.world.skill_ready_at[skill_id], before + 24.706)
        self.assertLessEqual(session.world.skill_ready_at[skill_id], events.loop.time() + 24.706)
        exports.perform.assert_awaited_once_with("cast-skill", [skill_id, 2], 1, ANY)

    async def test_client_clears_target_health_when_switching_and_forwards_skill_conditions(self):
        exports = Mock(perform=AsyncMock(return_value=False))
        session = NativeClientSession(NativeClientEvents(), exports)
        player = {"type": "player-update", "position": {"x": 0, "y": 0, "z": 0}}
        session._apply(dict(player, target={"user": "0x2", "hp": 4, "maxHp": 93}))
        self.assertEqual(session.world.target_health, (4, 93))

        session._apply(dict(player, target={"user": "0x3"}))
        self.assertIsNone(session.world.target_health)

        session.world.combat_skills = {56: CombatSkill(56, "Power Shot", 3, 21, 700)}
        result = await session.cast_skill(56, 3, conditions=SkillConditions(enemy_hp_above=60))

        self.assertIsNone(result)
        exports.perform.assert_awaited_once_with("cast-skill", [56, 3, 60, -1], 1, ANY)

    async def test_client_cast_returns_when_social_mobs_close_in_before_the_skill_starts(self):
        events = NativeClientEvents()

        async def cast(_command, _arguments, command_id, _expires_at):
            events._enqueue({"type": "skill-dispatched", "commandId": command_id, "target": 2})
            events._enqueue({"type": "npc-position", "user": 3, "position": {"x": 350, "y": 0, "z": 0}})

            return True

        exports = Mock(perform=AsyncMock(side_effect=cast))
        session = NativeClientSession(events, exports)
        session.world.target_id = 2
        session.world.combat_skills = {56: CombatSkill(56, "Power Shot", 3, 21, 700)}
        neighbor = Npc(3, 20509, Position(403, 0, 0), True)
        session.world.add_npc(neighbor)
        limit = SocialTargetLimit(400, 1, 500, (20509,))
        on_start = Mock()

        async with asyncio.timeout(1):
            result = await session.cast_skill(56, 2, on_start=on_start, social_limit=limit,
                                             approach_blocked=lambda: neighbor.position.x <= limit.radius)

        self.assertIsNone(result)
        on_start.assert_not_called()
        exports.perform.assert_awaited_once_with("cast-skill", [56, 2, -1, -1, 400, 1, 500, 20509], 1, ANY)

    async def test_buff_requires_confirmed_self_selection_and_abandons_it_if_attacked(self):
        for attacked in (False, True):
            with self.subTest(attacked=attacked):
                events = NativeClientEvents()

                async def perform(command, arguments, command_id, _expires_at):
                    if command == "select-self":
                        if attacked:
                            events._enqueue({"type": "incoming-attack", "attacker": 2, "target": 1, "hit": False})

                        events._enqueue({"type": "player-update", "position": {"x": 0, "y": 0, "z": 0},
                                         "target": {"user": "0x1"}})
                    else:
                        events._enqueue({"type": "skill-dispatched", "target": "0x1", "commandId": command_id})
                        events._enqueue({"type": "active-buffs", "skillIds": [91]})
                        events._enqueue({"type": "skill-resolved", "reason": "cast-ended", "commandId": command_id})

                    return True

                exports = Mock(perform=AsyncMock(side_effect=perform))
                session = NativeClientSession(events, exports)
                world = session.world
                world.character.object_id = 1
                world.target_id = 2
                world.add_npc(Npc(2, 1, Position(40, 0, 0), True))
                world.combat_skills = {91: CombatSkill(91, "Test buff", 1, 10, None)}

                await session.cast_buff(91, conditions=SkillConditions(player_mp_above=20))

                if attacked:
                    exports.perform.assert_awaited_once_with("select-self", [], 1, ANY)
                else:
                    self.assertEqual(exports.perform.await_args_list, [call("select-self", [], 1, ANY),
                                     call("cast-buff", [91, 1, -1, 20], 2, ANY)])
                    self.assertEqual(world.active_buffs, {91})

    async def test_buff_skips_an_effect_already_active_or_reported_during_selection(self):
        for active_before_selection in (True, False):
            with self.subTest(active_before_selection=active_before_selection):
                events = NativeClientEvents()
                active = {"type": "active-buffs", "skillIds": [91]}

                async def perform(_command, _arguments, _command_id, _expires_at):
                    events._enqueue(active)

                    return True

                exports = Mock(perform=AsyncMock(side_effect=perform))
                session = NativeClientSession(events, exports)
                session.world.character.object_id = 1
                session.world.target_id = 2
                session.world.combat_skills = {91: CombatSkill(91, "Defence Aura", 1, 10, None)}
                if active_before_selection:
                    session._apply(active)

                await session.cast_buff(91)

                if active_before_selection:
                    exports.perform.assert_not_awaited()
                else:
                    exports.perform.assert_awaited_once_with("select-self", [], 1, ANY)

    async def test_human_check_events_mark_the_session_pending(self):
        for event_type in ("captcha-challenge", "dialog-box", "html-dialog"):
            with self.subTest(event_type=event_type):
                session = NativeClientSession(NativeClientEvents(), Mock())

                session._apply({"type": event_type, "source": "test"})

                self.assertTrue(session.world.human_check_pending)

    async def test_human_check_finishes_recent_attackers_then_stops_farming(self):
        session = ScriptedSession()
        world = session.world
        world.add_npc(Npc(3, 2, Position(50, 0, 0), True))
        world.record_attack(2, world.character.object_id, True)
        world.record_attack(3, world.character.object_id, True)
        world.human_check_pending = True
        session.attack = AsyncMock(wraps=session.attack)

        report = await farm(session, FarmProfile(frozenset({1}), 500, 5, None, 0.55))

        self.assertEqual(report.stop_reason, "human-check detected")
        self.assertEqual(report.kills, 2)
        self.assertEqual({current.args[0] for current in session.attack.await_args_list}, {2, 3})

    def test_human_check_alert_beeps_three_times_two_seconds_apart(self):
        window = FarmWindow.__new__(FarmWindow)
        window.root = Mock()
        window.notice = Mock()
        window.last_human_check_alert_at = float("-inf")
        window._set_status = Mock()
        window._append_log = Mock()
        event = RunClientEvent("captcha-challenge", {"type": "captcha-challenge"})

        with patch("c1bot.ui.monotonic", return_value=100), patch("c1bot.ui.winsound.MessageBeep") as beep:
            window._alert_human_check(event)
            window._alert_human_check(event)

            self.assertEqual([current.args[0] for current in window.root.after.call_args_list], [0, 2_000, 4_000])
            for current in window.root.after.call_args_list:
                current.args[1]()

        self.assertEqual(beep.call_count, 3)

    def test_client_action_stall_alert_beeps_and_requires_manual_restart(self):
        window = FarmWindow.__new__(FarmWindow)
        window.root = Mock()
        window.notice = Mock()
        window.ready_to_farm = True
        window.last_client_action_alert_at = float("-inf")
        window._set_status = Mock()
        window._append_log = Mock()
        event = RunClientEvent("client-action-stalled", {"type": "client-action-stalled"})

        with patch("c1bot.ui.monotonic", return_value=100), patch("c1bot.ui.winsound.MessageBeep") as beep:
            window._alert_client_action_stall(event)
            window._alert_client_action_stall(event)

            self.assertEqual([current.args[0] for current in window.root.after.call_args_list], [0, 2_000, 4_000])
            for current in window.root.after.call_args_list:
                current.args[1]()

        self.assertFalse(window.ready_to_farm)
        self.assertEqual(beep.call_count, 3)
        self.assertIn("Bring the Lineage window to the foreground", window.notice.set.call_args.args[0])

    async def test_client_dead_state_does_not_override_positive_hp(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        session._apply({
            "type": "player-update",
            "reason": "die",
            "user": "0x1000",
            "name": "Test",
            "position": {"x": 10, "y": 20, "z": 30},
            "hp": 75,
            "maxHp": 100,
            "mp": 40,
            "maxMp": 50,
            "state": "dead",
            "target": None,
        })

        self.assertEqual(session.world.character.hp, 75)

    async def test_client_bow_gauge_sets_authoritative_attack_readiness(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        session.world.character.object_id = 0x1000
        session.world.target_id = 0x2000
        before = asyncio.get_running_loop().time()
        session._apply({
            "type": "attack-cooldown",
            "objectId": 1234567890,
            "target": "0x2000",
            "durationMs": 2965,
        })

        self.assertEqual(session.world.bow_attack, BowAttack(0x2000))
        self.assertEqual(session.world.attack_cycle, 1)
        self.assertGreaterEqual(session.world.attack_ready_at, before + 2.965)
        self.assertLess(session.world.attack_ready_at, before + 3.1)

        session._apply({
            "type": "attack-cooldown",
            "objectId": 1234567890,
            "durationMs": 0,
        })
        self.assertEqual(session.world.attack_cycle, 1)

    async def test_bow_cancellation_is_target_specific_and_preserves_the_cooldown(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        world = session.world
        world.target_id = 2
        world.attack_ready_at = session.events.loop.time() + 3
        world.bow_attack = BowAttack(2)
        ready_at = world.attack_ready_at

        session._apply({"type": "attack-canceled", "target": "0x3"})
        self.assertEqual(world.bow_attack, BowAttack(2))

        session._apply({"type": "attack-canceled", "target": "0x2"})
        self.assertEqual(world.bow_attack, BowAttack(2, canceled=True))
        self.assertEqual(world.attack_ready_at, ready_at)

        cancellation = world.bow_attack
        session._apply({"type": "attack-canceled", "target": "0x2"})
        self.assertIs(world.bow_attack, cancellation)

        session._apply({"type": "attack-cooldown", "target": "0x2", "durationMs": 2965})
        self.assertEqual(world.bow_attack, BowAttack(2))

    async def test_client_walks_into_range_and_picks_up_without_stopping(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        drop = Drop(0x4000, 57, Position(300, 0, 0), 10, 0x2000)
        session.world.drops[drop.object_id] = drop
        session._apply({"type": "movement-calibrated", "actor": "0x3000"})
        session.move_to = AsyncMock()
        session.stop_movement = AsyncMock()

        async def arrive(predicate, _timeout):
            session.world.character.position = drop.position
            session.moving = True

            return predicate()

        session.wait = AsyncMock(side_effect=arrive)
        await session.pickup(drop.object_id)

        session.move_to.assert_awaited_once_with(drop.position)
        session.stop_movement.assert_not_awaited()
        self.assertTrue(session.moving)
        exports.perform.assert_awaited_once_with("pickup", [drop.object_id], 1, ANY)

    async def test_client_far_pickup_without_calibration_falls_back(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        drop = Drop(0x4000, 57, Position(300, 0, 0), 10, 0x2000)
        session.world.drops[drop.object_id] = drop
        session.move_to = AsyncMock()
        await session.pickup(drop.object_id)

        session.move_to.assert_not_awaited()
        exports.perform.assert_awaited_once_with("pickup", [drop.object_id], 1, ANY)

    async def test_client_nearby_pickup_does_not_wait_for_movement(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        drop = Drop(0x4000, 57, Position(60, 0, 0), 10, 0x2000)
        session.world.drops[drop.object_id] = drop
        session.movement_ready = True
        session.move_to = AsyncMock()
        session.wait = AsyncMock()
        await session.pickup(drop.object_id)

        session.move_to.assert_not_awaited()
        session.wait.assert_not_awaited()
        exports.perform.assert_awaited_once_with("pickup", [drop.object_id], 1, ANY)

    async def test_client_ignored_pickup_movement_falls_back_after_one_second(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        drop = Drop(0x4000, 57, Position(300, 0, 0), 10, 0x2000)
        session.world.drops[drop.object_id] = drop
        session.movement_ready = True
        session.move_to = AsyncMock()
        session.wait = AsyncMock(return_value=False)
        await session.pickup(drop.object_id)

        session.wait.assert_awaited_once()
        self.assertEqual(session.wait.await_args.args[1], 1)
        exports.perform.assert_awaited_once_with("pickup", [drop.object_id], 1, ANY)

    async def test_client_pickup_uses_movement_completion_when_position_is_stale(self):
        exports = Mock(perform=AsyncMock(return_value=True))
        session = NativeClientSession(NativeClientEvents(), exports)
        drop = Drop(0x4000, 57, Position(300, 0, 0), 10, 0x2000)
        session.world.drops[drop.object_id] = drop
        session.movement_ready = True
        session.move_to = AsyncMock()
        session.stop_movement = AsyncMock()

        async def finish_movement(predicate, _timeout):
            session.movement_starts += 1
            session.moving = False

            return predicate()

        session.wait = AsyncMock(side_effect=finish_movement)
        await session.pickup(drop.object_id)

        session.stop_movement.assert_not_awaited()
        exports.perform.assert_awaited_once_with("pickup", [drop.object_id], 1, ANY)

    async def test_client_pickup_cancels_target_first(self):
        exports = Mock()
        session = NativeClientSession(NativeClientEvents(), exports)
        drop = Drop(0x4000, 57, Position(10, 0, 0), 10, 0x2000)
        session.world.drops[drop.object_id] = drop
        session.world.target_id = 0x2000
        actions = []

        async def cancel_target():
            actions.append("cancel")
            session.world.target_id = None

        async def perform(command, arguments):
            actions.append(command)

        session.cancel_target = cancel_target
        session._perform = perform
        await session.pickup(drop.object_id)

        self.assertEqual(actions, ["cancel", "pickup"])

    def test_npc_details_use_live_metadata_and_fallback_labels(self):
        self.assertEqual(display_details(7, {7: "Wolf"}, {}), NpcDetails("Wolf", ""))
        self.assertEqual(
            display_details(20325, {20325: "Goblin Raider"}, {20325: 5}),
            NpcDetails("Goblin Raider", "5"),
        )
        self.assertEqual(display_details(20326, {}, {}), NpcDetails("NPC #20326", ""))
        self.assertEqual(
            display_details(20325, {20325: "Goblin Raider"}, {20325: 5},
                            MonsterBehavior(aggro=False, social=True, social_range=300)),
            NpcDetails("Goblin Raider", "5", "No", "Yes"),
        )
        self.assertEqual(
            display_details(20001, {20001: "Gremlin"}, {}, MonsterBehavior(social=False, social_range=300)),
            NpcDetails("Gremlin", "", "—", "No"),
        )

    def test_farm_settings_persist_without_targets(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            _save_farm_settings(True, 275, path, monster_z_tolerance=725, aggro_range=850, radius=900)

            self.assertEqual(_load_farm_settings(path), (True, 275, 725, 850, 900, True))
            _save_farm_settings(True, 275, path, monster_z_tolerance=725, radius=900,
                                recenter_while_idle=False)
            self.assertEqual(_load_farm_settings(path), (True, 275, 725, 850, 900, False))
            _save_farm_settings(False, 180, path, monster_z_tolerance=500, radius=500)
            self.assertFalse(_load_farm_settings(path)[5])

            path.write_text(
                '{"maintain_distance": false, "retreat_distance": "bad", "aggro_range": 0}',
                encoding="utf-8",
            )
            self.assertEqual(
                _load_farm_settings(path),
                (False, DEFAULT_RETREAT_DISTANCE, DEFAULT_MONSTER_Z_TOLERANCE, DEFAULT_AGGRO_RADIUS,
                 DEFAULT_FARM_RADIUS, True),
            )

    def test_social_settings_keep_their_values_when_other_farm_settings_change(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            path.write_text('{"social_radius": 0, "social_count": -1}', encoding="utf-8")
            self.assertEqual(_load_social_settings(path), (DEFAULT_SOCIAL_RADIUS, 0))

            _save_farm_settings(False, 180, path, monster_z_tolerance=500, radius=500, social_settings=(250, 2))
            _save_farm_settings(True, 200, path, monster_z_tolerance=450, radius=600)

            self.assertEqual(_load_social_settings(path), (250, 2))

    def test_rest_settings_keep_defaults_for_old_files_and_preserve_zero_mp(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            path.write_text('{"radius": 900}', encoding="utf-8")
            self.assertEqual(_load_rest_settings(path), (55, 40))

            _save_farm_settings(False, 180, path, monster_z_tolerance=500, radius=900, rest_settings=(30, 0))
            _save_farm_settings(True, 200, path, monster_z_tolerance=450, radius=600)
            self.assertEqual(_load_rest_settings(path), (30, 0))

            path.write_text('{"rest_below": 90, "rest_mp_below": 0}', encoding="utf-8")
            self.assertEqual(_load_rest_settings(path), (55, 0))

    def test_panic_settings_are_disabled_by_default_and_survive_other_setting_changes(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            self.assertEqual(_load_panic_settings(path), (False, 15))

            _save_farm_settings(
                False,
                180,
                path,
                monster_z_tolerance=500,
                radius=900,
                panic_settings=(True, 18),
            )
            _save_farm_settings(True, 200, path, monster_z_tolerance=450, radius=600)
            self.assertEqual(_load_panic_settings(path), (True, 18))

            path.write_text('{"panic_enabled": true, "panic_below": 100}', encoding="utf-8")
            self.assertEqual(_load_panic_settings(path), (True, 15))

    def test_skill_priorities_persist_per_character(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            priorities = {"mage": (1177, 1184), "fighter": (3,)}
            _save_farm_settings(True, 275, path, monster_z_tolerance=725, radius=900, skill_priorities=priorities)
            _save_farm_settings(False, 275, path, monster_z_tolerance=725, radius=850)

            self.assertEqual(_load_skill_priorities(path), priorities)

    def test_skill_conditions_persist_per_character_without_changing_priorities(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            priorities = {"fighter": (56, 3)}
            conditions = {"fighter": {56: SkillConditions(65, 30)}, "mage": {56: SkillConditions(player_mp_above=0)}}
            _save_farm_settings(False, 180, path, monster_z_tolerance=500, radius=500, skill_priorities=priorities)
            self.assertEqual(_load_skill_conditions(path), {})

            _save_farm_settings(False, 180, path, monster_z_tolerance=500, radius=500, skill_conditions=conditions)
            _save_farm_settings(True, 200, path, monster_z_tolerance=500, radius=600)

            self.assertEqual(_load_skill_priorities(path), priorities)
            self.assertEqual(_load_skill_conditions(path), conditions)

    def test_buff_settings_persist_separately_from_combat_settings(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "farm-settings.json"
            combat = {"fighter": (56,)}
            buffs = {"fighter": (91, 1322)}
            conditions = {"fighter": {91: SkillConditions(player_mp_above=35)}}
            _save_farm_settings(False, 180, path, monster_z_tolerance=500, radius=500, skill_priorities=combat,
                                buff_priorities=buffs, buff_conditions=conditions)
            _save_farm_settings(True, 200, path, monster_z_tolerance=500, radius=600)

            self.assertEqual(_load_skill_priorities(path), combat)
            self.assertEqual(_load_skill_priorities(path, buff=True), buffs)
            self.assertEqual(_load_skill_conditions(path, buff=True), conditions)

    def test_target_snapshot_discovers_off_floor_types_but_counts_only_same_floor(self):
        position = Position(0, 0, 0)
        world = World(Character(1, "Test", position, 1, 100, 100, 50, 50))
        world.npcs.update({
            2: Npc(2, 7, Position(10, 0, 600), True),
            3: Npc(3, 8, Position(20, 0, 100), True),
            4: Npc(4, 9, Position(30, 0, 0), False),
            5: Npc(5, 10, Position(40, 0, 0), True, dead=True),
        })
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        worker._publish(world)
        snapshot = worker.events.get_nowait()

        self.assertEqual(snapshot.npc_ids, (7, 8))
        self.assertEqual(dict(snapshot.npc_counts), {8: 1})
        self.assertEqual(snapshot.npc_behaviors, ())

        world.npcs[2].behavior = MonsterBehavior(aggro=True, social=False)
        worker._monster_z_tolerance = 700
        worker._publish(world)
        snapshot = worker.events.get_nowait()
        self.assertEqual(dict(snapshot.npc_counts), {7: 1, 8: 1})
        self.assertEqual(dict(snapshot.npc_behaviors), {7: world.npcs[2].behavior})

    def test_run_snapshot_tracks_live_and_final_experience_per_hour(self):
        world = World(Character(1, "Test", Position(0, 0, 0), 1, 100, 100, 50, 50, 1_000))
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()
        report = FarmReport(elapsed=180)
        report.observe_experience(world.character.experience)
        world.character.experience = 1_300
        report.observe_experience(world.character.experience)

        worker._publish(world, report=report, elapsed=90)
        live = worker.events.get_nowait()
        worker._publish(world, report=report)
        final = worker.events.get_nowait()

        self.assertEqual((live.experience, live.experience_per_hour), (300, 12_000))
        self.assertEqual((final.experience, final.experience_per_hour), (300, 6_000))

        world.character.experience = 1_600
        worker._publish(world, report=report)
        after_run = worker.events.get_nowait()
        self.assertEqual((after_run.experience, after_run.experience_per_hour), (300, 6_000))

    def test_inventory_snapshot_aggregates_stacks_by_item_id(self):
        world = World(Character(1, "Test", Position(0, 0, 0), 1, 100, 100, 50, 50))
        world.inventory = {
            3: (57, 100),
            4: (10, 1),
            5: (57, 18),
        }
        world.inventory_names = {10: "Short Sword", 57: "Adena"}
        worker = RunWorker.__new__(RunWorker)
        worker.events = SimpleQueue()

        worker._publish(world)
        snapshot = worker.events.get_nowait()

        self.assertEqual(snapshot.inventory, ((10, 1), (57, 118)))
        self.assertEqual(snapshot.inventory_names, ((10, "Short Sword"), (57, "Adena")))

    def test_inventory_rows_use_known_names_and_item_id_fallbacks(self):
        rows = inventory_rows(
            ((57, 100), (10, 1), (57, 18), (0, 5), (11, 0)),
            ((57, "Adena"),),
        )

        self.assertEqual(rows, (
            InventoryRow(10, "Item #10", 1),
            InventoryRow(57, "Adena", 118),
        ))

    def test_dashboard_formats_experience_per_hour_from_a_snapshot(self):
        window = FarmWindow.__new__(FarmWindow)
        window.level = Mock()
        window.health = Mock()
        window.mana = Mock()
        window.experience_rate = Mock()
        window.hp_bar = Mock()
        window.mp_bar = Mock()
        window._show_attackers = Mock()
        window.inventory_tab = Mock()

        window._show_snapshot(RunSnapshot(
            1,
            100,
            100,
            50,
            50,
            experience=12_345,
            experience_per_hour=34_567.8,
        ))

        window.experience_rate.set.assert_called_once_with("EXP 12,345 · 34,568/hour")
        window.inventory_tab.observe.assert_called_once_with("", (), ())

    def test_farm_report_calculates_kills_and_experience_per_hour(self):
        report = FarmReport(kills=3, elapsed=180)
        report.observe_experience(1_000)
        report.observe_experience(1_300)

        self.assertEqual(report.kill_rate(), 60)
        self.assertEqual(report.kill_rate(90), 120)
        self.assertEqual(report.experience_rate(), 6_000)
        self.assertEqual(report.experience_rate(90), 12_000)
        self.assertEqual(report.summary()["kills_per_hour"], 60)
        self.assertEqual(report.summary()["experience"], 300)
        self.assertEqual(report.summary()["experience_per_hour"], 6_000)

    def test_monster_wiki_parses_and_persists_c1_monster_details(self):
        page = """
            <h1 class="txt_title_m3 top_space_16">Goblin Raider</h1>
            <div class="txt_monster_3">Level:</div>
            <div class="text_item2 left_align mg_left_9">5</div>
            <div class="monster_row">
              <div class="txt_monster_3 width_86">Aggro:</div>
              <div class="text_item2 left_align">Yes <span>[ Range 1,000 ]</span></div>
            </div>
            <div class="monster_row">
              <div class="txt_monster_3 width_86">Social:</div>
              <div class="text_item2 left_align">No <span>[ Follow range 300 ]</span></div>
            </div>
            <div v-show="isShowingTab('drops')">
              <div class="drops_row table_row_a">
                <a class="txt_table_3" href="/c1/item/57/adena/">Adena</a>
                <div class="txt_table_6 quest3">70 %</div>
                <div class="txt_table_6 quest3">25 - 35</div>
                <div class="txt_table_6 quest3 item_type">Asset</div>
              </div>
            </div>
            <div v-show="isShowingTab('spoils')">
              <div class="drops_row table_row_a">
                <a class="txt_table_3" href="/c1/item/1866/suede/">Suede</a>
                <div class="txt_table_6 quest3">1.5 %</div>
                <div class="txt_table_6 quest3">1</div>
                <div class="txt_table_6 quest3 item_type">Material</div>
              </div>
            </div>
        """
        details = parse_monster_page(20325, "https://example.test/goblin-raider/", page)

        self.assertEqual(details.name, "Goblin Raider")
        self.assertEqual(details.level, 5)
        self.assertEqual(details.behavior, MonsterBehavior(aggro=True, aggro_range=1000, social=False, social_range=300))
        self.assertEqual(details.drops, (
            MonsterDrop(57, "Adena", "70 %", "25 - 35", "drop"),
            MonsterDrop(1866, "Suede", "1.5 %", "1", "spoil"),
        ))

        with TemporaryDirectory() as temporary:
            cache_path = Path(temporary) / "monsters.json"
            wiki = MonsterWiki(cache_path)
            with patch.object(wiki, "_fetch", return_value=details):
                self.assertEqual(wiki.get(20325), details)

            self.assertEqual(MonsterWiki(cache_path).cached(20325), details)

    def test_item_wiki_parses_and_persists_c1_item_names(self):
        page = """
            <html>
              <head>
                <title>Adena - Lineage 2 C1 Items • lineage2wiki.org</title>
                <meta property="og:title" content="Adena - Lineage 2 C1 Items • lineage2wiki.org">
              </head>
            </html>
        """
        details = parse_item_page(57, "https://example.test/c1/item/57/adena/", page)

        self.assertEqual(details, ItemDetails(57, "Adena", "https://example.test/c1/item/57/adena/"))

        with TemporaryDirectory() as temporary:
            cache_path = Path(temporary) / "items.json"
            wiki = ItemWiki(cache_path)
            with patch.object(wiki, "_fetch", return_value=details):
                self.assertEqual(wiki.get(57), details)

            reopened = ItemWiki(cache_path)
            self.assertEqual(reopened.cached(57), details)
            with patch.object(reopened, "_fetch") as fetch:
                self.assertEqual(reopened.get(57), details)

            fetch.assert_not_called()

    def test_monster_wiki_backfills_old_cache_without_losing_metadata(self):
        old = {"name": "Goblin Raider", "level": 5, "url": "https://example.test/",
               "drops": [{"item_id": 57, "name": "Adena", "chance": "70 %", "quantity": "25 - 35", "kind": "drop"}]}

        with TemporaryDirectory() as temporary:
            cache_path = Path(temporary) / "monsters.json"
            cache_path.write_text(json.dumps({"version": 1, "monsters": {"20325": old, "20326": old}}),
                                  encoding="utf-8")
            wiki = MonsterWiki(cache_path)
            cached = wiki.cached(20325)
            self.assertIsNone(cached.behavior)
            self.assertEqual(cached.drops[0].quantity, "25 - 35")
            refreshed = MonsterDetails(20325, cached.name, cached.level, cached.url, cached.drops,
                                       MonsterBehavior(aggro=False, social=True, social_range=300))

            with patch.object(wiki, "_fetch", side_effect=[MonsterWikiError("temporarily unavailable"), refreshed]) as fetch:
                with self.assertRaises(MonsterWikiError):
                    wiki.get(20325)

                self.assertEqual(wiki.cached(20325), cached)
                self.assertEqual(wiki.get(20325), refreshed)
                self.assertEqual(wiki.get(20325), refreshed)
                self.assertEqual(fetch.call_count, 2)

            reopened = MonsterWiki(cache_path)
            self.assertEqual(reopened.cached(20325), refreshed)
            self.assertIsNone(reopened.cached(20326).behavior)
            self.assertEqual(reopened.cached(20326).drops, cached.drops)

    async def test_monster_wiki_enriches_npcs_without_blocking_native_events(self):
        behavior = MonsterBehavior(aggro=False, social=True, social_range=300)
        details = MonsterDetails(20325, "Goblin Raider", 5, "https://example.test/", behavior=behavior)
        wiki = Mock()
        wiki.cached.return_value = MonsterDetails(20325, "Goblin Raider", 5, "https://example.test/")
        wiki.get.return_value = details
        session = NativeClientSession(NativeClientEvents(), Mock(), wiki)
        npc_info = {
            "type": "npc-info",
            "user": "0x2000",
            "npcId": 20325,
            "name": "Goblin Raider",
            "attackable": True,
            "position": {"x": 1, "y": 2, "z": 3},
        }
        session._apply(npc_info)
        self.assertEqual(session.world.npcs[0x2000].level, 5)
        self.assertIsNone(session.world.npcs[0x2000].behavior)
        await session.monster_tasks[20325]

        self.assertEqual(session.world.npcs[0x2000].behavior, behavior)
        wiki.cached.return_value = details
        session._apply(npc_info)
        self.assertEqual(session.world.npcs[0x2000].behavior, behavior)
        wiki.get.assert_called_once_with(20325)
        await session.close()

    async def test_item_wiki_enriches_inventory_without_blocking_native_events(self):
        details = ItemDetails(57, "Adena", "https://example.test/c1/item/57/adena/")
        wiki = Mock()
        wiki.cached.return_value = None
        wiki.get.return_value = details
        session = NativeClientSession(NativeClientEvents(), Mock(), item_wiki=wiki)

        session._apply({
            "type": "inventory-snapshot",
            "items": [{"objectId": 3, "itemId": 57, "count": 100}],
        })

        self.assertEqual(session.world.inventory, {3: (57, 100)})
        self.assertNotIn(57, session.world.inventory_names)

        await session.item_tasks[57]

        self.assertEqual(session.world.inventory_names, {57: "Adena"})
        wiki.get.assert_called_once_with(57)
        await session.close()

    def test_client_player_info_does_not_overwrite_total_experience_with_skill_points(self):
        source = build_agent_source()

        self.assertIn('"playerInfoHpOffset": 72', source)
        self.assertIn('"playerInfoMaxHpOffset": 76', source)
        self.assertIn('"playerInfoMpOffset": 80', source)
        self.assertIn('"playerInfoMaxMpOffset": 84', source)
        self.assertIn("send({ type: 'experience-update', experience: player.experience })", source)
        self.assertNotIn("player.experience = info.experience", source)
        self.assertNotIn("playerInfoExperienceHighOffset", source)
        self.assertNotIn("playerInfoExperienceLowOffset", source)

    def test_client_attack_uses_live_request_interface_and_player_location(self):
        source = build_agent_source()

        self.assertIn('"actionRequestRva": 3073008', source)
        self.assertIn("const requestInterface = clientState.add(config.requestInterfaceOffset)", source)
        self.assertIn("location.writeFloat(player.position.x)", source)
        self.assertIn("actionRequest(requestInterface, objectId, location, 0)", source)
        self.assertIn("pendingSkillCast !== null || now < localSkillBusyUntil", source)
        self.assertIn('"skillStartConfirmationMs": 3000', source)
        self.assertNotIn("actionRequestsByObjectId", source)
        self.assertIn("command.reject(error instanceof Error ? error : new Error(String(error)))", source)
        self.assertIn("drop.source = previous.source", source)
        self.assertIn("emitNpcPosition(user, origin)", source)
        self.assertIn("emitNpcPosition(user, position)", source)
        self.assertIn("npcIdsByUser.set(user, identity.npcId)", source)
        self.assertIn("npcIdsByUser.set(target.toString(), identity.npcId)", source)
        self.assertIn("!currentTarget.equals(user) && !isMainUser(user)", source)
        self.assertIn("type: 'target-unselected-ignored'", source)
        self.assertIn("type: 'pickup-dispatched'", source)
        self.assertIn("type: 'move-dispatched'", source)
        self.assertIn("playerDeathPending = true", source)
        self.assertIn("type: 'player-die-ignored'", source)
        self.assertIn("return user.equals(playerUser)", source)
        self.assertIn("adoptMainUser(user)", source)
        self.assertIn("discoverMainUser(this.user)", source)
        self.assertIn('"playerPositionSampleIntervalMs": 100', source)
        self.assertIn("samplePlayerPosition()", source)
        self.assertIn("emitPlayer('position')", source)
        self.assertIn("type: 'attack-cooldown'", source)
        self.assertIn("objectId !== playerObjectId", source)
        self.assertIn("gaugeType !== config.bowAttackGaugeType", source)
        self.assertIn('"bowAttackGaugeType": 1', source)
        self.assertIn('"paramStackTop": "?Top@L2ParamStack@@QAE_JXZ"', source)
        self.assertNotIn("RequestAttack", source)

    def test_client_actions_preserve_an_internal_viewport_while_backgrounded(self):
        source = build_agent_source(0x1234)

        self.assertIn('"gameWindow": 4660', source)
        self.assertIn("function installBackgroundMovement(winDrv)", source)
        self.assertIn("Interceptor.replaceFast(address, replacement)", source)
        self.assertIn("function withClientFocus(action)", source)
        self.assertIn("clientFocusOverride = true", source)
        self.assertIn("clientFocusOverride = previous", source)
        self.assertIn("focusSensitiveCommands.has(command.name)", source)
        self.assertIn("message === config.windowKillFocus", source)
        self.assertIn("postMessage(gameWindow, config.windowSetFocus", source)
        self.assertIn("user32.getExportByName('SendMessageW')", source)
        self.assertIn("function activateClientViewport()", source)
        self.assertIn("[config.windowActivateApp, 1, 0]", source)
        self.assertIn("[config.windowNcActivate, 1, 0]", source)
        self.assertIn("withClientFocus(activateClientViewport)", source)
        self.assertIn("winDrv.getExportByName(config.viewportCauseInputEvent)", source)
        self.assertIn("function pulseMouseClick()", source)
        self.assertIn("causeInputEvent(", source)
        self.assertIn("const mouseClick = pulseMouseClick()", source)
        self.assertIn("return mouseClick.performed", source)
        self.assertIn("config.mouseOneInputKey", source)
        self.assertIn("config.pressInputAction", source)
        self.assertIn("config.releaseInputAction", source)
        self.assertIn('"mouseOneInputKey": 1', source)
        self.assertIn('"pressInputAction": 1', source)
        self.assertIn('"releaseInputAction": 3', source)
        self.assertIn("writeVector(clientState.add(config.manualMovementTargetOffset), target)", source)
        self.assertIn(".add(config.manualMovementPostVtableOffset)", source)
        self.assertIn("postMovement(clientState, 1)", source)
        self.assertIn("clientState.add(config.manualMovementStateOffset).writeU32(1)", source)
        self.assertIn('"manualMovementTargetOffset": 560', source)
        self.assertIn('"manualMovementStateOffset": 108', source)
        self.assertIn('"manualMovementPostVtableOffset": 580', source)
        self.assertIn("command.name === 'refresh-input-context'", source)
        self.assertIn("command.name === 'probe-self-selection'", source)
        self.assertIn("type: 'client-action-stalled'", source)
        self.assertIn('"windowActivateApp": 28', source)
        self.assertIn('"windowNcActivate": 134', source)

    def test_client_refreshes_movement_actor_after_a_pawn_transition(self):
        source = build_agent_source()

        self.assertIn("function resolveMovementContext()", source)
        self.assertIn("const currentActor = getMyPawn(game)", source)
        self.assertIn("level = getMasterLevel(game)", source)
        self.assertIn("movementActor = currentActor", source)
        self.assertIn("reason: 'pawn-transition'", source)
        self.assertNotIn("The calibrated C1 movement actor has no level.", source)

    def test_client_emits_human_check_events(self):
        source = build_agent_source()

        self.assertIn("?MakeBotCaptChaImage@UGameEngine@@UAEXABHPBE@Z", source)
        self.assertIn("?NotifyCaptchaImage@UGameEngine@@UAEXPAVUTexture@@@Z", source)
        self.assertIn("send({ type: 'captcha-challenge', source: name })", source)
        self.assertIn('"setDialogBoxRva": 7625200', source)
        self.assertIn("nwindow.base.add(config.setDialogBoxRva)", source)
        self.assertIn("send({ type: 'dialog-box', source: 'NCModalessDialogBox::SetDialogBox' })", source)
        self.assertIn("findReflectedFunction('SetHtmlDialogMsg'", source)
        self.assertIn("send({ type: 'html-dialog', source: 'SetHtmlDialogMsg' })", source)

    def test_client_dispatches_restart_and_emits_the_server_result(self):
        source = build_agent_source()

        self.assertIn('"restartResponseResultRva": 3987645', source)
        self.assertIn("dispatchReflected('ExecRestart', config.restartFunctionNames, null)", source)
        self.assertIn('"Function NWindow.UIScript.ExecRestart"', source)
        self.assertIn("const accepted = this.context.ebx.toInt32() !== 0", source)
        self.assertIn("type: 'restart-response'", source)
        self.assertIn("worldReady = false", source)
        self.assertIn("movementActor = ptr(0)", source)
        self.assertIn("resetSkillWorld()", source)

    def test_client_captures_the_selected_character_and_dispatches_reentry(self):
        source = build_agent_source()

        self.assertIn("findReflectedFunction(\n                    'RequestCharacterSelect'", source)
        self.assertIn("selectedCharacterIndex = candidate", source)
        self.assertIn("command.name === 'reenter'", source)
        self.assertIn("parameters.writeS32(selectedCharacterIndex)", source)
        self.assertIn("refreshMovementActor('world-entry')", source)

    def test_client_marks_other_player_skill_casts_against_npcs(self):
        source = build_agent_source()

        self.assertIn("!caster.isNull() && !npcIdsByUser.has(attacker) && npcIdsByUser.has(target)", source)
        self.assertIn("otherPlayerAttackTimes.set(target, Date.now())", source)
        self.assertIn("type: 'skill-attack', attacker, target, otherPlayer: true, hit: false", source)

    def test_client_treats_unknown_nonself_attackers_as_external_after_pointer_reuse(self):
        source = build_agent_source()

        self.assertIn("const otherPlayer = !attackerUser.isNull() && !isMainUser(attackerUser) &&", source)
        self.assertIn("!npcIdsByUser.has(attacker);", source)
        self.assertIn("playerUsers.add(identity);", source)
        self.assertIn("npcIdsByUser.delete(identity);", source)

    @unittest.skipUnless(os.name == "nt", "C1 window lookup requires Windows")
    def test_client_window_lookup_serializes_the_native_window_handle(self):
        fake_process = r"""
function Get-Process {
    [PSCustomObject]@{
        Id = 123
        MainWindowHandle = [IntPtr]456
        Path = $env:C1BOT_HOOK_CLIENT
    }
}
"""
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", fake_process + WINDOW_LOOKUP],
            env={**os.environ, "C1BOT_HOOK_CLIENT": r"C:\Game\L2.bin"},
            capture_output=True,
            text=True,
            timeout=8,
            check=True,
        )

        self.assertEqual(result.stdout.strip(), "123,456")
        self.assertEqual(result.stderr, "")

    def test_concave_boundary_rejects_crossing_and_other_floors(self):
        boundary = FarmBoundary(((0, 0), (10, 0), (10, 10), (7, 10), (7, 3), (3, 3), (3, 10), (0, 10)), 0)
        left, right = Position(1, 8, 0), Position(9, 8, 0)

        self.assertTrue(boundary.contains(left))
        self.assertTrue(boundary.contains(right))
        self.assertFalse(boundary.allows(left, right))
        self.assertFalse(boundary.allows_xy(left, right))
        self.assertTrue(boundary.allows(left, Position(1, 1, 0)))
        self.assertTrue(boundary.allows_xy(left, Position(1, 1, 600)))
        self.assertFalse(boundary.contains(Position(1, 1, 501)))
        self.assertFalse(boundary.contains(Position(0, 1, 0)))

        with self.assertRaises(ValueError):
            FarmBoundary(((0, 0), (10, 10), (0, 10), (10, 0)), 0)

    def test_boundary_exit_requires_continuous_failure_and_explains_reason(self):
        boundary = FarmBoundary(((0, 0), (10, 0), (10, 10), (0, 10)), 0)
        guard = BoundaryExitGuard()
        outside = Position(11, 5, 0)

        self.assertIsNone(guard.check(boundary, outside, 0))
        self.assertIsNone(guard.check(boundary, outside, 0.9))
        self.assertEqual(
            guard.check(boundary, outside, 1.0),
            "character crossed the drawn boundary at X 11, Y 5",
        )

        self.assertIsNone(guard.check(boundary, Position(5, 5, 0), 1.1))
        self.assertIsNone(guard.check(boundary, Position(5, 5, 501), 2.0))
        self.assertEqual(
            guard.check(boundary, Position(5, 5, 501), 3.0),
            "character left the drawn floor: current Z 501, area Z 0",
        )

    async def test_waits_for_explicit_death_and_records_loot(self):
        session = ScriptedSession()
        world = session.world
        world.character.hp = 50
        session.events.append(lambda: world.drops.update({6: Drop(6, 1835, world.character.position, 2, 2)}))
        with patch("c1bot.farm.RECOVERY_STANCE_TIMEOUT", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 10, 1, 0.55))
        summary = report.summary()

        self.assertEqual(report.kills, 1)
        self.assertEqual(world.inventory, {3: (57, 8), 6: (1835, 2)})
        self.assertEqual(summary["loot_by_item_id"], {1835: 2})
        self.assertEqual(summary["experience"], 0)
        self.assertEqual(summary["experience_per_hour"], 0)
        self.assertEqual(report.missed_pickups, 0)
        self.assertEqual(session.world.character.hp, 100)
        self.assertEqual(session.sit_requests, 2)
        self.assertFalse(session.world.sitting)

    async def test_client_loot_confirms_pickups_while_inventory_is_stale(self):
        events = NativeClientEvents()
        target = Npc(2, 20325, Position(0, 0, 0), True)
        adena = Drop(3, 57, Position(10, 0, 0), 34, target.object_id)
        item = Drop(4, 112, Position(30, 0, 0), 1, target.object_id)

        def receive_pickup(drop):
            events._enqueue({"type": "drop-delete", "objectId": drop.object_id})
            events._enqueue({
                "type": "drop-pickup", "objectId": drop.object_id, "itemId": drop.item_id, "count": drop.count,
            })

        async def perform(action, arguments, _command_id, _expires_at):
            self.assertEqual((action, arguments), ("pickup", [adena.object_id]))
            receive_pickup(item)
            events._enqueue({"type": "inventory-count", "itemId": adena.item_id, "count": 4541})
            receive_pickup(adena)

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)
        session.world.inventory[10] = (adena.item_id, 4541)
        session.world.drops = {drop.object_id: drop for drop in (adena, item)}
        session.observe = AsyncMock()
        report = FarmReport()

        await _loot(session, target, report, FarmRadius(target.position, 100))

        self.assertEqual(report.missed_pickups, 0)
        self.assertEqual(report.loot, {item.item_id: 1})
        self.assertEqual(session.world.count_item(adena.item_id), 4541)
        self.assertEqual(session.world.count_item(item.item_id), 0)
        exports.perform.assert_awaited_once_with("pickup", [adena.object_id], 1, ANY)

        events._enqueue({"type": "inventory-count", "itemId": adena.item_id, "count": 4575})
        events._enqueue({"type": "inventory-count", "itemId": item.item_id, "count": 1})
        await session.wait(lambda: session.world.count_item(item.item_id) == 1, 0.1)
        self.assertEqual(session.world.count_item(adena.item_id), 4575)
        self.assertEqual(session.world.count_item(item.item_id), 1)

    async def test_loot_recalculates_the_nearest_remaining_drop_after_each_pickup(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        drops = (
            Drop(10, 57, Position(100, 0, 0), 1, target.object_id),
            Drop(11, 57, Position(-150, 0, 0), 1, target.object_id),
            Drop(12, 57, Position(160, 0, 0), 1, target.object_id),
        )
        world.drops = {drop.object_id: drop for drop in drops}
        order = []

        async def pickup(object_id):
            drop = world.drops.pop(object_id)
            order.append(object_id)
            world.character.position = drop.position
            world.pickups.add(object_id)

        session.pickup = pickup

        await _loot(session, target, FarmReport(), FarmRadius(Position(0, 0, 0), 500))

        self.assertEqual(order, [10, 12, 11])

    async def test_loot_sweep_stops_before_another_pickup_when_attacked(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        attacker = Npc(4, 7, Position(30, 0, 0), True)
        world.add_npc(attacker)
        world.drops = {
            10: Drop(10, 112, Position(10, 0, 0), 1, target.object_id),
            11: Drop(11, 113, Position(20, 0, 0), 1, target.object_id),
        }

        async def pickup(_object_id):
            session.events.append(
                lambda: world.record_attack(attacker.object_id, world.character.object_id, hit=False),
            )

        session.pickup = AsyncMock(side_effect=pickup)
        report = FarmReport()

        completed = await _loot_sources(
            session,
            (target.object_id,),
            report,
            FarmRadius(target.position, 100),
            interrupted=lambda: bool(world.recent_attackers()),
        )

        self.assertFalse(completed)
        session.pickup.assert_awaited_once_with(10)
        self.assertEqual(report.missed_pickups, 0)

    async def test_loot_skips_routes_that_cross_an_aggressive_mob_safety_range(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        aggressor = Npc(
            4,
            7,
            Position(100, 200, 0),
            True,
            behavior=MonsterBehavior(aggro=True, aggro_range=1000),
        )
        safe = Drop(10, 112, Position(-100, 0, 0), 1, target.object_id)
        blocked = Drop(11, 113, Position(200, 0, 0), 1, target.object_id)
        world.add_npc(aggressor)
        world.drops = {drop.object_id: drop for drop in (safe, blocked)}
        picked_up = []

        async def pickup(object_id):
            drop = world.drops.pop(object_id)
            picked_up.append(object_id)
            world.character.position = drop.position
            world.pickups.add(object_id)

        session.pickup = AsyncMock(side_effect=pickup)
        profile = FarmProfile(frozenset({1}), 500, 10, 1, 0.55, aggro_range=50)

        with self.assertLogs("c1bot.farm", level="INFO") as logs:
            completed = await _loot_sources(
                session,
                (target.object_id,),
                FarmReport(),
                FarmRadius(target.position, 500),
                profile=profile,
            )

        self.assertTrue(completed)
        self.assertEqual(picked_up, [safe.object_id])
        self.assertTrue(any("pickup route enters the safety range" in message for message in logs.output))

    async def test_client_loot_requires_player_pickup_event_even_when_drop_disappears(self):
        events = NativeClientEvents()
        target = Npc(2, 20325, Position(0, 0, 0), True)
        drop = Drop(3, 112, Position(10, 0, 0), 1, target.object_id)

        async def perform(action, arguments, _command_id, _expires_at):
            self.assertEqual((action, arguments), ("pickup", [drop.object_id]))
            events._enqueue({"type": "drop-delete", "objectId": drop.object_id})
            events._enqueue({"type": "inventory-count", "itemId": drop.item_id, "count": 1})

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)
        session.world.drops[drop.object_id] = drop
        session.observe = AsyncMock()
        wait = session.wait

        async def wait_briefly(predicate, timeout):
            return await wait(predicate, min(timeout, 0.05))

        session.wait = wait_briefly
        report = FarmReport()

        with self.assertLogs("c1bot.farm", level="WARNING"):
            await _loot(session, target, report, FarmRadius(target.position, 100))

        self.assertEqual(report.missed_pickups, 1)
        self.assertEqual(report.loot, {})
        self.assertEqual(session.world.count_item(drop.item_id), 1)
        exports.perform.assert_awaited_once_with("pickup", [drop.object_id], 1, ANY)

    async def test_target_search_waits_until_a_mob_respawns(self):
        session = ScriptedSession()
        ready = False
        waits = 0

        async def wait(predicate, _timeout):
            nonlocal ready, waits
            waits += 1

            if waits == 4:
                ready = True

            return predicate()

        session.wait = wait
        await _wait_for_target(session, lambda: ready)

        self.assertEqual(waits, 4)

    async def test_idle_recenter_moves_continuously_to_a_point_near_the_farming_anchor(self):
        session = ScriptedSession()
        session.world.character.position = Position(300, 0, 0)
        session.world.npcs[2].dead = True
        session.move_to = AsyncMock(wraps=session.move_to)
        profile = FarmProfile(frozenset({1}), 500, 0.05, None, 0.55, center=Position(0, 0, 0))

        with (patch("c1bot.farm.IDLE_RECENTER_DELAY", 0),
              patch("c1bot.farm.random.uniform", return_value=0)):
            report = await farm(session, profile)

        self.assertEqual(report.stop_reason, "time limit")
        session.move_to.assert_awaited_once_with(Position(0, 0, 0))

    async def test_idle_recenter_can_be_disabled(self):
        session = ScriptedSession()
        session.world.character.position = Position(300, 0, 0)
        session.world.npcs[2].dead = True
        session.move_to = AsyncMock(wraps=session.move_to)
        profile = FarmProfile(frozenset({1}), 500, 0.03, None, 0.55, center=Position(0, 0, 0),
                              recenter_while_idle=False)

        with patch("c1bot.farm.IDLE_RECENTER_DELAY", 0):
            await farm(session, profile)

        session.move_to.assert_not_awaited()

    async def test_idle_recenter_does_not_cross_an_aggressive_mob_safety_range(self):
        session = ScriptedSession()
        world = session.world
        world.character.position = Position(300, 0, 0)
        world.npcs[2].dead = True
        world.add_npc(Npc(
            3,
            7,
            Position(150, 150, 0),
            True,
            behavior=MonsterBehavior(aggro=True, aggro_range=1000),
        ))
        session.move_to = AsyncMock(wraps=session.move_to)
        profile = FarmProfile(frozenset({1}), 500, 0.03, None, 0.55,
                              center=Position(0, 0, 0), aggro_range=50)

        with (patch("c1bot.farm.IDLE_RECENTER_DELAY", 0),
              patch("c1bot.farm.random.uniform", return_value=0)):
            await farm(session, profile)

        session.move_to.assert_not_awaited()

    async def test_idle_recenter_stops_as_soon_as_a_target_appears(self):
        session = ScriptedSession()
        world = session.world
        world.character.position = Position(300, 0, 0)
        world.npcs[2].dead = True

        async def move_to(_destination):
            session.moving = True
            session.movement_starts += 1
            session.events.append(lambda: setattr(world.npcs[2], "dead", False))

        session.move_to = AsyncMock(side_effect=move_to)
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        profile = FarmProfile(frozenset({1}), 500, 1, 1, 0.55, center=Position(0, 0, 0))

        with (patch("c1bot.farm.IDLE_RECENTER_DELAY", 0),
              patch("c1bot.farm.random.uniform", return_value=0)):
            report = await farm(session, profile)

        self.assertEqual(report.kills, 1)
        session.move_to.assert_awaited_once_with(Position(0, 0, 0))
        session.stop_movement.assert_awaited()

    async def test_farming_refreshes_attack_instead_of_switching_after_combat_timeout(self):
        session = ScriptedSession()
        world = session.world
        attacks = 0

        async def attack(object_id):
            nonlocal attacks
            hits = world.attacks.get(object_id, 0)
            attacks += 1
            world.attack_attempts[object_id] = attacks
            world.attacks[object_id] = attacks

            if attacks == 2:
                session.events.extend((
                    lambda: setattr(world.npcs[object_id], "dead", True),
                    lambda: world.deaths.update({object_id: 1}),
                ))

            return hits

        session.attack = AsyncMock(side_effect=attack)
        session.cancel_target = AsyncMock(wraps=session.cancel_target)
        with patch("c1bot.farm.ATTACK_REFRESH_INTERVAL", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 90, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.attack.await_args_list, [call(2), call(2)])
        session.cancel_target.assert_not_awaited()

    async def test_bow_retry_timing_after_stalls_cancellations_and_automatic_shots(self):
        cases = (
            ("stalled", None, None, 103.25),
            ("canceled during cooldown", 101.0, None, 103.05),
            ("canceled during grace", 103.1, None, 103.1),
            ("automatic", None, 103.1, None),
            ("automatic after cancel", 101.0, 103.02, None),
        )
        for description, cancel_at, automatic_at, retry_at in cases:
            with self.subTest(description=description):
                session = ScriptedSession()
                world = session.world
                world.ranged_weapon = True
                npc = world.npcs[2]
                profile = FarmProfile(frozenset({1}), 500, 10, 1, 0.55)
                now = 100.0
                requests = []
                timed_events = []

                def start_shot():
                    world.attack_ready_at = now + 3
                    world.attack_cycle += 1
                    world.bow_attack = BowAttack(npc.object_id)
                    world.record_attack(world.character.object_id, npc.object_id, False)

                def cancel_shot():
                    world.bow_attack = BowAttack(npc.object_id, canceled=True)

                def finish_fight():
                    world.record_attack(world.character.object_id, npc.object_id, True)
                    world.deaths[npc.object_id] = 1

                async def attack(_object_id):
                    requests.append(now)
                    if len(requests) == 1:
                        timed_events.append((now, start_shot))
                        if cancel_at is not None:
                            timed_events.append((cancel_at, cancel_shot))

                        if automatic_at is not None:
                            timed_events.extend(((automatic_at, start_shot), (103.5, finish_fight)))
                    else:
                        finish_fight()

                    return 0

                async def wait(predicate, timeout):
                    nonlocal now
                    deadline = now + timeout
                    while not predicate() and timed_events and timed_events[0][0] <= deadline:
                        now, event = timed_events.pop(0)
                        event()

                    if not predicate():
                        now = deadline

                    return predicate()

                session.attack = attack
                session.wait = wait
                with patch("c1bot.farm.asyncio.get_running_loop", return_value=Mock(time=lambda: now)):
                    outcome = await _fight(session, npc, FarmReport(), world.character.position, profile)

                self.assertEqual(outcome, FightOutcome.KILLED)
                if retry_at is None:
                    self.assertEqual(requests, [100.0])
                else:
                    self.assertEqual(len(requests), 2)
                    self.assertAlmostEqual(requests[1], retry_at)

    async def test_stalled_bow_after_a_cast_gets_one_target_reset(self):
        for recovers in (True, False):
            with self.subTest(recovers=recovers):
                session = ScriptedSession()
                world = session.world
                world.ranged_weapon = True
                world.combat_skills = {56: CombatSkill(56, "Power Shot", 1, 21, 700)}
                target = world.npcs[2]
                target.position = Position(100, 0, 0)
                for object_id, y in ((3, 100), (4, -100)):
                    world.add_npc(Npc(object_id, 7, Position(-50, y, 0), True,
                                      behavior=MonsterBehavior(aggro=True, aggro_range=300)))

                now = 100.0
                requests = []

                async def cast(_skill, _target, *, conditions, on_start):
                    world.skill_ready_at[56] = now + 60
                    on_start()

                    return 0

                async def attack(object_id):
                    requests.append(now)
                    if recovers and len(requests) == 4:
                        world.record_attack(world.character.object_id, object_id, True)
                        world.deaths[object_id] = 1

                    return 0

                async def wait(predicate, timeout):
                    nonlocal now
                    if not predicate():
                        now += timeout

                    return predicate()

                session.cast_skill = cast
                session.attack = attack
                session.wait = wait
                session.cancel_target = AsyncMock(wraps=session.cancel_target)
                session.select = AsyncMock(wraps=session.select)
                session.move_to = AsyncMock(wraps=session.move_to)
                profile = FarmProfile(frozenset({1}), 500, 30, 1, 0.55, maintain_distance=True, skill_priority=(56,))
                with (patch("c1bot.farm.asyncio.get_running_loop", return_value=Mock(time=lambda: now)),
                      self.assertLogs("c1bot.farm", level="INFO") as activity):
                    outcome = await _fight(session, target, FarmReport(), world.character.position, profile)

                expected_requests = [100.0, 101.0, 102.0, 103.0]
                if not recovers:
                    expected_requests.extend((104.0, 105.0))

                self.assertEqual(outcome, FightOutcome.KILLED if recovers else FightOutcome.FAILED)
                self.assertEqual(requests, expected_requests)
                self.assertEqual(session.select.await_args_list, [call(2), call(2, force=True)])
                session.cancel_target.assert_not_awaited()
                session.move_to.assert_not_awaited()
                self.assertEqual(sum("Holding position" in message for message in activity.output), 1)

    async def test_combat_uses_first_eligible_skill_and_confirms_its_kill(self):
        session = ScriptedSession()
        world = session.world
        world.npcs[2].position = Position(100, 0, 0)
        world.combat_skills = {
            3: CombatSkill(3, "Power Strike", 1, 10, 50),
            105: CombatSkill(105, "Freezing Strike", 1, 51, 600),
            1184: CombatSkill(1184, "Ice Bolt", 1, 20, 600),
            1177: CombatSkill(1177, "Wind Strike", 1, 9, 600),
            1175: CombatSkill(1175, "Aqua Swirl", 1, 15, 600),
        }
        world.skill_ready_at[1184] = asyncio.get_running_loop().time() + 60

        async def cast_skill(_skill_id, target, *, conditions, on_start):
            on_start()
            hits = await ScriptedSession.attack(session, target)
            await session.observe(0)

            return hits

        session.cast_skill = AsyncMock(side_effect=cast_skill)
        session.attack = AsyncMock()
        profile = FarmProfile(frozenset({1}), 500, 5, 1, 0.55, skill_priority=(3, 105, 1184, 1177, 1175))
        report = await farm(session, profile)

        session.cast_skill.assert_awaited_once_with(1177, 2, conditions=None, on_start=ANY)
        session.attack.assert_not_awaited()
        self.assertEqual(report.kills, 1)

    async def test_unconfirmed_skill_falls_back_to_basic_attack(self):
        session = ScriptedSession()
        session.world.combat_skills = {32042: CombatSkill(32042, "Learned skill", 1, None, None)}
        session.cast_skill = AsyncMock(return_value=0)
        session.attack = AsyncMock(wraps=session.attack)
        profile = FarmProfile(frozenset({1}), 500, 5, 1, 0.55, skill_priority=(32042,))
        report = await farm(session, profile)

        session.cast_skill.assert_awaited_once_with(32042, 2, conditions=None, on_start=ANY)
        session.attack.assert_awaited_once_with(2)
        self.assertEqual(report.kills, 1)

    async def test_farming_buffs_in_priority_order_only_when_safe(self):
        for threat in (None, "attacking", "distant attacker"):
            with self.subTest(threat=threat):
                session = ScriptedSession()
                world = session.world
                world.combat_busy = threat == "attacking"
                if threat == "distant attacker":
                    world.add_npc(Npc(3, 7, Position(2000, 0, 0), True))
                    world.record_attack(3, world.character.object_id, hit=False)

                world.combat_skills = {
                    skill_id: CombatSkill(skill_id, f"Skill {skill_id}", 1, 5, None)
                    for skill_id in (91, 92, 93, 94)
                }
                world.active_buffs = {91}
                actions = Mock()
                session.cast_buff = AsyncMock(side_effect=lambda skill_id, **_args: actions.buff(skill_id))

                async def attack(object_id):
                    actions.attack(object_id)

                    return await ScriptedSession.attack(session, object_id)

                session.attack = attack
                profile = FarmProfile(frozenset({1}), 500, 5, 1, 0.55, buff_priority=(91, 92, 94, 93),
                                      buff_conditions={92: SkillConditions(player_mp_above=100)})
                report = await farm(session, profile)

                expected = [call.buff(94), call.buff(93), call.attack(2)] if threat is None else [call.attack(2)]
                self.assertEqual(actions.mock_calls, expected)
                self.assertEqual(report.kills, 1)

    async def test_active_buff_can_be_refreshed_after_expiring_while_waiting_for_a_target(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs.pop(2)
        world.combat_skills = {91: CombatSkill(91, "Test buff", 1, 10, None)}

        async def cast_buff(skill_id, **_args):
            world.active_buffs.add(skill_id)
            if session.cast_buff.await_count == 1:
                session.events.append(world.active_buffs.clear)
            else:
                world.add_npc(target)

        session.cast_buff = AsyncMock(side_effect=cast_buff)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 5, 1, 0.55, buff_priority=(91,)))

        self.assertEqual(session.cast_buff.await_args_list, [call(91, conditions=None), call(91, conditions=None)])
        self.assertEqual(report.kills, 1)

    def test_both_skill_thresholds_are_strict_and_require_observed_values(self):
        player = Character(1, "Test", Position(0, 0, 0), 1, 100, 100, 30, 100)
        rule = SkillConditions(enemy_hp_above=50, player_mp_above=30)

        self.assertFalse(rule.allows((51, 100), player))
        player.mp = 31
        self.assertFalse(rule.allows((50, 100), player))
        self.assertFalse(rule.allows(None, player))
        self.assertTrue(rule.allows((51, 100), player))
        self.assertTrue(SkillConditions(player_mp_above=30).allows(None, player))

    async def test_conditioned_skill_wakes_combat_when_target_hp_becomes_available(self):
        session = ScriptedSession()
        world = session.world
        world.combat_skills = {56: CombatSkill(56, "Power Shot", 3, 21, 700)}
        rule = SkillConditions(enemy_hp_above=80, player_mp_above=30)

        async def basic_attack(_target):
            session.events.append(lambda: setattr(world, "target_health", (93, 93)))

            return 0

        async def cast_skill(_skill_id, target, *, conditions, on_start):
            self.assertEqual(conditions, rule)
            on_start()
            hits = await ScriptedSession.attack(session, target)
            await session.observe(0)

            return hits

        session.attack = AsyncMock(side_effect=basic_attack)
        session.cast_skill = AsyncMock(side_effect=cast_skill)
        profile = FarmProfile(frozenset({1}), 500, 5, 1, 0.55, skill_priority=(56,), skill_conditions={56: rule})
        report = await farm(session, profile)

        session.attack.assert_awaited_once_with(2)
        session.cast_skill.assert_awaited_once_with(56, 2, conditions=rule, on_start=ANY)
        self.assertEqual(report.kills, 1)

    async def test_cast_without_a_local_hit_does_not_confirm_a_kill(self):
        session = ScriptedSession()
        world = session.world
        world.combat_skills = {3: CombatSkill(3, "Power Strike", 1, 10, 50)}

        async def cast_skill(_skill_id, object_id, *, conditions, on_start):
            world.npcs[object_id].dead = True
            world.deaths[object_id] = 1

            return 0

        session.cast_skill = cast_skill
        session.attack = AsyncMock()
        profile = FarmProfile(frozenset({1}), 500, 5, 1, 0.55, skill_priority=(3,))
        outcome = await _fight(session, world.npcs[2], FarmReport(), world.character.position, profile)

        self.assertEqual(outcome, FightOutcome.ENDED)
        session.attack.assert_not_awaited()

    async def test_target_loss_just_before_death_still_confirms_fight(self):
        session = ScriptedSession()
        world = session.world

        async def attack(object_id):
            world.attack_attempts[object_id] = 1
            world.attacks[object_id] = 1
            session.events.extend((
                lambda: setattr(world, "target_id", None),
                lambda: setattr(world.npcs[object_id], "dead", True),
                lambda: world.deaths.update({object_id: 1}),
            ))

            return 0

        session.attack = attack
        session.cancel_target = AsyncMock(wraps=session.cancel_target)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 30, 1, 0.55))

        self.assertEqual(report.kills, 1)
        session.cancel_target.assert_not_awaited()

    async def test_death_without_local_hit_does_not_count(self):
        session = ScriptedSession()
        world = session.world

        async def attack(object_id):
            session.events.extend((
                lambda: setattr(world.npcs[object_id], "dead", True),
                lambda: world.deaths.update({object_id: 1}),
            ))

            return 0

        session.attack = attack
        session.pickup = AsyncMock()
        report = await farm(session, FarmProfile(frozenset({1}), 500, 0.08, 1, 0.55))

        self.assertEqual(report.kills, 0)
        session.pickup.assert_not_awaited()

    async def test_death_during_initial_retreat_does_not_count_a_prior_hit(self):
        session = ScriptedSession()
        world = session.world

        async def move_to(destination):
            world.record_attack(world.character.object_id, 2, True)
            world.npcs[2].dead = True
            world.deaths[2] = 1

        session.move_to = move_to
        session.attack = AsyncMock()
        profile = FarmProfile(frozenset({1}), 500, 0.15, 1, 0.55, maintain_distance=True)
        report = await farm(session, profile)

        self.assertEqual(report.kills, 0)
        session.attack.assert_not_awaited()

    async def test_missing_attack_start_retries_same_fight(self):
        session = ScriptedSession()
        world = session.world
        attacks = 0

        async def attack(object_id):
            nonlocal attacks
            attacks += 1

            if attacks == 2:
                world.attacks[object_id] = 1
                session.events.extend((
                    lambda: setattr(world.npcs[object_id], "dead", True),
                    lambda: world.deaths.update({object_id: 1}),
                ))

            return 0

        session.attack = AsyncMock(side_effect=attack)
        session.cancel_target = AsyncMock(wraps=session.cancel_target)
        with patch("c1bot.farm.ATTACK_APPROACH_STALL_TIMEOUT", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 30, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.attack.await_args_list, [call(2), call(2)])
        session.cancel_target.assert_not_awaited()

    async def test_transient_target_loss_reselects_same_fight(self):
        session = ScriptedSession()
        world = session.world
        attacks = 0

        async def attack(object_id):
            nonlocal attacks
            attacks += 1

            if attacks == 1:
                session.events.append(lambda: setattr(world, "target_id", None))
            else:
                world.attacks[object_id] = 1
                session.events.extend((
                    lambda: setattr(world.npcs[object_id], "dead", True),
                    lambda: world.deaths.update({object_id: 1}),
                ))

            return 0

        session.select = AsyncMock(wraps=session.select)
        session.attack = attack
        with patch("c1bot.farm.DEATH_CONFIRMATION_GRACE", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 0.5, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.select.await_args_list, [call(2), call(2)])

    async def test_unconfirmed_initial_selection_retries_without_clearing_the_client_target(self):
        session = ScriptedSession()
        session.cancel_target = AsyncMock(wraps=session.cancel_target)
        session.attack = AsyncMock(wraps=session.attack)
        selections = 0

        async def select(object_id):
            nonlocal selections
            selections += 1
            if selections == 2:
                await ScriptedSession.select(session, object_id)

        session.select = AsyncMock(side_effect=select)
        with patch("c1bot.farm.TARGET_SELECTION_TIMEOUT", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.select.await_args_list, [call(2), call(2)])
        session.cancel_target.assert_not_awaited()
        session.attack.assert_awaited_once_with(2)

    async def test_unselectable_attacker_causes_defensive_move_before_retry(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        target.position = Position(80, 0, 0)
        world.record_attack(target.object_id, world.character.object_id, hit=False)
        selections = 0

        async def select(object_id):
            nonlocal selections
            selections += 1
            if selections == 3:
                await ScriptedSession.select(session, object_id)

        session.select = AsyncMock(side_effect=select)
        session.move_to = AsyncMock(wraps=session.move_to)
        session.attack = AsyncMock(wraps=session.attack)
        with patch.multiple("c1bot.farm", TARGET_SELECTION_TIMEOUT=0.01, SELECTION_FAILURE_RETRY_DELAY=0):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.select.await_args_list, [call(2), call(2), call(2)])
        session.move_to.assert_awaited_once()
        destination = session.move_to.await_args.args[0]
        self.assertGreater(destination.distance(target.position), 120)
        session.attack.assert_awaited_once_with(2)

    async def test_three_unconfirmed_selections_trigger_client_recovery(self):
        session = ScriptedSession()
        for object_id in (3, 4, 5):
            session.world.add_npc(Npc(object_id, 1, Position(object_id * 20, 0, 0), True))

        recovered = False

        async def select(object_id):
            if recovered:
                await ScriptedSession.select(session, object_id)

        async def recover(selection_failures):
            nonlocal recovered
            self.assertEqual(selection_failures, 3)
            recovered = True

            return True

        session.select = AsyncMock(side_effect=select)
        session.recover_client_actions = AsyncMock(side_effect=recover)
        session.attack = AsyncMock(wraps=session.attack)
        with (patch("c1bot.farm.TARGET_SELECTION_TIMEOUT", 0.01),
              self.assertLogs("c1bot.farm", level="INFO") as activity):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(session.select.await_args_list, [call(2), call(2), call(3), call(3), call(4), call(4), call(2)])
        session.recover_client_actions.assert_awaited_once_with(3)
        session.attack.assert_awaited_once_with(2)
        self.assertEqual(report.kills, 1)
        self.assertEqual(report.stop_reason, "kill limit")
        self.assertEqual(sum("C1 did not confirm target selection" in message for message in activity.output), 3)

    async def test_failed_client_action_recovery_stops_farming(self):
        session = ScriptedSession()
        for object_id in (3, 4):
            session.world.add_npc(Npc(object_id, 1, Position(object_id * 20, 0, 0), True))

        session.select = AsyncMock()
        session.recover_client_actions = AsyncMock(return_value=False)
        with patch("c1bot.farm.TARGET_SELECTION_TIMEOUT", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, None, 0.55))

        self.assertEqual(session.select.await_count, 6)
        session.recover_client_actions.assert_awaited_once_with(3)
        self.assertEqual(report.stop_reason, "client stopped accepting actions")

    async def test_selection_failures_do_not_reopen_failed_buff_attempts(self):
        session = ScriptedSession()
        for object_id in (3, 4):
            session.world.add_npc(Npc(object_id, 1, Position(object_id * 20, 0, 0), True))

        session.world.combat_skills = {91: CombatSkill(91, "Defence Aura", 1, 0, None)}
        session.cast_buff = AsyncMock()
        session.select = AsyncMock()
        session.recover_client_actions = AsyncMock(return_value=False)
        profile = FarmProfile(frozenset({1}), 500, 1, None, 0.55, buff_priority=(91,))

        with patch("c1bot.farm.TARGET_SELECTION_TIMEOUT", 0.01):
            report = await farm(session, profile)

        session.cast_buff.assert_awaited_once_with(91, conditions=None)
        self.assertEqual(report.stop_reason, "client stopped accepting actions")

    async def test_stalled_fight_moves_on_to_another_target(self):
        session = ScriptedSession()
        session.world.npcs[4] = Npc(4, 1, Position(25, 0, 0), True)

        async def attack(object_id):
            if object_id == 4:
                return await ScriptedSession.attack(session, object_id)

            return 0

        session.attack = AsyncMock(side_effect=attack)
        with patch("c1bot.farm.ATTACK_APPROACH_STALL_TIMEOUT", 0.04):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.attack.await_args_list, [call(2), call(2), call(4)])

    async def test_failed_fight_takes_random_side_step(self):
        session = ScriptedSession()
        session.world.npcs[2].position = Position(200, 0, 0)
        session.move_to = AsyncMock(wraps=session.move_to)
        profile = FarmProfile(frozenset({1}), 500, None, None, 0.55)

        with (patch("c1bot.farm.random.randint", return_value=100),
              patch("c1bot.farm.random.choice", return_value=1)):
            moved = await _side_step_after_failed_attack(session, session.world.npcs[2], Position(0, 0, 0), profile)

        self.assertTrue(moved)
        session.move_to.assert_awaited_once_with(Position(0, 100, 0))

    async def test_failed_fight_tries_other_side_when_first_side_leaves_boundary(self):
        session = ScriptedSession()
        session.world.npcs[2].position = Position(200, 0, 0)
        session.move_to = AsyncMock(wraps=session.move_to)
        boundary = FarmBoundary(((-200, -200), (200, -200), (200, 1), (-200, 1)), 0)
        profile = FarmProfile(frozenset({1}), 500, None, None, 0.55, boundary=boundary)

        with (patch("c1bot.farm.random.randint", return_value=80),
              patch("c1bot.farm.random.choice", return_value=1)):
            moved = await _side_step_after_failed_attack(session, session.world.npcs[2], Position(0, 0, 0), profile)

        self.assertTrue(moved)
        session.move_to.assert_awaited_once_with(Position(0, -80, 0))

    async def test_attack_approach_tracks_detours_stalls_and_total_timeout(self):
        cases = (
            ("detour", [100.0], 121.0, FightOutcome.KILLED),
            ("stalled samples", [100.0, 104.0], 108.0, FightOutcome.FAILED),
            ("overlong detour", [100.0], 120.0, FightOutcome.FAILED),
        )
        for name, expected_requests, expected_end, expected_outcome in cases:
            with self.subTest(name=name):
                session = ScriptedSession()
                world = session.world
                npc = world.npcs[2]
                npc.position = Position(500, 0, 0)
                origin = world.character.position
                session.sampled_position = origin
                now = 100.0
                requests = []
                events = []

                def waypoint():
                    session.movement_starts += 1
                    session.movement_destination = Position(0, 1400, 0)
                    world.character.position = Position(0, int(now - 100) * 50, 0)

                def sample():
                    waypoint()
                    session.sampled_position = world.character.position

                def start_combat():
                    world.record_attack(world.character.object_id, npc.object_id, False)

                def finish_combat():
                    world.record_attack(world.character.object_id, npc.object_id, True)
                    world.deaths[npc.object_id] = 1

                async def attack(_object_id):
                    requests.append(now)

                    return 0

                async def wait(predicate, timeout):
                    nonlocal now
                    deadline = now + timeout
                    while not predicate() and events and events[0][0] <= deadline:
                        now, event = events.pop(0)
                        event()

                    if not predicate():
                        now = deadline

                    return predicate()

                if name == "stalled samples":
                    events.extend((100.0 + second, waypoint) for second in range(1, 9))
                else:
                    last_sample = 113 if name == "detour" else 120
                    events.extend((float(when), sample) for when in range(102, last_sample, 3))
                    if name == "detour":
                        events.extend(((113.0, start_combat), (121.0, finish_combat)))

                session.attack = attack
                session.wait = wait
                profile = FarmProfile(frozenset({1}), 2000, 30, 1, 0.55)
                with patch("c1bot.farm.asyncio.get_running_loop", return_value=Mock(time=lambda: now)):
                    outcome = await _fight(session, npc, FarmReport(), origin, profile)

                self.assertEqual(requests, expected_requests)
                self.assertEqual(now, expected_end)
                self.assertEqual(outcome, expected_outcome)

    async def test_contested_death_does_not_count_or_trigger_loot(self):
        session = ScriptedSession()
        world = session.world

        async def attack(object_id):
            hits = await ScriptedSession.attack(session, object_id)
            session.events.insert(0, lambda: world.record_attack(7, object_id, True))

            return hits

        session.attack = attack
        session.pickup = AsyncMock()
        report = await farm(session, FarmProfile(frozenset({1}), 500, 0.2, 1, 0.55))

        self.assertEqual(report.kills, 0)
        session.pickup.assert_not_awaited()

    async def test_competing_damage_from_before_engagement_does_not_suppress_solo_kill(self):
        session = ScriptedSession()
        session.pickup = AsyncMock(wraps=session.pickup)

        with patch("c1bot.world.monotonic", return_value=100.0) as clock:
            session.world.record_attack(7, 2, True)
            clock.return_value = 111.0
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(report.kills, 1)
        self.assertEqual(session.world.other_hits[2], 1)
        session.pickup.assert_awaited_once_with(3)

    async def test_farming_ignores_source_less_drop_near_killed_target(self):
        session = ScriptedSession()
        world = session.world

        async def attack(object_id):
            world.attack_attempts[object_id] = 1
            world.attacks[object_id] = 1
            session.events.extend((
                lambda: setattr(world.npcs[object_id], "dead", True),
                lambda: world.deaths.update({object_id: 1}),
                lambda: world.drops.update({7: Drop(7, 57, Position(20, 0, 0), 5, 0)}),
            ))

            return 0

        session.attack = attack
        session.pickup = AsyncMock(wraps=session.pickup)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 30, 1, 0.55))

        self.assertEqual(report.kills, 1)
        session.pickup.assert_not_awaited()

    async def test_resumed_run_stands_up_after_recovery(self):
        session = ScriptedSession()
        session.world.sitting = True
        report = await farm(session, FarmProfile(frozenset({1}), 500, 10, 1, 0.55))

        self.assertFalse(session.world.sitting)
        self.assertEqual(report.kills, 1)

    async def test_panic_resumed_farm_recovers_before_returning_inside_the_area(self):
        session = ScriptedSession()
        player = session.world.character
        player.position = Position(600, 0, 0)
        player.hp = 20
        session.world.npcs.clear()
        actions = []

        async def rest(sitting):
            actions.append("sit" if sitting else "stand")
            session.world.sitting = sitting
            if sitting:
                player.hp = 90

        async def move_to(destination):
            actions.append("move")
            player.position = destination

        session.rest = AsyncMock(side_effect=rest)
        session.move_to = AsyncMock(side_effect=move_to)
        profile = FarmProfile(
            frozenset({1}),
            500,
            0.02,
            None,
            0.55,
            center=Position(0, 0, 0),
        )
        report = await farm(session, profile, allow_initial_recenter=True)

        self.assertEqual(actions[:3], ["sit", "stand", "move"])
        self.assertIn("recovery", report.seconds_by_phase)
        self.assertIn("recenter", report.seconds_by_phase)

    async def test_search_wakes_for_low_health_without_a_target(self):
        session = ScriptedSession()
        session.world.npcs.clear()
        session.events.append(lambda: setattr(session.world.character, "hp", 20))

        with patch("c1bot.farm.RECOVERY_STANCE_TIMEOUT", 0.01):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 0.2, None, 0.55))

        self.assertEqual(session.world.character.hp, 100)
        self.assertFalse(session.world.sitting)
        self.assertIn("recovery", report.seconds_by_phase)

    async def test_client_retries_sitting_and_waits_for_stand_acknowledgment(self):
        events = NativeClientEvents()
        session = NativeClientSession(events, Mock())
        session.world.character.hp = 20
        session.world.character.max_hp = 100
        sit_requests = 0

        async def perform(command, arguments):
            nonlocal sit_requests

            if command != "stance":
                return

            if arguments == [0]:
                sit_requests += 1

                if sit_requests == 2:
                    events._enqueue({"type": "stance", "sitting": True})
                    events._enqueue({"type": "player-update", "position": {"x": 0, "y": 0, "z": 0}, "hp": 100})
            else:
                events._enqueue({"type": "stance", "sitting": False})

        session._perform = AsyncMock(side_effect=perform)
        with patch("c1bot.farm.RECOVERY_STANCE_TIMEOUT", 0.02):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 0.25, None, 0.55))

        self.assertEqual(report.stop_reason, "time limit")
        self.assertEqual(session.world.character.hp, 100)
        self.assertFalse(session.world.sitting)
        self.assertEqual(session._perform.await_args_list[:3], [call("stance", [0]), call("stance", [0]), call("stance", [1])])

    async def test_low_mp_triggers_rest_until_mp_recovers(self):
        session = ScriptedSession()
        player = session.world.character
        player.hp = 70
        player.mp = 15
        player.max_mp = 100

        async def rest(sitting):
            session.world.sitting = sitting

            if sitting:
                session.events.extend((
                    lambda: setattr(player, "mp", 45),
                    lambda: setattr(player, "mp", 89),
                    lambda: setattr(player, "mp", 90),
                ))

        async def attack(object_id):
            self.assertEqual((player.hp, player.mp), (70, 90))
            self.assertFalse(session.world.sitting)

            return await ScriptedSession.attack(session, object_id)

        session.rest = AsyncMock(side_effect=rest)
        session.attack = attack
        profile = FarmProfile(frozenset({1}), 500, 10, 1, 0.55, mp_rest_threshold=0.4)
        report = await farm(session, profile)

        self.assertEqual(session.rest.await_args_list, [call(True), call(False)])
        self.assertEqual(report.kills, 1)

    async def test_mana_at_the_threshold_or_with_mp_rest_disabled_does_not_trigger_rest(self):
        for mp, threshold in ((40, 0.4), (0, 0.0)):
            with self.subTest(mp=mp, threshold=threshold):
                session = ScriptedSession()
                session.world.character.mp = mp
                session.world.character.max_mp = 100
                session.rest = AsyncMock(wraps=session.rest)
                profile = FarmProfile(frozenset({1}), 500, 10, 1, 0.55, mp_rest_threshold=threshold)
                report = await farm(session, profile)

                session.rest.assert_not_awaited()
                self.assertEqual(report.kills, 1)

    async def test_farming_fights_a_recent_attacker_before_resting_for_low_resources(self):
        for resource in ("hp", "mp"):
            with self.subTest(resource=resource):
                session = ScriptedSession()
                world = session.world
                setattr(world.character, resource, 10)
                world.add_npc(Npc(4, 7, Position(20, 0, 0), True))
                world.record_attack(4, world.character.object_id, hit=False)
                session.rest = AsyncMock()
                session.attack = AsyncMock(wraps=session.attack)
                profile = FarmProfile(frozenset({1}), 500, 0.2, 1, 0.55, mp_rest_threshold=0.4)

                report = await farm(session, profile)

                session.rest.assert_not_awaited()
                session.attack.assert_awaited_once_with(4)
                self.assertEqual(report.kills, 1)

    async def test_farming_retries_a_timed_out_monster_that_starts_attacking(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        session.rest = AsyncMock(wraps=session.rest)
        session.attack = AsyncMock(wraps=session.attack)
        profile = FarmProfile(frozenset({1}), 500, 1, 1, 0.55)

        def take_damage():
            world.record_attack(target.object_id, world.character.object_id, hit=True)
            world.character.hp = 20

        async def fight_after_timeout(*args):
            if fight.await_count == 1:
                world.record_attack(target.object_id, world.character.object_id, hit=False)
                session.events.append(take_damage)

                return FightOutcome.FAILED

            self.assertEqual(world.character.hp, 20)

            return await _fight(*args)

        with patch("c1bot.farm._fight", side_effect=fight_after_timeout) as fight:
            report = await farm(session, profile)

        self.assertEqual(fight.await_count, 2)
        session.rest.assert_not_awaited()
        session.attack.assert_awaited_once_with(target.object_id)
        self.assertEqual(report.kills, 1)

    async def test_farming_stays_standing_for_an_attacker_outside_the_farm_area(self):
        for starts_sitting in (False, True):
            with self.subTest(starts_sitting=starts_sitting):
                session = ScriptedSession()
                world = session.world
                world.character.hp = 20
                world.sitting = starts_sitting
                world.add_npc(Npc(4, 7, Position(501, 0, 0), True))
                world.record_attack(4, world.character.object_id, hit=True)
                session.rest = AsyncMock(wraps=session.rest)
                session.attack = AsyncMock(wraps=session.attack)
                profile = FarmProfile(frozenset({1}), 500, 0.1, 1, 0.55)

                report = await farm(session, profile)

                self.assertEqual(session.rest.await_args_list, [call(False)] if starts_sitting else [])
                self.assertFalse(world.sitting)
                session.attack.assert_not_awaited()
                self.assertEqual(report.stop_reason, "time limit")

    async def test_attack_interrupts_recovery_and_farming_rests_again_after_defending(self):
        for arrives_before_sit_ack in (True, False):
            with self.subTest(arrives_before_sit_ack=arrives_before_sit_ack):
                session = ScriptedSession()
                world = session.world
                world.character.hp = 20
                world.add_npc(Npc(4, 7, Position(20, 0, 0), True))
                actions = []

                def acknowledge_sit():
                    world.sitting = True

                def record_incoming_attack():
                    world.record_attack(4, world.character.object_id, hit=False)

                async def rest(sitting):
                    actions.append("sit" if sitting else "stand")

                    if actions == ["sit"]:
                        events = (record_incoming_attack, acknowledge_sit)
                        session.events.extend(events if arrives_before_sit_ack else reversed(events))
                    else:
                        world.sitting = sitting

                        if sitting:
                            world.character.hp = 90

                async def attack(object_id):
                    self.assertFalse(world.sitting)
                    actions.append(object_id)

                    return await ScriptedSession.attack(session, object_id)

                session.rest = rest
                session.attack = attack
                profile = FarmProfile(frozenset({1}), 500, 0.2, 2, 0.55)
                report = await farm(session, profile)

                self.assertEqual(actions, ["sit", "stand", 4, "sit", "stand", 2])
                self.assertEqual(report.kills, 2)

    async def test_maintain_distance_retreats_before_initial_attack_when_target_starts_close(self):
        session = ScriptedSession()
        world = session.world
        npc = world.npcs[2]
        npc.position = Position(100, 0, 0)
        steps = []

        async def attack(object_id):
            steps.append(("attack", object_id))

            return await ScriptedSession.attack(session, object_id)

        async def move_to(destination):
            steps.append(("move", destination))
            await ScriptedSession.move_to(session, destination)

        session.attack = AsyncMock(side_effect=attack)
        session.move_to = AsyncMock(side_effect=move_to)
        profile = FarmProfile(frozenset({1}), 1000, 10, 1, 0.55, maintain_distance=True,
                              retreat_distance=180)
        report = await farm(session, profile)

        self.assertEqual([step[0] for step in steps], ["move", "attack"])
        destination = session.move_to.await_args.args[0]
        self.assertGreaterEqual(destination.distance(npc.position), 220)
        self.assertEqual(report.kills, 1)

    async def test_ignored_initial_retreat_falls_back_to_attack(self):
        session = ScriptedSession()
        session.move_to = AsyncMock()
        profile = FarmProfile(frozenset({1}), 500, 1, 1, 0.55, maintain_distance=True)

        with patch("c1bot.farm.RETREAT_START_TIMEOUT", 0.01):
            report = await farm(session, profile)

        self.assertEqual(report.kills, 1)
        session.move_to.assert_awaited_once()

    async def test_client_retreat_waits_for_delayed_bow_movement_without_stop_event(self):
        events = NativeClientEvents()
        target_id = 2
        loop = asyncio.get_running_loop()

        async def perform(action, arguments, command_id, _expires_at):
            if action == "ground-height":
                return -23.7

            if action == "move":
                x, y, z = arguments
                self.assertEqual(z, -23)
                events._enqueue({
                    "type": "player-update", "reason": "move-start", "position": {"x": 0, "y": 0, "z": 0},
                    "target": {"user": target_id},
                })

                loop.call_later(0.025, events._enqueue, {
                    "type": "player-update", "reason": "position", "position": {"x": x + 8, "y": y, "z": z + 24},
                    "target": {"user": target_id},
                })

            elif action == "attack":
                self.assertGreaterEqual(loop.time(), session.world.attack_ready_at)
                events._enqueue({"type": "attack-dispatched", "commandId": command_id})
                events._enqueue({"type": "attack-hit", "attacker": 1, "target": target_id, "hit": True})
                events._enqueue({"type": "npc-death", "user": target_id})

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)
        session.world.character.object_id = 1
        session.world.target_id = target_id
        session.world.npcs[target_id] = Npc(target_id, 20325, Position(100, 0, 0), True)
        session._apply({"type": "attack-cooldown", "objectId": 1234567890, "durationMs": 80})
        session.movement_ready = True
        profile = FarmProfile(frozenset({20325}), 500, 1, 1, 0.55, maintain_distance=True)

        with patch.multiple("c1bot.farm", RETREAT_START_TIMEOUT=0.01, RETREAT_STOP_TIMEOUT=0.01):
            report = await farm(session, profile)

        calls = exports.perform.await_args_list
        self.assertEqual([action.args[0] for action in calls], ["ground-height", "move", "attack"])
        self.assertEqual(calls[0].args[1][:2], calls[1].args[1][:2])
        self.assertEqual(report.stop_reason, "kill limit")

    async def test_retreat_retries_after_bow_cooldown_when_first_movement_headed_toward_target(self):
        session = ScriptedSession()
        world = session.world
        npc = world.npcs[2]
        npc.position = Position(500, 0, 0)
        loop = asyncio.get_running_loop()
        steps = []

        def begin_bow_cooldown():
            world.attack_ready_at = loop.time() + 0.04
            world.attack_cycle += 1
            npc.position = Position(330, 0, 0)

        async def attack(object_id):
            steps.append("attack")

            if steps.count("attack") == 1:
                session.events.append(begin_bow_cooldown)

                return 0

            return await ScriptedSession.attack(session, object_id)

        def continue_approaching():
            session.moving = True
            session.movement_starts += 1
            world.character.position = Position(25, 0, 0)

        async def move_to(destination):
            steps.append("move")

            if steps.count("move") == 1:
                self.assertLess(loop.time(), world.attack_ready_at)
                session.events.append(continue_approaching)

                return

            self.assertGreaterEqual(loop.time(), world.attack_ready_at)
            await ScriptedSession.move_to(session, destination)

        session.attack = AsyncMock(side_effect=attack)
        session.move_to = AsyncMock(side_effect=move_to)
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        profile = FarmProfile(frozenset({1}), 1000, 1, 1, 0.55, maintain_distance=True, retreat_distance=400)

        with patch.multiple("c1bot.farm", RETREAT_START_TIMEOUT=0.01, RETREAT_TRAVEL_TIMEOUT=0.02):
            report = await farm(session, profile)

        self.assertEqual(steps, ["attack", "move", "move", "attack"])
        session.stop_movement.assert_not_awaited()
        self.assertEqual(report.stop_reason, "kill limit")

    async def test_maintain_distance_tries_another_heading_after_two_failed_moves(self):
        session = ScriptedSession()
        world = session.world
        npc = world.npcs[2]
        origin = Position(43240, 57883, -3707)
        world.character.position = origin
        npc.position = Position(43188, 58388, -3688)
        loop = asyncio.get_running_loop()
        destinations = []

        def start_bow_cooldown():
            world.attack_ready_at = loop.time() + 0.04
            world.attack_cycle += 1
            npc.position = Position(43201, 58219, -3696)

        async def attack(object_id):
            if session.attack.await_count == 1:
                session.events.append(start_bow_cooldown)

            if len(destinations) < 3:
                return 0

            hits = world.attacks.get(object_id, 0)

            def finish_fight():
                world.record_attack(world.character.object_id, object_id, True)
                world.deaths[object_id] = 1

            session.events.append(finish_fight)

            return hits

        async def move_to(destination):
            destinations.append(destination)

            if len(destinations) == 1:
                session.events.append(lambda: setattr(npc, "position", Position(43236, 57954, -3704)))
            elif len(destinations) == 3:
                await ScriptedSession.move_to(session, destination)

        session.attack = AsyncMock(side_effect=attack)
        session.move_to = AsyncMock(side_effect=move_to)
        profile = FarmProfile(frozenset({1}), 1000, 0.6, 1, 0.55, maintain_distance=True, retreat_distance=400)

        with patch.multiple("c1bot.farm", RETREAT_START_TIMEOUT=0.01, RETREAT_RETRY_DELAY=0.02,
                            ATTACK_CONFIRMATION_TIMEOUT=0.01):
            report = await farm(session, profile)

        self.assertEqual(len(destinations), 3)
        self.assertLess(abs(destinations[0].x - origin.x), 30)
        self.assertGreater(abs(destinations[1].x - origin.x), 100)
        self.assertNotEqual(destinations[1].x > origin.x, destinations[2].x > origin.x)
        self.assertEqual(report.stop_reason, "kill limit")

    async def test_attack_confirmation_is_target_specific_and_does_not_require_gauge(self):
        for attempted_target, expected_requests in ((2, 1), (4, 2)):
            with self.subTest(attempted_target=attempted_target):
                session = ScriptedSession()
                world = session.world
                world.npcs[2].position = Position(300, 0, 0)

                async def attack(object_id):
                    if session.attack.await_count == 1:
                        world.record_attack(world.character.object_id, attempted_target, False)

                        return 0

                    return await ScriptedSession.attack(session, object_id)

                session.attack = AsyncMock(side_effect=attack)
                profile = FarmProfile(frozenset({1}), 500, 0.15, 1, 0.55, maintain_distance=True)

                with patch("c1bot.farm.ATTACK_APPROACH_STALL_TIMEOUT", 0.02):
                    await farm(session, profile)

                self.assertEqual(session.attack.await_count, expected_requests)
                self.assertEqual(world.attack_cycle, 0)

    async def test_maintain_distance_retreats_and_resumes_attacking(self):
        session = ScriptedSession()
        world = session.world
        npc = world.npcs[2]
        npc.position = Position(300, 0, 0)
        steps = []

        async def attack(object_id):
            steps.append(("attack", object_id))

            if len(steps) == 1:
                session.events.append(lambda: setattr(npc, "position", Position(150, 0, 0)))

                return 0

            return await ScriptedSession.attack(session, object_id)

        async def move_to(destination):
            steps.append(("move", destination))
            await ScriptedSession.move_to(session, destination)

        session.select = AsyncMock(wraps=session.select)
        session.attack = AsyncMock(side_effect=attack)
        session.move_to = AsyncMock(side_effect=move_to)
        profile = FarmProfile(frozenset({1}), 1000, 10, 1, 0.55, maintain_distance=True,
                              retreat_distance=180)
        report = await farm(session, profile)

        session.move_to.assert_awaited_once()
        destination = session.move_to.await_args.args[0]
        self.assertGreaterEqual(destination.distance(npc.position), 220)
        session.select.assert_awaited_once_with(npc.object_id)
        self.assertEqual([step[0] for step in steps], ["attack", "move", "attack"])
        self.assertEqual(report.kills, 1)
        self.assertEqual(report.stop_reason, "kill limit")

    async def test_retreat_can_cross_boundary_finish_attackers_and_return_to_farm_area(self):
        session = ScriptedSession()
        world = session.world
        player = world.character
        first = world.npcs[2]
        first.position = Position(100, 0, 0)
        second = Npc(4, 1, Position(-600, 0, 0), True)
        world.add_npc(second)
        moves = []

        def cross_boundary():
            player.position = Position(-520, 0, 0)
            world.record_attack(second.object_id, player.object_id, hit=False)

        async def move_to(destination):
            self.assertIsNone(session.movement_boundary)
            moves.append(destination)
            if len(moves) == 1:
                session.events.append(cross_boundary)
            else:
                await ScriptedSession.move_to(session, destination)

        session.attack = AsyncMock(wraps=session.attack)
        session.move_to = AsyncMock(side_effect=move_to)
        boundary = FarmBoundary(((-500, -500), (500, -500), (500, 500), (-500, 500)), 0)
        profile = FarmProfile(
            frozenset({1}),
            0,
            10,
            2,
            0.55,
            boundary=boundary,
            maintain_distance=True,
            retreat_distance=180,
        )

        report = await farm(session, profile)

        self.assertEqual(session.attack.await_args_list, [call(first.object_id), call(second.object_id)])
        self.assertEqual(len(moves), 2)
        self.assertTrue(boundary.contains(player.position))
        self.assertEqual(player.position, Position(-370, 0, 0))
        self.assertEqual(report.kills, 2)
        self.assertEqual(report.stop_reason, "kill limit")

    async def test_maintain_distance_resumes_after_late_attack_evidence_during_retreat(self):
        session = ScriptedSession()
        world = session.world
        npc = world.npcs[2]
        npc.position = Position(300, 0, 0)
        session.moving = False
        steps = []
        attack_count = 0

        async def attack(object_id):
            nonlocal attack_count
            attack_count += 1
            steps.append(("attack", object_id))

            if attack_count == 1:
                session.events.append(lambda: setattr(npc, "position", Position(150, 0, 0)))

                return 0

            return await ScriptedSession.attack(session, object_id)

        async def move_to(destination):
            steps.append(("move", destination))

            def confirm_initial_attack():
                steps.append(("initial-gauge", None))
                world.character.position = destination
                world.attack_cycle += 1
                world.attack_ready_at = asyncio.get_running_loop().time() + 0.04
                session.moving = True

            def record_late_attack():
                steps.append(("initial-hit", None))
                world.record_attack(world.character.object_id, npc.object_id, True)

            session.events.extend((confirm_initial_attack, record_late_attack))

        session.attack = AsyncMock(side_effect=attack)
        session.move_to = AsyncMock(side_effect=move_to)
        session.stop_movement = AsyncMock(wraps=session.stop_movement)
        profile = FarmProfile(frozenset({1}), 1000, 0.5, 1, 0.55, maintain_distance=True,
                              retreat_distance=180)
        report = await farm(session, profile)

        self.assertEqual(
            [step[0] for step in steps],
            ["attack", "move", "initial-gauge", "initial-hit", "attack"],
        )
        session.stop_movement.assert_not_awaited()
        self.assertEqual(report.kills, 1)

    async def test_maintain_distance_retries_attack_without_confirmation(self):
        session = ScriptedSession()
        steps = []

        async def attack(object_id):
            steps.append(("attack", object_id))

            if len(steps) > 1:
                return await ScriptedSession.attack(session, object_id)

            return 0

        session.attack = AsyncMock(side_effect=attack)
        profile = FarmProfile(frozenset({1}), 1000, 10, 1, 0.55, maintain_distance=True,
                              retreat_distance=180)
        with patch("c1bot.farm.ATTACK_APPROACH_STALL_TIMEOUT", 0.01):
            report = await farm(session, profile)

        self.assertEqual([step[0] for step in steps], ["attack", "attack"])
        self.assertEqual(report.kills, 1)

    async def test_queued_retreat_without_movement_does_not_interrupt_healthy_autoattack(self):
        session = ScriptedSession()
        world = session.world
        npc = world.npcs[2]
        npc.position = Position(300, 0, 0)
        steps = []

        async def attack(object_id):
            steps.append(("attack", object_id))

            def confirm_attack():
                world.attack_cycle += 1
                world.record_attack(world.character.object_id, object_id, True)

            session.events.extend((
                confirm_attack,
                lambda: setattr(npc, "position", Position(150, 0, 0)),
            ))

            return 0

        async def move_to(destination):
            steps.append(("move", destination))

            def continue_autoattack():
                world.attack_cycle += 1

            session.events.extend((
                continue_autoattack,
                continue_autoattack,
                lambda: world.deaths.update({npc.object_id: 1}),
            ))

        session.attack = AsyncMock(side_effect=attack)
        session.move_to = AsyncMock(side_effect=move_to)
        profile = FarmProfile(frozenset({1}), 1000, 10, 1, 0.55, maintain_distance=True,
                              retreat_distance=180)
        report = await farm(session, profile)

        self.assertEqual([step[0] for step in steps], ["attack", "move"])
        self.assertEqual(report.kills, 1)

    def test_retreat_uses_smallest_step_that_restores_spacing(self):
        profile = FarmProfile(frozenset({1}), 1000, 10, 1, 0.55, center=Position(0, 0, 0),
                              maintain_distance=True, retreat_distance=180)

        self.assertEqual(
            _retreat_destination(Position(0, 0, 0), Position(100, 0, 0), Position(0, 0, 0), profile),
            Position(-120, 0, 0),
        )

    def test_retreat_prioritizes_spacing_when_far_inside_drawn_boundary(self):
        origin = Position(19880, 44656, -3613)
        enemy = Position(20198, 44529, -3608)
        boundary = FarmBoundary(((16545, 46598), (23865, 46981), (23924, 42436), (16309, 42613)), -3494)
        profile = FarmProfile(frozenset({20471}), 0, 10, 1, 0.55, center=origin, boundary=boundary,
                              maintain_distance=True, retreat_distance=400)

        destination = _retreat_destination(origin, enemy, origin, profile)

        self.assertIsNotNone(destination)
        self.assertGreater(origin.distance(destination), 60)
        self.assertGreaterEqual(destination.distance(enemy), 440)
        self.assertTrue(boundary.contains(destination))

    def test_retreat_prefers_boundary_parallel_step_over_optimal_outward_step(self):
        origin = Position(450, 0, 0)
        enemy = Position(350, 0, 0)
        center = Position(0, 0, 0)
        boundary = FarmBoundary(((-500, -500), (500, -500), (500, 500), (-500, 500)), 0)
        profile = FarmProfile(frozenset({1}), 0, 10, 1, 0.55, center=center, boundary=boundary,
                              maintain_distance=True, retreat_distance=180)

        destination = _retreat_destination(origin, enemy, center, profile)

        self.assertEqual(destination, Position(450, 240, 0))
        self.assertGreater(destination.distance(enemy), origin.distance(enemy))
        self.assertEqual(500 - destination.x, 500 - origin.x)

    def test_retreat_preserves_clearance_near_farming_radius_edge(self):
        origin = Position(450, 0, 0)
        enemy = Position(350, 0, 0)
        center = Position(0, 0, 0)
        profile = FarmProfile(frozenset({1}), 500, 10, 1, 0.55, center=center,
                              maintain_distance=True, retreat_distance=180)

        destination = _retreat_destination(origin, enemy, center, profile)

        self.assertEqual(destination, Position(450, 60, 0))
        self.assertGreater(destination.distance(enemy), origin.distance(enemy))
        self.assertGreater(500 - destination.distance(center), 40)

    def test_retreat_avoids_aggressive_mobs_and_matching_social_mobs_along_the_route(self):
        cases = (
            ("aggressive Spores", "Spores", 0, MonsterBehavior(aggro=True, aggro_range=20), True),
            ("same first word", "crimson Ant", 0, MonsterBehavior(social=True, social_range=20), True),
            ("same last word", "Plain Spider", 0, MonsterBehavior(social=True, social_range=20), True),
            ("social Spores", "Spores", 0, MonsterBehavior(social=True, social_range=20), False),
            ("different floor", "Crimson Ant", 51, MonsterBehavior(aggro=True, aggro_range=20), False),
            ("non-aggressive", "Spores", 0, MonsterBehavior(aggro=False, aggro_range=20), False),
        )
        for description, name, z, behavior, should_avoid in cases:
            with self.subTest(description=description):
                world = ScriptedSession().world
                origin = world.character.position
                target = Npc(2, 1, Position(100, 0, 0), True, name="Crimson Spider")
                world.add_npc(target)
                world.add_npc(Npc(3, 7, Position(-70, 0, z), True, name=name, behavior=behavior))
                profile = FarmProfile(frozenset({1}), 1000, 1, 1, 0.55, monster_z_tolerance=50)
                threats = _retreat_threats(world, target)

                destination = _retreat_destination(origin, target.position, origin, profile, threats=threats)

                self.assertIsNotNone(destination)
                self.assertEqual(destination != Position(-120, 0, 0), should_avoid)
                self.assertTrue(_retreat_route_is_clear(origin, destination, threats, 50))

    def test_retreat_uses_the_configured_aggro_range_with_anticipation_margin(self):
        world = ScriptedSession().world
        target = world.npcs[2]
        aggressor = Npc(3, 7, Position(-500, 0, 0), True, behavior=MonsterBehavior(aggro=True))
        world.add_npc(aggressor)
        profile = FarmProfile(frozenset({1}), 1000, 1, 1, 0.55, aggro_range=400)

        threats = _retreat_threats(world, target, _aggro_safety_radius(profile))

        self.assertEqual(threats, ((aggressor.position, 400 + AGGRO_PRIORITY_MARGIN),))

    def test_retreat_can_move_away_from_a_mob_already_in_range(self):
        origin = Position(0, 0, 0)
        threats = ((Position(20, 0, 0), 50),)

        self.assertTrue(_retreat_route_is_clear(origin, Position(-120, 0, 0), threats, 50))
        self.assertFalse(_retreat_route_is_clear(origin, Position(120, 0, 0), threats, 50))

    async def test_retreat_stops_when_the_client_routes_toward_an_aggressive_mob(self):
        session = ScriptedSession()
        origin = session.world.character.position
        session.world.npcs[2].position = Position(100, 0, 0)
        session.world.add_npc(Npc(3, 7, Position(0, 100, 0), True,
                                  behavior=MonsterBehavior(aggro=True, aggro_range=25)))
        actions = []

        async def move_to(destination):
            actions.append(("move", destination))
            session.moving = True
            session.movement_starts += 1
            session.movement_destination = Position(0, 150, 0)

        async def stop_movement():
            actions.append(("stop", None))
            await ScriptedSession.stop_movement(session)

        async def attack(object_id):
            actions.append(("attack", object_id))

            return await ScriptedSession.attack(session, object_id)

        session.move_to = move_to
        session.stop_movement = stop_movement
        session.attack = attack
        profile = FarmProfile(frozenset({1}), 1000, 1, 1, 0.55, maintain_distance=True)

        outcome = await _fight(session, session.world.npcs[2], FarmReport(), origin, profile)

        self.assertEqual(outcome, FightOutcome.KILLED)
        self.assertEqual(actions, [("move", Position(-120, 0, 0)), ("stop", None), ("attack", 2)])

    def test_retreat_uses_configured_monster_z_tolerance_relative_to_player(self):
        player = Position(0, 0, 1000)
        monster = Position(100, 0, 1200)
        center = Position(0, 0, 0)
        narrow = FarmProfile(frozenset(), 1000, 10, None, 0.55, maintain_distance=True,
                             retreat_distance=180, monster_z_tolerance=100)
        wide = FarmProfile(frozenset(), 1000, 10, None, 0.55, maintain_distance=True,
                           retreat_distance=180, monster_z_tolerance=250)

        self.assertIsNone(_retreat_destination(player, monster, center, narrow))
        destination = _retreat_destination(player, monster, center, wide)
        self.assertIsNotNone(destination)
        self.assertEqual(destination.z, player.z)

    async def test_maintain_distance_does_nothing_while_spacing_is_safe(self):
        session = ScriptedSession()
        world = session.world
        world.npcs[2].position = Position(300, 0, 0)
        session.select = AsyncMock(wraps=session.select)
        session.attack = AsyncMock(wraps=session.attack)
        session.move_to = AsyncMock()
        profile = FarmProfile(frozenset({1}), 1000, 10, 1, 0.55, maintain_distance=True,
                              retreat_distance=180)
        report = await farm(session, profile)

        session.move_to.assert_not_awaited()
        session.select.assert_awaited_once_with(2)
        session.attack.assert_awaited_once_with(2)
        self.assertEqual(report.kills, 1)

    async def test_disconnect_stops_without_counting_a_kill(self):
        session = ScriptedSession()
        session.disconnected = True
        report = await farm(session, FarmProfile(frozenset({1}), 500, 10, 1, 0.55))

        self.assertEqual(report.kills, 0)
        self.assertEqual(report.stop_reason, "connection ended: test disconnect")

    async def test_farming_waits_for_live_selection_and_uses_checked_type(self):
        session = ScriptedSession()
        session.world.npcs[4] = Npc(4, 7, Position(30, 0, 0), True)
        session.select = AsyncMock(wraps=session.select)
        selection = frozenset()

        def check_target() -> None:
            nonlocal selection
            session.select.assert_not_awaited()
            selection = frozenset({7})

        session.events.append(check_target)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 10, 1, 0.55),
                            selected_targets=lambda: selection)

        session.select.assert_awaited_once_with(4)
        self.assertEqual(report.kills, 1)

    async def test_farming_picks_recent_attackers_first_after_finishing_current_fight(self):
        session = ScriptedSession()
        world = session.world
        world.add_npc(Npc(3, 7, Position(35, 0, 0), True))
        world.add_npc(Npc(4, 1, Position(5, 0, 0), True))
        world.add_npc(Npc(5, 8, Position(25, 0, 0), True))
        session.select = AsyncMock(wraps=session.select)

        async def attack(object_id):
            if object_id == 2:
                session.events.extend((
                    lambda: world.record_attack(3, world.character.object_id, True),
                    lambda: world.record_attack(5, world.character.object_id, False),
                ))

            return await ScriptedSession.attack(session, object_id)

        session.attack = AsyncMock(side_effect=attack)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 3, 0.55))

        self.assertEqual(session.select.await_args_list, [call(2), call(5), call(3)])
        self.assertEqual(report.kills, 3)

    async def test_farming_clears_attackers_before_sweeping_all_queued_drops(self):
        session = ScriptedSession()
        world = session.world
        world.add_npc(Npc(3, 7, Position(35, 0, 0), True))
        world.add_npc(Npc(5, 8, Position(25, 0, 0), True))
        session.select = AsyncMock(wraps=session.select)
        actions = []

        async def attack(object_id):
            actions.append(("attack", object_id))
            hits = world.attacks.get(object_id, 0)
            world.record_attack(world.character.object_id, object_id, True)
            if object_id == 2:
                session.events.extend((
                    lambda: world.record_attack(3, world.character.object_id, True),
                    lambda: world.record_attack(5, world.character.object_id, False),
                ))

            session.events.extend((
                lambda: setattr(world.npcs[object_id], "dead", True),
                lambda: world.deaths.update({object_id: 1}),
                lambda: world.drops.update({
                    100 + object_id: Drop(
                        100 + object_id,
                        1_000 + object_id,
                        world.npcs[object_id].position,
                        1,
                        object_id,
                    ),
                }),
            ))

            return hits

        async def pickup(object_id):
            drop = world.drops.pop(object_id)
            actions.append(("pickup", drop.source_id))
            world.character.position = drop.position
            world.pickups.add(object_id)

        session.attack = AsyncMock(side_effect=attack)
        session.pickup = AsyncMock(side_effect=pickup)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 2, 1, 0.55))

        self.assertEqual(session.select.await_args_list, [call(2), call(5), call(3)])
        self.assertEqual(report.stop_reason, "kill limit")
        self.assertEqual(report.kills, 3)
        self.assertEqual([action for action, _object_id in actions], [
            "attack",
            "attack",
            "attack",
            "pickup",
            "pickup",
            "pickup",
        ])
        self.assertEqual(report.loot, {1_002: 1, 1_003: 1, 1_005: 1})

    async def test_farming_clears_an_imminent_aggressor_before_queued_loot(self):
        session = ScriptedSession()
        world = session.world
        aggressor = Npc(3, 7, Position(300, 0, 0), True)
        world.add_npc(aggressor)
        actions = []

        async def attack(object_id):
            actions.append(("attack", object_id))
            hits = world.attacks.get(object_id, 0)
            world.record_attack(world.character.object_id, object_id, True)
            if object_id == 2:
                session.events.append(
                    lambda: setattr(aggressor, "behavior", MonsterBehavior(aggro=True, aggro_range=1000)),
                )

            session.events.extend((
                lambda: setattr(world.npcs[object_id], "dead", True),
                lambda: world.deaths.update({object_id: 1}),
                lambda: world.drops.update({
                    100 + object_id: Drop(
                        100 + object_id,
                        1_000 + object_id,
                        world.npcs[object_id].position,
                        1,
                        object_id,
                    ),
                }),
            ))

            return hits

        async def pickup(object_id):
            drop = world.drops.pop(object_id)
            actions.append(("pickup", drop.source_id))
            world.character.position = drop.position
            world.pickups.add(object_id)

        session.attack = AsyncMock(side_effect=attack)
        session.pickup = AsyncMock(side_effect=pickup)
        profile = FarmProfile(frozenset({1}), 500, 2, 2, 0.55, aggro_range=200)

        report = await farm(session, profile)

        self.assertEqual(report.kills, 2)
        self.assertEqual(actions, [
            ("attack", 2),
            ("attack", 3),
            ("pickup", 2),
            ("pickup", 3),
        ])

    async def test_queued_loot_resumes_after_an_unreachable_attacker_expires(self):
        session = ScriptedSession()
        world = session.world
        attacker = Npc(4, 7, Position(501, 0, 0), True)
        world.add_npc(attacker)

        async def attack(object_id):
            hits = await ScriptedSession.attack(session, object_id)
            session.events.insert(
                0,
                lambda: world.record_attack(attacker.object_id, world.character.object_id, hit=False),
            )

            return hits

        session.attack = attack
        session.pickup = AsyncMock(wraps=session.pickup)

        with patch("c1bot.world.RECENT_ATTACK_TIMEOUT", 0.05):
            report = await farm(session, FarmProfile(frozenset({1}), 500, 2, 1, 0.55))

        self.assertEqual(report.stop_reason, "kill limit")
        session.pickup.assert_awaited_once_with(3)

    def test_attacker_priority_respects_farm_limits_and_empty_selection(self):
        session = ScriptedSession()
        world = session.world
        center = world.character.position
        world.add_npc(Npc(3, 7, Position(1, 0, 0), True))
        world.add_npc(Npc(4, 7, Position(11, 0, 0), True))
        world.add_npc(Npc(5, 7, Position(2, 0, 50), True))
        world.add_npc(Npc(6, 7, Position(3, 0, 0), True))
        boundary = FarmBoundary(((-10, -10), (10, -10), (10, 10), (-10, 10)), 0)
        profile = FarmProfile(frozenset({1}), 0, 1, 1, 0.55, boundary=boundary, monster_z_tolerance=5)

        with patch("c1bot.world.monotonic", return_value=100.0) as clock:
            world.record_attack(3, world.character.object_id, True)
            clock.return_value = 110.0
            for object_id in (4, 5, 6):
                world.record_attack(object_id, world.character.object_id, True)

            self.assertIsNone(_pick_target(world, center, profile, {}, frozenset()))
            self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), world.npcs[6])
            self.assertIs(_pick_target(world, center, profile, {6: float("inf")}, profile.target_ids), world.npcs[2])

    def test_selection_failure_backoff_is_not_bypassed_by_new_attacks(self):
        world = ScriptedSession().world
        target = world.npcs[2]
        center = world.character.position
        profile = FarmProfile(frozenset({1}), 500, 1, 1, 0.55)

        with patch("c1bot.farm.time.monotonic", return_value=100), patch("c1bot.world.monotonic", return_value=100):
            world.record_attack(target.object_id, world.character.object_id, hit=False)
            self.assertIsNone(
                _pick_target(world, center, profile, {}, profile.target_ids,
                             unavailable_until={target.object_id: 101}),
            )

        with patch("c1bot.farm.time.monotonic", return_value=101), patch("c1bot.world.monotonic", return_value=101):
            self.assertIs(
                _pick_target(world, center, profile, {}, profile.target_ids,
                             unavailable_until={target.object_id: 101}),
                target,
            )

    def test_social_names_match_on_the_first_or_last_word_without_cross_matching(self):
        self.assertTrue(_same_social_name_group("Crimson Spider", "Crimson Ant"))
        self.assertTrue(_same_social_name_group("Crimson Spider", "Plain Spider"))
        self.assertFalse(_same_social_name_group("Crimson Spider", "Spider Queen"))
        self.assertFalse(_same_social_name_group("Crimson Spider", "Plain Ant"))

    def test_social_limit_counts_live_neighbors_in_the_targets_name_group_and_allows_defense(self):
        world = ScriptedSession().world
        center = world.character.position
        social = MonsterBehavior(social=True)
        target = Npc(2, 1, Position(50, 0, 0), True, name="Crimson Spider", behavior=social)
        fallback = Npc(3, 1, Position(0, 300, 0), True, name="Kaboo Orc A")
        neighbors = (
            Npc(4, 7, Position(150, 0, 0), True, name="Crimson Ant", behavior=social),
            Npc(5, 7, Position(85, 10, 51), True, name="  plain Spider", behavior=social),
            Npc(6, 7, Position(80, 10, 0), True, dead=True, name="Kaboo Orc B", behavior=social),
            Npc(7, 7, Position(80, 10, 0), False, name="Kaboo Orc B", behavior=social),
            Npc(8, 7, Position(151, 0, 0), True, name="Kaboo Orc B", behavior=social),
            Npc(9, 7, Position(70, 0, 0), True, name="Kaboo Orc B"),
            Npc(10, 7, Position(70, 0, 0), True, name="Kaboo Orc B",
                behavior=MonsterBehavior(social=False, social_range=300)),
            Npc(11, 8, Position(70, 0, 0), True, name="Spores", behavior=social),
            Npc(12, 9, Position(70, 0, 0), True, name="Kaboot Orc", behavior=social),
        )
        world.npcs.update({npc.object_id: npc for npc in (target, fallback, *neighbors)})
        boundary = FarmBoundary(((-80, -20), (80, -20), (80, 320), (-80, 320)), 0)
        profile = FarmProfile(frozenset({1}), 0, 1, 1, 0.55, boundary=boundary, monster_z_tolerance=50,
                              social_radius=100, social_count=2)

        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), target)
        world.npcs[5].position = Position(85, 10, 50)
        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), fallback)

        world.record_attack(target.object_id, world.character.object_id, False)
        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), target)
        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids, attackers_only=True), target)

    def test_imminent_aggressor_bypasses_social_limit_and_outranks_farther_target(self):
        world = ScriptedSession().world
        center = world.character.position
        aggressive_social = MonsterBehavior(aggro=True, social=True)
        aggressor = Npc(2, 1, Position(1150, 0, 0), True, name="Kaboo Orc Fighter",
                        behavior=aggressive_social)
        neighbor = Npc(3, 1, Position(1140, 0, 0), True, name="Kaboo Orc Leader",
                       behavior=MonsterBehavior(social=True))
        fallback = Npc(4, 2, Position(1400, 0, 0), True, name="Spore Fungus")
        world.npcs = {npc.object_id: npc for npc in (aggressor, neighbor, fallback)}
        profile = FarmProfile(frozenset({1, 2}), 2000, 1, 1, 0.55, social_radius=100, social_count=1)

        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), aggressor)

        aggressor.position = Position(1151, 1200, 0)
        neighbor.position = Position(1140, 1200, 0)
        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), fallback)

    def test_configured_aggro_range_overrides_wiki_range(self):
        world = ScriptedSession().world
        center = world.character.position
        fallback = world.npcs[2]
        fallback.position = Position(100, 0, 0)
        aggressor = Npc(3, 2, Position(0, 750, 0), True, name="Kaboo Orc Fighter",
                        behavior=MonsterBehavior(aggro=True, aggro_range=1000))
        world.add_npc(aggressor)

        at_margin = FarmProfile(frozenset({1}), 2000, 1, 1, 0.55, aggro_range=600)
        outside_margin = FarmProfile(frozenset({1}), 2000, 1, 1, 0.55, aggro_range=599)

        self.assertIs(_pick_target(world, center, at_margin, {}, at_margin.target_ids), aggressor)
        self.assertIs(_pick_target(world, center, outside_margin, {}, outside_margin.target_ids), fallback)

    async def test_imminent_aggressor_omits_native_social_attack_guard(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        target.position = Position(1150, 0, 0)
        target.name = "Kaboo Orc Fighter"
        target.behavior = MonsterBehavior(aggro=True, social=True)
        world.add_npc(Npc(3, 1, Position(1140, 0, 0), True, name="Kaboo Orc Leader",
                          behavior=MonsterBehavior(social=True)))
        session.attack = AsyncMock(wraps=session.attack)
        profile = FarmProfile(frozenset({1}), 2000, 1, 1, 0.55, social_radius=100, social_count=1)

        report = await farm(session, profile)

        session.attack.assert_awaited_once_with(target.object_id)
        self.assertEqual(report.kills, 1)

    def test_unchecked_aggressor_on_route_prefers_a_safe_farming_target(self):
        world = ScriptedSession().world
        center = world.character.position
        target = Npc(2, 1, Position(3000, 0, 0), True, name="Spore Fungus")
        aggressor = Npc(3, 2, Position(1500, 100, 0), True, name="Kaboo Orc Fighter",
                        behavior=MonsterBehavior(aggro=True, social=True))
        neighbor = Npc(4, 2, Position(1510, 100, 0), True, name="Kaboo Orc Leader",
                       behavior=MonsterBehavior(social=True))
        safe_target = Npc(5, 1, Position(0, 3500, 0), True, name="Spore Fungus")
        world.npcs = {npc.object_id: npc for npc in (target, aggressor, neighbor, safe_target)}
        profile = FarmProfile(frozenset({1}), 4000, 1, 1, 0.55, social_radius=100, social_count=1)

        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), safe_target)

        aggressor.position = Position(1500, 1200, 0)
        neighbor.position = Position(1510, 1200, 0)
        self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), target)

    async def test_approach_is_preempted_when_a_detour_reaches_an_aggressor(self):
        session = ScriptedSession()
        world = session.world
        target = world.npcs[2]
        target.position = Position(1500, 0, 0)
        aggressor = Npc(3, 2, Position(0, 2000, 0), True, name="Kaboo Orc Fighter",
                        behavior=MonsterBehavior(aggro=True))
        world.add_npc(aggressor)
        session.select = AsyncMock(wraps=session.select)

        async def attack(object_id, *, social_limit=None):
            if object_id == target.object_id:
                session.moving = True
                session.events.append(lambda: setattr(world.character, "position", Position(0, 900, 0)))

                return world.attacks.get(object_id, 0)

            return await ScriptedSession.attack(session, object_id, social_limit=social_limit)

        session.attack = AsyncMock(side_effect=attack)
        profile = FarmProfile(frozenset({1}), 4000, 1, 1, 0.55)

        with self.assertLogs("c1bot.farm", level="INFO") as activity:
            report = await farm(session, profile)

        self.assertEqual(session.select.await_args_list, [call(target.object_id), call(aggressor.object_id)])
        self.assertEqual([request.args[0] for request in session.attack.await_args_list],
                         [target.object_id, aggressor.object_id])
        self.assertIn(
            f"Abandoning approach to NPC {target.object_id} for imminent aggressor NPC {aggressor.object_id}.",
            [record.getMessage() for record in activity.records],
        )
        self.assertEqual(report.kills, 1)

    async def test_farming_abandons_an_approach_that_becomes_crowded(self):
        session = ScriptedSession()
        world = session.world
        social = MonsterBehavior(social=True)
        target = Npc(2, 20509, Position(0, 0, 0), True, name="Spore Fungus", behavior=social)
        first_neighbor = Npc(3, 20509, Position(403, 0, 0), True, name="Spore Fungus", behavior=social)
        second_neighbor = Npc(4, 20509, Position(684, 0, 0), True, name="Spore Fungus", behavior=social)
        fallback = Npc(5, 7, Position(800, 0, 0), True, name="Kaboo Orc")
        world.npcs.update({npc.object_id: npc for npc in (target, first_neighbor, second_neighbor, fallback)})
        session.stop_farm_movement = AsyncMock(wraps=session.stop_farm_movement)

        async def attack(object_id, *, social_limit=None):
            if object_id == target.object_id:
                self.assertEqual(social_limit, SocialTargetLimit(400, 1, 500, (20509,)))
                session.moving = True
                session.events.append(lambda: setattr(target, "position", Position(306, 0, 0)))

                return 0

            self.assertFalse(session.moving)
            self.assertEqual(session.stop_farm_movement.await_count, 1)

            return await ScriptedSession.attack(session, object_id)

        session.attack = AsyncMock(side_effect=attack)
        profile = FarmProfile(frozenset({20509, 7}), 1000, 1, 1, 0.55, social_count=1, social_radius=400)

        with self.assertLogs("c1bot.farm", level="INFO") as activity:
            report = await farm(session, profile)

        self.assertEqual(report.kills, 1)
        self.assertEqual([request.args for request in session.attack.await_args_list], [(2,), (5,)])
        self.assertIn("Skipping NPC 2 because nearby social mobs reached the configured limit.",
                      [record.getMessage() for record in activity.records])

    async def test_client_skips_a_players_target_until_it_attacks_us_or_the_claim_expires(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        world = session.world
        world.character.object_id = 1
        center = world.character.position
        mob = Npc(2, 1, Position(10, 0, 0), True)
        fallback = Npc(3, 1, Position(25, 0, 0), True)
        world.add_npc(mob)
        world.add_npc(fallback)
        profile = FarmProfile(frozenset({1}), 500, 1, 1, 0.55)

        with patch("c1bot.world.monotonic", return_value=100.0) as clock:
            session._apply({"type": "attack-hit", "attacker": 3, "target": 2, "hit": True, "otherPlayer": False})
            self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), mob)

            session._apply({"type": "attack-hit", "attacker": 9, "target": 2, "hit": False, "otherPlayer": True})
            self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), fallback)

            clock.return_value = 105.0
            session._apply({"type": "incoming-attack", "attacker": 2, "target": 1, "hit": False})
            self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), mob)

            clock.return_value = 112.0
            session._apply({"type": "attack-hit", "attacker": 9, "target": 2, "hit": False, "otherPlayer": True})
            clock.return_value = 115.0
            self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), fallback)

            clock.return_value = 122.0
            self.assertIs(_pick_target(world, center, profile, {}, profile.target_ids), mob)

    async def test_unknown_external_hit_marks_target_contested(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        world = session.world
        world.character.object_id = 1
        world.add_npc(Npc(2, 1, Position(10, 0, 0), True))

        with patch("c1bot.world.monotonic", return_value=100.0):
            session._apply({"type": "attack-hit", "attacker": 9, "target": 2,
                            "hit": True, "otherPlayer": False})

            self.assertTrue(world.should_yield_target(2))

    async def test_farming_yields_an_already_damaged_target_before_attacking(self):
        session = ScriptedSession()
        world = session.world
        world.add_npc(Npc(3, 1, Position(25, 0, 0), True))
        session.attack = AsyncMock(wraps=session.attack)
        session.cancel_target = AsyncMock(wraps=session.cancel_target)

        async def select(object_id, *, force=False):
            await ScriptedSession.select(session, object_id, force=force)
            world.target_health = (50, 100) if object_id == 2 else (100, 100)

        session.select = select

        with self.assertLogs("c1bot.farm", level="INFO") as activity:
            report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(session.attack.await_args_list, [call(3)])
        session.cancel_target.assert_awaited_once()
        self.assertEqual(report.kills, 1)
        self.assertIn("Yielding NPC 2 because it was already damaged at 50/100 HP.",
                      [record.getMessage() for record in activity.records])

    async def test_farming_accepts_a_damaged_target_that_recently_attacked_us(self):
        session = ScriptedSession()
        world = session.world
        world.record_attack(2, world.character.object_id, hit=False)
        session.attack = AsyncMock(wraps=session.attack)

        async def select(object_id, *, force=False):
            await ScriptedSession.select(session, object_id, force=force)
            world.target_health = (50, 100)

        session.select = select
        report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        session.attack.assert_awaited_once_with(2)
        self.assertEqual(report.kills, 1)

    async def test_other_player_skill_cast_marks_an_npc_contested_without_recording_a_hit(self):
        session = NativeClientSession(NativeClientEvents(), Mock())
        world = session.world
        world.character.object_id = 1
        world.add_npc(Npc(2, 1, Position(10, 0, 0), True))

        with patch("c1bot.world.monotonic", return_value=100.0):
            session._apply({"type": "skill-attack", "attacker": 9, "target": 2,
                            "hit": False, "otherPlayer": True})

            self.assertTrue(world.should_yield_target(2))
            self.assertEqual(world.other_hits, {})

            session._apply({"type": "incoming-attack", "attacker": 2, "target": 1, "hit": False})
            self.assertFalse(world.should_yield_target(2))

    async def test_farming_cancels_an_engagement_when_another_player_starts_attacking(self):
        session = ScriptedSession()
        world = session.world
        world.add_npc(Npc(3, 1, Position(25, 0, 0), True))
        session.cancel_target = AsyncMock(wraps=session.cancel_target)

        async def attack(object_id):
            if object_id == 2:
                session.events.append(lambda: world.record_attack(9, 2, hit=False, other_player=True))

                return 0

            session.cancel_target.assert_awaited_once()

            return await ScriptedSession.attack(session, object_id)

        session.attack = AsyncMock(side_effect=attack)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(session.attack.await_args_list, [call(2), call(3)])
        self.assertEqual(report.stop_reason, "kill limit")

    async def test_drawn_boundary_filters_targets_and_drops(self):
        session = ScriptedSession()
        world = session.world
        world.character.position = Position(9, 0, 0)
        world.npcs[4] = Npc(4, 1, Position(11, 0, 0), True)
        session.select = AsyncMock(wraps=session.select)
        session.pickup = AsyncMock(wraps=session.pickup)
        session.events.append(lambda: world.drops.update({5: Drop(5, 57, Position(11, 0, 0), 4, 2)}))

        boundary = FarmBoundary(((-10, -10), (10, -10), (10, 10), (-10, 10)), 0)
        report = await farm(session, FarmProfile(frozenset({1}), 0, 10, 1, 0.55, boundary=boundary))

        session.select.assert_awaited_once_with(2)
        session.pickup.assert_awaited_once_with(3)
        self.assertEqual(world.count_item(57), 8)
        self.assertEqual(report.missed_pickups, 0)
        self.assertIsNone(session.movement_boundary)

    async def test_radius_filters_drops(self):
        session = ScriptedSession()
        session.world.drops[5] = Drop(5, 57, Position(501, 0, 0), 4, 2)
        session.pickup = AsyncMock(wraps=session.pickup)
        report = await farm(session, FarmProfile(frozenset({1}), 500, 1, 1, 0.55))

        self.assertEqual(report.kills, 1)
        session.pickup.assert_awaited_once_with(3)

    async def test_radius_exit_interrupts_combat(self):
        events = NativeClientEvents()

        async def perform(action, _arguments, command_id, _timeout):
            if action == "select":
                events._enqueue({
                    "type": "player-update", "position": {"x": 0, "y": 0, "z": 0}, "target": {"user": 2},
                })
            elif action == "attack":
                events._enqueue({"type": "attack-dispatched", "commandId": command_id})
                events._enqueue({
                    "type": "player-update", "position": {"x": 11, "y": 0, "z": 0}, "target": {"user": 2},
                })

            return True

        exports = Mock(perform=AsyncMock(side_effect=perform))
        session = NativeClientSession(events, exports)
        session.world.character.object_id = 1
        session.world.npcs[2] = Npc(2, 20325, Position(5, 0, 0), True)
        session.movement_ready = True

        with patch("c1bot.boundary.BOUNDARY_EXIT_GRACE", 0.02):
            report = await farm(session, FarmProfile(frozenset({20325}), 10, 1, None, 0.55))

        self.assertEqual(report.stop_reason, "character left the farming area")
        self.assertEqual([action.args[0] for action in exports.perform.await_args_list],
                         ["select", "attack", "stop", "cancel"])

    async def test_area_exit_stops_search_without_another_event(self):
        boundary = FarmBoundary(((-10, -10), (10, -10), (10, 10), (-10, 10)), 0)

        for area, reason in ((boundary, "character crossed the drawn boundary"),
                             (None, "character left the farming area")):
            with self.subTest(area=area):
                events = NativeClientEvents()
                events._enqueue({"type": "player-update", "position": {"x": 11, "y": 0, "z": 0}})
                exports = Mock(perform=AsyncMock(return_value=True))
                session = NativeClientSession(events, exports)
                session.movement_ready = True
                profile = FarmProfile(frozenset({20325}), 10, 0.5, None, 0.55, boundary=area)

                with patch("c1bot.boundary.BOUNDARY_EXIT_GRACE", 0.02):
                    report = await farm(session, profile)

                self.assertTrue(report.stop_reason.startswith(reason), report.stop_reason)
                exports.perform.assert_awaited_once_with("stop", [], 1, ANY)
