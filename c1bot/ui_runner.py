"""Run a C1 farming session outside the desktop event loop."""

import asyncio
import logging
from collections import Counter
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import TypeVar

from .farm import DEFAULT_MONSTER_Z_TOLERANCE, LOGGER, FarmProfile, FarmReport, farm
from .client_session import NativeClientSession, connect_client
from .panic import PanicTrigger, disconnect_until_accepted, flee_until_disconnected, panic_trigger
from .paths import calibrate_path, load_routes, replay_path
from .scripting import ScriptBot, ScriptError, ScriptStopped, run_script
from .session import GameSession
from .world import CombatSkill, MonsterBehavior, Position, World


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    level: int
    hp: int
    max_hp: int
    mp: int
    max_mp: int
    position: Position | None = None
    mobs: tuple[Position, ...] = ()
    npc_ids: tuple[int, ...] = ()
    npc_counts: tuple[tuple[int, int], ...] = ()
    npc_names: tuple[tuple[int, str], ...] = ()
    npc_levels: tuple[tuple[int, int], ...] = ()
    monster_z_tolerance: int = DEFAULT_MONSTER_Z_TOLERANCE
    attackers: tuple[tuple[str, Position], ...] = ()
    npc_behaviors: tuple[tuple[int, MonsterBehavior], ...] = ()
    character_name: str = ""
    combat_skills: tuple[CombatSkill, ...] | None = None
    inventory: tuple[tuple[int, int], ...] = ()
    inventory_names: tuple[tuple[int, str], ...] = ()
    experience: int | None = None
    experience_per_hour: float | None = None


@dataclass(frozen=True, slots=True)
class RunFinished:
    report: FarmReport | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class RunWaiting:
    """The client is waiting for the player to enter the world."""


@dataclass(frozen=True, slots=True)
class RunReady:
    report: FarmReport | None = None
    replay_result: str | None = None
    replay_route: str | None = None
    calibrated_points: tuple[Position, ...] | None = None
    failed_waypoint: int | None = None


@dataclass(frozen=True, slots=True)
class RunCalibrationProgress:
    route: str
    points: tuple[Position, ...]
    next_waypoint: int


@dataclass(frozen=True, slots=True)
class _FarmRequest:
    profile: FarmProfile
    acknowledge_human_check: bool
    script_path: Path | None = None
    resuming_after_panic: bool = False


@dataclass(frozen=True, slots=True)
class _ReplayRequest:
    name: str
    points: tuple[Position, ...]
    z_tolerance: int
    calibrate: bool = False
    calibration_index: int = 0
    panic_hp_threshold: float | None = None


@dataclass(frozen=True, slots=True)
class _ReplayOutcome:
    message: str
    route: str
    calibrated_points: tuple[Position, ...] | None = None
    failed_waypoint: int | None = None


@dataclass(frozen=True, slots=True)
class RunActivity:
    message: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class RunClientEvent:
    name: str
    payload: dict
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class RunMovementCalibration:
    ready: bool


@dataclass(frozen=True, slots=True)
class RunPanic:
    hp: int
    max_hp: int
    threshold_percent: int


@dataclass(frozen=True, slots=True)
class RunPanicResumed:
    """The character re-entered the world and farming is resuming."""


RunEvent = (RunActivity | RunSnapshot | RunFinished | RunWaiting | RunReady | RunCalibrationProgress | RunClientEvent
            | RunMovementCalibration | RunPanic | RunPanicResumed)
OperationResult = TypeVar("OperationResult")
EMERGENCY_DISCONNECT_REASONS = frozenset({"human-check detected", "character died"})
PANIC_REENTRY_DELAY = 1.0


class _RunLogHandler(logging.Handler):
    def __init__(self, events: SimpleQueue[RunEvent]) -> None:
        super().__init__(logging.INFO)
        self.events = events

    def emit(self, record: logging.LogRecord) -> None:
        self.events.put(RunActivity(self.format(record), datetime.fromtimestamp(record.created, UTC)))


class RunWorker:
    def __init__(self, profile: FarmProfile | None, script_path: Path | None = None) -> None:
        self.events: SimpleQueue[RunEvent] = SimpleQueue()
        self._detach_requested = Event()
        self._stop_requested = Event()
        self._active: tuple[asyncio.AbstractEventLoop, asyncio.Task] | None = None
        self._operation_task: asyncio.Task | None = None
        self._script_task: asyncio.Task | None = None
        self._initial_script_path = script_path
        self._resume_profile = profile
        self._target_ids = profile.target_ids if profile else frozenset()
        self._monster_z_tolerance = profile.monster_z_tolerance if profile else DEFAULT_MONSTER_Z_TOLERANCE
        self._operations: SimpleQueue[_FarmRequest | _ReplayRequest] = SimpleQueue()
        Thread(target=self._work, args=(profile,), name="c1-farm", daemon=True).start()

    def set_targets(self, target_ids: frozenset[int]) -> None:
        # Publish an entire immutable selection to the farming thread.
        self._target_ids = target_ids

    def begin_farming(self, profile: FarmProfile, script_path: Path | None = None) -> None:
        self._stop_requested.clear()
        self.set_targets(profile.target_ids)
        self._monster_z_tolerance = profile.monster_z_tolerance
        self._resume_profile = profile
        self._operations.put(_FarmRequest(profile, True, script_path))

    def begin_replay(self, name: str, points: tuple[Position, ...], z_tolerance: int, *,
                     calibrate: bool = False, calibration_index: int = 0,
                     panic_hp_threshold: float | None = None) -> None:
        self._stop_requested.clear()
        self._monster_z_tolerance = z_tolerance
        self._operations.put(_ReplayRequest(
            name,
            points,
            z_tolerance,
            calibrate,
            calibration_index,
            panic_hp_threshold,
        ))

    def stop_operation(self) -> None:
        self._stop_requested.set()
        active = self._active

        if active is not None:
            with suppress(RuntimeError):
                active[0].call_soon_threadsafe(self._cancel_operation)

    stop_farming = stop_operation

    def _cancel_operation(self) -> None:
        task = self._script_task or self._operation_task

        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    def detach(self) -> None:
        if self._detach_requested.is_set():
            return

        self._detach_requested.set()
        active = self._active

        if active is not None:
            loop, task = active

            with suppress(RuntimeError):
                loop.call_soon_threadsafe(self._cancel_connection, task)

    def _cancel_connection(self, task: asyncio.Task) -> None:
        if self._operation_task is None:
            task.cancel()
        else:
            self._cancel_operation()

    def _work(self, profile: FarmProfile | None) -> None:
        handler = _RunLogHandler(self.events)
        previous_level = LOGGER.level
        LOGGER.addHandler(handler)
        LOGGER.setLevel(logging.INFO)

        try:
            report = asyncio.run(self._run(profile))
            result = RunFinished(report=report)
        except asyncio.CancelledError:
            result = RunFinished()
        except Exception as error:
            result = RunFinished(error=str(error) or type(error).__name__)
        finally:
            LOGGER.removeHandler(handler)
            LOGGER.setLevel(previous_level)

        self.events.put(result)

    async def _run(self, profile: FarmProfile | None) -> FarmReport:
        self._active = (asyncio.get_running_loop(), asyncio.current_task())

        try:
            if self._detach_requested.is_set():
                raise asyncio.CancelledError

            async with connect_client(
                on_waiting=lambda: self.events.put(RunWaiting()),
                on_event=lambda name, payload: self.events.put(RunClientEvent(name, payload)),
            ) as session:
                await session.observe(1)
                self.events.put(RunActivity(f"Attached to C1 as {session.world.character.name}."))
                await self._await_movement_calibration(session)

                return await self._run_attached(session, profile, self._initial_script_path)
        finally:
            self._active = None

    async def _await_movement_calibration(self, session: NativeClientSession) -> None:
        if session.movement_ready:
            return

        self.events.put(RunMovementCalibration(False))

        while not session.movement_ready:
            await session.observe(0.25)
            self._publish(session.world)

        self.events.put(RunMovementCalibration(True))

    async def _run_attached(self, session: GameSession, profile: FarmProfile | None,
                            script_path: Path | None = None) -> FarmReport:
        operation: _FarmRequest | _ReplayRequest | None = (
            _FarmRequest(profile, False, script_path) if profile is not None else None
        )
        report: FarmReport | None = None
        panic_rearming = False

        while not self._detach_requested.is_set():
            replay_outcome = None
            panic_reason = None
            if isinstance(operation, _FarmRequest):
                if operation.profile.center is None and operation.profile.boundary is None:
                    anchored_profile = replace(operation.profile, center=session.world.character.position)
                    operation = replace(operation, profile=anchored_profile)
                    self._resume_profile = anchored_profile

                if operation.acknowledge_human_check:
                    session.world.human_check_pending = False

                if operation.script_path is None:
                    farm_operation = (
                        self._run_farm(session, operation.profile, resuming_after_panic=True)
                        if operation.resuming_after_panic
                        else self._run_farm(session, operation.profile)
                    )
                    report, panic_reason = await self._run_with_panic(
                        session,
                        operation.profile.panic_hp_threshold,
                        farm_operation,
                        rearming=panic_rearming,
                    )
                else:
                    report, panic_reason = await self._run_with_panic(
                        session,
                        operation.profile.panic_hp_threshold,
                        self._run_scripted_farm(session, operation.profile, operation.script_path),
                        rearming=panic_rearming,
                    )

                if report.stop_reason.startswith("connection ended:"):
                    return report

                if panic_reason is None:
                    await session.stop_farm_movement()
            elif operation is not None:
                session.world.human_check_pending = False
                report = None
                replay_outcome, panic_reason = await self._run_with_panic(
                    session,
                    operation.panic_hp_threshold,
                    self._run_replay(session, operation),
                    rearming=panic_rearming,
                )

            if panic_reason is not None:
                resume_profile = operation.profile if isinstance(operation, _FarmRequest) else self._resume_profile
                can_resume = (resume_profile is not None and session.world.character.hp > 0
                              and not session.world.human_check_pending)
                if can_resume:
                    await self._resume_after_panic(session, resume_profile)
                    operation = _FarmRequest(resume_profile, False, resuming_after_panic=True)
                    report = None
                    panic_rearming = True

                    continue

                if report is None:
                    report = FarmReport()

                if session.world.human_check_pending:
                    report.stop_reason = "human-check detected"
                elif session.world.character.hp <= 0:
                    report.stop_reason = "character died"
                else:
                    report.stop_reason = panic_reason

                return report

            panic_rearming = False

            if self._detach_requested.is_set():
                break

            emergency_reason = None
            if report is not None and report.stop_reason in EMERGENCY_DISCONNECT_REASONS:
                emergency_reason = report.stop_reason
            elif replay_outcome is not None and replay_outcome.message in EMERGENCY_DISCONNECT_REASONS:
                emergency_reason = replay_outcome.message

            if emergency_reason is not None:
                if report is None:
                    await session.stop_farm_movement()
                    report = FarmReport(stop_reason=emergency_reason)

                await self._disconnect_after_emergency(session, emergency_reason)

                return report

            operation = None
            self._publish(session.world, report=report)
            self.events.put(RunReady(
                report,
                None if replay_outcome is None else replay_outcome.message,
                None if replay_outcome is None else replay_outcome.route,
                None if replay_outcome is None else replay_outcome.calibrated_points,
                None if replay_outcome is None else replay_outcome.failed_waypoint,
            ))

            while operation is None:
                await session.observe(0.25)
                self._publish(session.world, report=report)

                emergency_reason = (
                    "character died" if session.world.character.hp <= 0
                    else "human-check detected" if session.world.human_check_pending
                    else None
                )
                if emergency_reason is not None:
                    await session.stop_farm_movement()
                    await self._disconnect_after_emergency(session, emergency_reason)

                    emergency_report = report if report is not None else FarmReport()
                    emergency_report.stop_reason = emergency_reason

                    return emergency_report

                with suppress(Empty):
                    operation = self._operations.get_nowait()

        raise asyncio.CancelledError

    async def _disconnect_after_emergency(self, session: GameSession, reason: str) -> None:
        if reason == "human-check detected":
            message = "Human check combat finished; requesting disconnect until the server accepts it."
        else:
            message = "Character died; requesting disconnect until the server accepts it."

        self.events.put(RunActivity(message))
        await disconnect_until_accepted(session, interrupted=self._detach_requested.is_set)
        self.events.put(RunActivity("Disconnect accepted; returning to character selection."))

    async def _resume_after_panic(self, session: GameSession, profile: FarmProfile) -> None:
        character = session.world.character.name
        self.events.put(RunActivity(
            f"Panic restart accepted; reconnecting {character} in {PANIC_REENTRY_DELAY:g} second."
        ))
        await asyncio.sleep(PANIC_REENTRY_DELAY)
        await session.reenter_world(character)
        self.events.put(RunActivity(f"{character} re-entered the world; refreshing movement."))
        await self._await_movement_calibration(session)
        self._resume_profile = profile
        self.events.put(RunActivity("Panic recovery complete; resuming farming and recovery."))
        self.events.put(RunPanicResumed())

    async def _run_with_panic(self, session: GameSession, threshold: float | None,
                              operation: Coroutine[object, object, OperationResult], *,
                              rearming: bool = False) -> tuple[OperationResult, str | None]:
        if threshold is None:
            return await operation, None

        operation_task = asyncio.create_task(operation)
        panic_task = asyncio.create_task(self._wait_for_panic(session.world, threshold, rearming=rearming))

        try:
            done, _ = await asyncio.wait((operation_task, panic_task), return_when=asyncio.FIRST_COMPLETED)
            if operation_task in done:
                panic_task.cancel()

                return operation_task.result(), None

            trigger = panic_task.result()
            self.events.put(RunPanic(trigger.hp, trigger.max_hp, trigger.percent))
            self.events.put(RunActivity(
                f"Panic triggered at {trigger.hp:,}/{trigger.max_hp:,} HP "
                f"(below {trigger.percent}%). Fleeing until emergency restart is accepted.",
            ))
            operation_task.cancel()
            result = await operation_task
            reason = await flee_until_disconnected(session, interrupted=self._detach_requested.is_set)

            return result, reason
        finally:
            for task in (panic_task, operation_task):
                if not task.done():
                    task.cancel()

            for task in (panic_task, operation_task):
                with suppress(asyncio.CancelledError):
                    await task

    async def _wait_for_panic(self, world: World, threshold: float, *, rearming: bool = False) -> PanicTrigger:
        if rearming:
            while (trigger := panic_trigger(world, threshold)) is not None:
                if world.recent_attackers():
                    return trigger

                await asyncio.sleep(0.05)

        while (trigger := panic_trigger(world, threshold)) is None:
            await asyncio.sleep(0.05)

        return trigger

    async def _run_replay(self, session: GameSession, request: _ReplayRequest) -> _ReplayOutcome:
        if self._stop_requested.is_set() or self._detach_requested.is_set():
            return _ReplayOutcome("stopped by operator", request.name)

        def joined(index: int) -> None:
            self.events.put(RunActivity(f"Joined {request.name} at waypoint {index + 1} of {len(request.points)}."))

        def approaching(index: int, legs: int, distance: int) -> None:
            self.events.put(RunActivity(
                f"Approaching {request.name} waypoint {index + 1} from {distance:,} units in {legs} pre-route legs.",
            ))

        if request.calibrate and request.calibration_index:
            action = f"Resuming manually created route calibration at waypoint {request.calibration_index + 1}"
        elif request.calibrate:
            action = "Calibrating manually created route"
        else:
            action = "Replaying path"

        self.events.put(RunActivity(f"{action} {request.name}."))
        self._publish(session.world)
        ticker = asyncio.create_task(self._track(session.world))
        if request.calibrate:
            def checkpoint(points: tuple[Position, ...], next_waypoint: int) -> None:
                self.events.put(RunCalibrationProgress(request.name, points, next_waypoint))

            self._operation_task = asyncio.create_task(calibrate_path(
                session,
                request.points,
                calibration_index=request.calibration_index,
                progress=checkpoint,
            ))
        else:
            self._operation_task = asyncio.create_task(replay_path(
                session,
                request.points,
                z_tolerance=request.z_tolerance,
                joined=joined,
                approaching=approaching,
            ))

        try:
            result = await self._operation_task
            if request.calibrate:
                return _ReplayOutcome(
                    result.message,
                    request.name,
                    result.points if result.complete else None,
                    result.failed_waypoint,
                )

            return _ReplayOutcome(result, request.name)
        except asyncio.CancelledError:
            return _ReplayOutcome("stopped by operator", request.name)
        finally:
            self._operation_task = None
            ticker.cancel()

            with suppress(asyncio.CancelledError):
                await ticker

    async def _run_farm(self, session: GameSession, profile: FarmProfile, *,
                        resuming_after_panic: bool = False) -> FarmReport:
        report = FarmReport()
        world = session.world
        report.observe_experience(world.character.experience)

        if profile.boundary is None:
            center = profile.center or world.character.position
            self.events.put(RunActivity(f"Farm center {center.coordinates()} · radius {profile.radius:,} units"))
        else:
            self.events.put(RunActivity(
                f"Drawn boundary · {len(profile.boundary.vertices)} corners · Z {profile.boundary.floor}",
            ))

        if profile.maintain_distance:
            self.events.put(RunActivity(f"Maintaining {profile.retreat_distance:,} units from farming targets"))

        started_at = asyncio.get_running_loop().time()
        self._publish(world, report=report, elapsed=0)
        ticker = asyncio.create_task(self._track(world, report=report, started_at=started_at))

        try:
            if self._stop_requested.is_set() or self._detach_requested.is_set():
                report.stop_reason = "stopped by operator"
            else:
                if resuming_after_panic:
                    farm_operation = farm(
                        session,
                        profile,
                        report=report,
                        selected_targets=lambda: self._target_ids,
                        allow_initial_recenter=True,
                    )
                else:
                    farm_operation = farm(
                        session,
                        profile,
                        report=report,
                        selected_targets=lambda: self._target_ids,
                    )

                self._operation_task = asyncio.create_task(farm_operation)
                await self._operation_task
        except asyncio.CancelledError:
            report.stop_reason = "stopped by operator"
        finally:
            self._operation_task = None
            ticker.cancel()

            with suppress(asyncio.CancelledError):
                await ticker

        report.observe_experience(world.character.experience)
        self._publish(world, report=report)

        return report

    async def _run_scripted_farm(self, session: GameSession, profile: FarmProfile,
                                 script_path: Path) -> FarmReport:
        farm_runner = asyncio.create_task(self._run_farm(session, profile))
        stopped_by_script = False
        route_result = None
        script_error = None
        interrupted_reason = None
        canceled = False

        await asyncio.sleep(0)

        def check_script_state() -> None:
            if self._stop_requested.is_set() or self._detach_requested.is_set():
                raise asyncio.CancelledError

            if session.world.human_check_pending:
                raise ScriptStopped("human-check detected")

            if farm_runner.done() and not stopped_by_script:
                raise ScriptStopped(farm_runner.result().stop_reason)

        async def wait(seconds: float) -> None:
            check_script_state()

            if farm_runner.done():
                await session.observe(seconds)
            else:
                await asyncio.sleep(seconds)

            check_script_state()

        async def stop_farming() -> None:
            nonlocal stopped_by_script
            check_script_state()
            stopped_by_script = True

            while self._operation_task is None and not farm_runner.done():
                await asyncio.sleep(0)

            task = self._operation_task
            if task is not None and not task.done() and not task.cancelling():
                task.cancel()

            await farm_runner

        async def run_route(name: str) -> str:
            nonlocal route_result
            check_script_state()
            if not stopped_by_script or not farm_runner.done():
                raise ScriptError("Call await bot.stop_farming() before bot.run_route().")

            routes = load_routes()
            route_name = next((label for label in routes if label.casefold() == name.casefold()), None)
            if route_name is None:
                raise ScriptError(f'No saved route named "{name}".')

            route = routes[route_name]
            if route.manually_created and not route.calibrated:
                raise ScriptError(f'Route "{route_name}" needs calibration in the Routes tab.')

            request = _ReplayRequest(route_name, route.points, profile.monster_z_tolerance)
            outcome = await self._run_replay(session, request)
            route_result = outcome.message
            check_script_state()

            return route_result

        def log(message: str) -> None:
            self.events.put(RunActivity(f"Script · {message}"))

        bot = ScriptBot(session.world, wait=wait, stop_farming=stop_farming, run_route=run_route, log=log)
        self.events.put(RunActivity(f"Running automation script {script_path.name}."))
        self._script_task = asyncio.create_task(run_script(script_path, bot))

        try:
            await self._script_task
        except ScriptStopped as error:
            interrupted_reason = str(error)
        except asyncio.CancelledError:
            canceled = True
        except Exception as error:
            script_error = str(error) or type(error).__name__
        finally:
            self._script_task = None

        if canceled or script_error is not None:
            task = self._operation_task
            if task is not None and not task.done() and not task.cancelling():
                task.cancel()

        if not farm_runner.done():
            await farm_runner

        report = farm_runner.result()
        if canceled:
            report.stop_reason = "stopped by operator"
        elif script_error is not None:
            report.stop_reason = f"script failed: {script_error}"
            self.events.put(RunActivity(f"Automation script failed · {script_error}"))
        elif interrupted_reason is not None:
            if interrupted_reason == "human-check detected":
                report.stop_reason = interrupted_reason

            self.events.put(RunActivity(f"Automation script stopped · {interrupted_reason}"))
        elif stopped_by_script:
            suffix = f" · {route_result}" if route_result is not None else ""
            report.stop_reason = f"script completed{suffix}"
            self.events.put(RunActivity(f"Automation script completed{suffix}."))
        else:
            self.events.put(RunActivity("Automation script completed; farming remains active."))

        return report

    async def _track(self, world: World, *, report: FarmReport | None = None,
                     started_at: float | None = None) -> None:
        loop = asyncio.get_running_loop()

        while True:
            await asyncio.sleep(0.25)
            elapsed = loop.time() - started_at if report is not None and started_at is not None else None
            if report is not None:
                report.observe_experience(world.character.experience)

            self._publish(world, report=report, elapsed=elapsed)

    def _publish(self, world: World, *, report: FarmReport | None = None, elapsed: float | None = None) -> None:
        player = world.character
        visible = tuple(npc for npc in world.npcs.values() if npc.attackable and not npc.dead)
        mobs = tuple(npc.position for npc in visible)
        npc_ids = tuple(dict.fromkeys(npc.display_id for npc in visible))
        monster_z_tolerance = getattr(self, "_monster_z_tolerance", DEFAULT_MONSTER_Z_TOLERANCE)
        counts = Counter(npc.display_id for npc in visible
                         if abs(npc.position.z - player.position.z) <= monster_z_tolerance)
        names: dict[int, str] = {}
        levels: dict[int, int] = {}
        behaviors: dict[int, MonsterBehavior] = {}
        inventory = Counter[int]()

        for item_id, count in world.inventory.values():
            inventory[item_id] += count

        for npc in visible:
            if npc.name:
                names.setdefault(npc.display_id, npc.name)

            if npc.level is not None:
                levels.setdefault(npc.display_id, npc.level)

            if npc.behavior is not None:
                behaviors.setdefault(npc.display_id, npc.behavior)

        self.events.put(RunSnapshot(
            level=player.level,
            hp=player.hp,
            max_hp=player.max_hp,
            mp=player.mp,
            max_mp=player.max_mp,
            position=player.position,
            mobs=mobs,
            npc_ids=npc_ids,
            npc_counts=tuple(counts.items()),
            npc_names=tuple(names.items()),
            npc_levels=tuple(levels.items()),
            monster_z_tolerance=monster_z_tolerance,
            attackers=tuple((npc.name or f"NPC #{npc.display_id}", npc.position) for npc in world.recent_attackers()),
            npc_behaviors=tuple(behaviors.items()),
            character_name=player.name,
            combat_skills=None if world.combat_skills is None else tuple(world.combat_skills.values()),
            inventory=tuple(sorted(inventory.items())),
            inventory_names=tuple(
                (item_id, world.inventory_names[item_id])
                for item_id in sorted(inventory)
                if item_id in world.inventory_names
            ),
            experience=None if report is None else report.experience,
            experience_per_hour=None if report is None else report.experience_rate(elapsed),
        ))
