"""Game-session adapter for the verified C1 native client."""

import asyncio
import time
from contextlib import asynccontextmanager, suppress
from math import isfinite
from typing import Callable

from .boundary import BoundaryExitGuard, BoundaryReached, FarmBoundary, FarmRadius
from .client_hooks import native_agent
from .item_wiki import ItemDetails, ItemWiki, ItemWikiError
from .monster_wiki import MonsterDetails, MonsterWiki, MonsterWikiError
from .session import SocialTargetLimit, UnsupportedSessionOperation, wait_for_world
from .world import BowAttack, Character, CombatSkill, Drop, Npc, Position, SkillConditions, World

MAX_PENDING_EVENTS = 1024
PICKUP_ACTION_RANGE = 80
PICKUP_APPROACH_TIMEOUT = 15
PICKUP_MOVE_START_TIMEOUT = 1
NATIVE_ACTION_TIMEOUT = 5.0
FARM_STOP_TIMEOUT = 0.5
RESTART_RESPONSE_TIMEOUT = 1.0
WORLD_REENTRY_TIMEOUT = 120.0
CLIENT_ACTION_RECOVERY_ATTEMPTS = 2
SELF_SELECTION_RECOVERY_TIMEOUT = 1.5


class UnsupportedBackendOperation(UnsupportedSessionOperation):
    """A C1 operation whose native client primitive is not known yet."""


class NativeClientEvents:
    def __init__(self, on_event: Callable[[str, dict], None] = lambda _name, _payload: None) -> None:
        self.loop = asyncio.get_running_loop()
        self.queue: asyncio.Queue[dict | ConnectionError] = asyncio.Queue(MAX_PENDING_EVENTS)
        self.error: ConnectionError | None = None
        self.on_event = on_event

    def _notify(self, event: dict) -> None:
        event_type = event.get("type")
        reason = event.get("reason")
        name = reason if event_type == "player-update" and isinstance(reason, str) else event_type

        if isinstance(name, str):
            self.on_event(name, event)

    def _enqueue(self, event: dict | ConnectionError) -> None:
        if self.error is not None:
            return

        if self.queue.full():
            event = ConnectionError("Too many unprocessed events from C1.")

        if isinstance(event, ConnectionError):
            self.error = event

            while not self.queue.empty():
                self.queue.get_nowait()

        self.queue.put_nowait(event)

    def _post(self, event: dict | ConnectionError) -> None:
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self._enqueue, event)

    def message(self, message: dict, _data: bytes | None) -> None:
        if message.get("type") == "error":
            detail = message.get("description") or "The C1 agent reported an error."
            self._post(ConnectionError(detail))

            return

        payload = message.get("payload")

        if not isinstance(payload, dict):
            return

        self._notify(payload)

        if payload.get("type") == "agent-error":
            detail = payload.get("message") or "The C1 agent reported an error."
            self._post(ConnectionError(detail))

            return

        self._post(payload)

    def detached(self, _reason, _crash) -> None:
        self._post(ConnectionError("Disconnected from the C1 window."))

    async def receive(self) -> dict:
        if self.error is not None:
            raise self.error

        event = await self.queue.get()

        if isinstance(event, ConnectionError):
            raise event

        return event


def _object_id(value: str | int | None) -> int:
    if value is None:
        return 0

    return int(value, 0) if isinstance(value, str) else value


def _position(value: dict) -> Position:
    return Position(round(value["x"]), round(value["y"]), round(value["z"]))


def _social_limit_args(limit: SocialTargetLimit | None) -> list[int]:
    return [limit.radius, limit.count, limit.z_tolerance, *limit.npc_ids] if limit is not None else []


class NativeClientSession:
    def __init__(self, events: NativeClientEvents, exports, monster_wiki: MonsterWiki | None = None,
                 item_wiki: ItemWiki | None = None) -> None:
        # Initial resources are not exposed until their first native callbacks.
        # Non-zero placeholders keep initialization distinct from death.
        player = Character(0, "", Position(0, 0, 0), 0, 1, 1, 0, 1)
        self.events = events
        self.exports = exports
        self.world = World(player)
        self.movement_boundary: FarmBoundary | FarmRadius | None = None
        self.boundary_exit = BoundaryExitGuard()
        self.movement_ready = False
        self.moving = False
        self.movement_starts = 0
        self.movement_destination: Position | None = None
        self.sampled_position: Position | None = None
        self.ready = False
        self.inventory_ready = False
        self.next_command_id = 1
        self.last_attack_dispatch: int | None = None
        self.last_skill_dispatch: tuple[int, int] | None = None
        self.last_skill_start: tuple[int, int] | None = None
        self.last_skill_resolution: int | None = None
        self.target_selection_cycle = 0
        self.restart_response_cycle = 0
        self.restart_accepted = False
        self.restart_lock = asyncio.Lock()
        self.in_world = False
        self.world_entry_cycle = 0
        self.player_info_cycle = 0
        self.monster_wiki = monster_wiki
        self.monster_tasks: dict[int, asyncio.Task] = {}
        self.monster_fetch_limit = asyncio.Semaphore(2)
        self.item_wiki = item_wiki
        self.item_tasks: dict[int, asyncio.Task] = {}
        self.item_fetch_limit = asyncio.Semaphore(2)

    async def close(self) -> None:
        tasks = (*self.monster_tasks.values(), *self.item_tasks.values())
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()

        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _ensure_monster_details(self, npc_id: int) -> None:
        if self.monster_wiki is None:
            return

        if details := self.monster_wiki.cached(npc_id):
            self._apply_monster_details(details)

            if details.behavior is not None:
                return

        if npc_id in self.monster_tasks:
            return

        self.monster_tasks[npc_id] = asyncio.create_task(self._load_monster_details(npc_id))

    async def _load_monster_details(self, npc_id: int) -> None:
        if self.monster_wiki is None:
            return

        try:
            async with self.monster_fetch_limit:
                details = await asyncio.to_thread(self.monster_wiki.get, npc_id)
        except (MonsterWikiError, OSError):
            return

        self._apply_monster_details(details)

    def _apply_monster_details(self, details: MonsterDetails) -> None:
        for npc in self.world.npcs.values():
            if npc.display_id == details.npc_id:
                npc.level = details.level
                npc.behavior = details.behavior

                if not npc.name:
                    npc.name = details.name

    def _ensure_item_details(self, item_id: int) -> None:
        if self.item_wiki is None:
            return

        if details := self.item_wiki.cached(item_id):
            self._apply_item_details(details)

            return

        if item_id in self.item_tasks:
            return

        self.item_tasks[item_id] = asyncio.create_task(self._load_item_details(item_id))

    async def _load_item_details(self, item_id: int) -> None:
        if self.item_wiki is None:
            return

        try:
            async with self.item_fetch_limit:
                details = await asyncio.to_thread(self.item_wiki.get, item_id)
        except (ItemWikiError, OSError):
            return

        self._apply_item_details(details)

    def _apply_item_details(self, details: ItemDetails) -> None:
        self.world.inventory_names[details.item_id] = details.name

    async def wait(self, predicate: Callable[[], bool], timeout: float) -> bool:
        return await wait_for_world(predicate, timeout, self.events.receive, self._apply,
                                    lambda: self.world.character.position, self.movement_boundary, self.boundary_exit)

    async def observe(self, seconds: float) -> None:
        await self.wait(lambda: False, seconds)

    def _cancel_command(self, command_id: int) -> None:
        def consume_result(result: asyncio.Future) -> None:
            if not result.cancelled():
                result.exception()

        # This RPC removes a queued action without waiting for another controller tick.
        with suppress(Exception):
            cancellation = asyncio.ensure_future(self.exports.cancel_command(command_id))
            cancellation.add_done_callback(consume_result)

    async def _perform(self, command: str, arguments: list[int]) -> tuple[int, object]:
        if self.events.error is not None:
            raise self.events.error

        command_id = self.next_command_id
        self.next_command_id += 1
        expires_at = int((time.time() + NATIVE_ACTION_TIMEOUT) * 1000)

        try:
            async with asyncio.timeout(NATIVE_ACTION_TIMEOUT):
                result = await self.exports.perform(command, arguments, command_id, expires_at)
        except asyncio.CancelledError:
            self._cancel_command(command_id)
            raise
        except TimeoutError as error:
            self._cancel_command(command_id)
            raise ConnectionError(f"C1 {command} timed out.") from error
        except Exception as error:
            detail = str(error)
            if not detail or detail == "None":
                detail = f"C1 {command} failed ({type(error).__name__})."

            raise ConnectionError(detail) from error

        return command_id, result

    async def select(self, object_id: int, *, force: bool = False) -> None:
        if self.world.target_id == object_id and not force:
            return

        await self._perform("select", [object_id])

    async def attack(self, object_id: int, *, social_limit: SocialTargetLimit | None = None) -> int | None:
        if self.world.target_id != object_id:
            raise UnsupportedBackendOperation("C1 can only attack the target currently selected in the client.")

        command_id, dispatched = await self._perform("attack", [object_id, *_social_limit_args(social_limit)])
        if dispatched is not True:
            return None

        if not await self.wait(lambda: self.last_attack_dispatch == command_id, NATIVE_ACTION_TIMEOUT):
            raise ConnectionError("C1 attack dispatch was not observed.")

        return self.world.attacks.get(object_id, 0)

    async def cast_skill(self, skill_id: int, object_id: int, *, conditions: SkillConditions | None = None,
                         on_start: Callable[[], None] | None = None, social_limit: SocialTargetLimit | None = None,
                         approach_blocked: Callable[[], bool] | None = None) -> int | None:
        if self.world.target_id != object_id or skill_id not in (self.world.combat_skills or {}):
            return None

        return await self._cast_selected_skill("cast-skill", skill_id, object_id, conditions, on_start,
                                               social_limit=social_limit, approach_blocked=approach_blocked)

    async def cast_buff(self, skill_id: int, *, conditions: SkillConditions | None = None) -> None:
        world = self.world
        player_id = world.character.object_id

        def should_skip() -> bool:
            return (world.character.hp <= 0 or world.sitting or world.combat_busy or skill_id in world.active_buffs
                    or bool(world.recent_attackers()))

        if not player_id or should_skip() or skill_id not in (world.combat_skills or {}):
            return

        if world.target_id != player_id:
            _, requested = await self._perform("select-self", [])
            if requested is not True:
                return

            await self.wait(lambda: world.target_id == player_id or should_skip(), 1.5)

        if world.target_id == player_id and not should_skip():
            await self._cast_selected_skill("cast-buff", skill_id, player_id, conditions)

    async def recover_client_actions(self, selection_failures: int) -> bool:
        player_id = self.world.character.object_id
        if not player_id or self.world.character.hp <= 0:
            return False

        for attempt in range(1, CLIENT_ACTION_RECOVERY_ATTEMPTS + 1):
            _, refreshed = await self._perform("refresh-input-context", [attempt])
            if refreshed is not True:
                continue

            selection_cycle = self.target_selection_cycle
            _, requested = await self._perform("probe-self-selection", [])
            if requested is not True:
                continue

            confirmed = await self.wait(
                lambda: self.world.character.hp <= 0 or (
                    self.target_selection_cycle > selection_cycle and self.world.target_id == player_id
                ),
                SELF_SELECTION_RECOVERY_TIMEOUT,
            )
            if confirmed and self.world.target_id == player_id:
                return True

            if self.world.character.hp <= 0:
                return False

        await self._perform(
            "report-action-stall",
            [selection_failures, CLIENT_ACTION_RECOVERY_ATTEMPTS],
        )

        return False

    async def _cast_selected_skill(self, command: str, skill_id: int, object_id: int,
                                   conditions: SkillConditions | None,
                                   on_start: Callable[[], None] | None = None, *,
                                   social_limit: SocialTargetLimit | None = None,
                                   approach_blocked: Callable[[], bool] | None = None) -> int | None:
        arguments = [skill_id, object_id]
        if conditions is not None:
            arguments.extend((conditions.enemy_hp_above if conditions.enemy_hp_above is not None else -1,
                              conditions.player_mp_above if conditions.player_mp_above is not None else -1))
        elif social_limit is not None:
            arguments.extend((-1, -1))

        arguments.extend(_social_limit_args(social_limit))

        command_id, dispatched = await self._perform(command, arguments)
        if dispatched is not True:
            return None

        observed = await self.wait(lambda: self.last_skill_dispatch is not None
                                   and self.last_skill_dispatch[0] == command_id, NATIVE_ACTION_TIMEOUT)
        if not observed:
            raise ConnectionError("C1 skill dispatch was not observed.")

        _, hits_before_cast = self.last_skill_dispatch

        def resolved() -> bool:
            return self.last_skill_resolution == command_id

        def started() -> bool:
            return self.last_skill_start is not None and self.last_skill_start[0] == command_id

        if not await self.wait(lambda: started() or resolved() or (approach_blocked is not None and approach_blocked()),
                               NATIVE_ACTION_TIMEOUT):
            raise ConnectionError("C1 skill start or rejection was not observed.")

        if not started() and not resolved():
            return None

        start = self.last_skill_start
        if start is not None and start[0] == command_id:
            if on_start is not None:
                on_start()

            if not await self.wait(resolved, start[1] / 1000 + NATIVE_ACTION_TIMEOUT):
                raise ConnectionError("C1 skill resolution was not observed.")

        return hits_before_cast

    async def pickup(self, object_id: int) -> None:
        # TODO: Replace this range workaround with a targeted native object action for the requested ground item.
        drop = self.world.drops.get(object_id)
        if self.world.target_id is not None:
            await self.cancel_target()

        if (drop is not None and self.movement_ready
                and self.world.character.position.distance(drop.position) > PICKUP_ACTION_RANGE):
            initial_movement_starts = self.movement_starts
            await self.move_to(drop.position)
            movement_started = await self.wait(
                lambda: (
                    self.world.character.position.distance(drop.position) <= PICKUP_ACTION_RANGE
                    or self.movement_starts > initial_movement_starts
                    or object_id not in self.world.drops
                    or self.world.character.hp <= 0
                ),
                PICKUP_MOVE_START_TIMEOUT,
            )

            if (movement_started and self.moving
                    and self.world.character.position.distance(drop.position) > PICKUP_ACTION_RANGE):
                await self.wait(
                    lambda: (
                        self.world.character.position.distance(drop.position) <= PICKUP_ACTION_RANGE
                        or not self.moving
                        or object_id not in self.world.drops
                        or self.world.character.hp <= 0
                    ),
                    PICKUP_APPROACH_TIMEOUT - PICKUP_MOVE_START_TIMEOUT,
                )

        if object_id not in self.world.drops or self.world.character.hp <= 0:
            return

        await self._perform("pickup", [object_id])

    async def cancel_target(self, *, force: bool = False) -> None:
        if self.world.target_id is None and not force:
            return

        await self._perform("cancel", [])
        self.world.target_id = None
        self.world.target_health = None
        self.world.bow_attack = None

    async def ground_height(self, point: Position) -> int | None:
        _, height = await self._perform("ground-height", list(point.coordinates()))
        if type(height) not in (int, float) or not isfinite(height):
            return None

        return int(height)

    async def request_disconnect(self) -> bool:
        async with self.restart_lock:
            if self.restart_accepted:
                return True

            response_cycle = self.restart_response_cycle
            _, dispatched = await self._perform("restart", [])
            if dispatched is not True:
                return False

            await self.wait(
                lambda: self.restart_response_cycle > response_cycle or self.restart_accepted,
                RESTART_RESPONSE_TIMEOUT,
            )

            return self.restart_accepted

    async def reenter_world(self, character: str = "") -> None:
        if not self.restart_accepted or self.in_world:
            raise ConnectionError("C1 is not waiting at character selection after an accepted restart.")

        entry_cycle = self.world_entry_cycle
        player_info_cycle = self.player_info_cycle
        _, dispatched = await self._perform("reenter", [])
        if dispatched is not True:
            raise ConnectionError(
                "C1 did not retain the selected character slot. "
                "Enter the character manually and start farming again."
            )

        entered = await self.wait(
            lambda: (self.world_entry_cycle > entry_cycle
                     and self.player_info_cycle > player_info_cycle
                     and self.inventory_ready),
            WORLD_REENTRY_TIMEOUT,
        )
        if not entered:
            raise ConnectionError("C1 did not finish entering the world after the panic restart.")

        if character and self.world.character.name != character:
            raise ConnectionError(
                f"The C1 window re-entered as {self.world.character.name!r}. Expected {character!r}."
            )

    async def move_to(self, destination: Position) -> None:
        if (self.movement_boundary is not None
                and not self.movement_boundary.allows(self.world.character.position, destination)):
            raise BoundaryReached("requested movement would cross the farm boundary")

        await self._perform("move", [destination.x, destination.y, destination.z])

    async def stop_movement(self) -> None:
        await self._perform("stop", [])

    async def rest(self, sitting: bool) -> None:
        if self.world.sitting == sitting:
            return

        await self._perform("stance", [int(not sitting)])

    async def stop_farm_movement(self) -> None:
        if self.events.error is not None or self.world.character.hp <= 0:
            return

        with suppress(OSError, TimeoutError):
            async with asyncio.timeout(FARM_STOP_TIMEOUT):
                if self.movement_ready:
                    with suppress(UnsupportedBackendOperation):
                        await self.stop_movement()

                await self.cancel_target()

    def _apply(self, event: dict) -> None:
        event_type = event.get("type")

        if event_type == "agent-ready":
            self.ready = True

            return

        if event_type == "movement-calibrated":
            self.movement_ready = True

            return

        if event_type in {"captcha-challenge", "dialog-box", "html-dialog"}:
            self.world.human_check_pending = True

            return

        if event_type == "restart-response":
            accepted = event.get("accepted")
            if type(accepted) is not bool:
                return

            self.restart_response_cycle += 1
            self.restart_accepted = self.restart_accepted or accepted
            if accepted:
                self._leave_world()

            return

        if event_type == "attack-cooldown":
            # The agent checks the server object ID. The world stores the client's User pointer.
            duration_ms = event.get("durationMs")
            if type(duration_ms) is not int or duration_ms <= 0:
                return

            self.world.attack_ready_at = self.events.loop.time() + duration_ms / 1000
            self.world.attack_cycle += 1
            target = _object_id(event.get("target"))
            self.world.bow_attack = BowAttack(target) if target and self.world.ranged_weapon is not False else None

            return

        if event_type == "attack-canceled":
            target = _object_id(event.get("target"))
            if target and target == self.world.target_id:
                cancellation = BowAttack(target, canceled=True)
                if self.world.bow_attack != cancellation:
                    self.world.bow_attack = cancellation

            return

        if event_type == "experience-update":
            experience = event.get("experience")
            if type(experience) is int and experience >= 0:
                self.world.character.experience = experience

            return

        if event_type == "player-update":
            if event.get("reason") == "target-selected":
                self.target_selection_cycle += 1

            self._apply_player(event)

            return

        if event_type == "stance":
            if type(event.get("sitting")) is bool:
                self.world.sitting = event["sitting"]

            return

        if event_type in ("attack-hit", "incoming-attack", "skill-attack"):
            attacker = _object_id(event.get("attacker"))
            target = _object_id(event.get("target"))

            if attacker and target:
                self.world.record_attack(attacker, target, event.get("hit") is True,
                                         other_player=event.get("otherPlayer") is True)

            return

        if event_type == "attack-dispatched":
            self.last_attack_dispatch = event["commandId"]

            return

        if event_type == "skill-list":
            self.world.combat_skills = {
                row["skillId"]: CombatSkill(row["skillId"], row["name"], row["level"], row["mpCost"], row["castRange"])
                for row in event["skills"]
            }
            self.world.skill_cycle += 1

            return

        if event_type == "active-buffs":
            self.world.active_buffs = set(event["skillIds"])

            return

        if event_type == "skill-dispatched":
            target_id = _object_id(event["target"])
            self.last_skill_dispatch = event["commandId"], self.world.attacks.get(target_id, 0)

            return

        if event_type == "skill-started":
            self.last_skill_start = event["commandId"], event["hitTimeMs"]

            return

        if event_type == "skill-resolved":
            self.last_skill_resolution = event["commandId"]

            return

        if event_type == "skill-cooldown":
            self.world.skill_ready_at[event["skillId"]] = self.events.loop.time() + event["durationMs"] / 1000
            self.world.skill_cycle += 1

            return

        if event_type == "skill-hit":
            attacker = _object_id(event["attacker"])
            target = _object_id(event["target"])
            self.world.record_attack(attacker, target, True, other_player=event.get("otherPlayer") is True)

            return

        if event_type == "npc-info":
            object_id = _object_id(event.get("user"))
            display_id = event.get("npcId")

            if not object_id or not isinstance(display_id, int):
                return

            previous = self.world.npcs.get(object_id)
            if previous is not None and previous.display_id != display_id:
                previous = None

            name = event.get("name")
            self.world.add_npc(Npc(
                object_id,
                display_id,
                _position(event["position"]),
                event.get("attackable") is True,
                name=name if isinstance(name, str) and name else (previous.name if previous else ""),
                level=previous.level if previous else None,
                behavior=previous.behavior if previous else None,
            ))
            self._ensure_monster_details(display_id)

            return

        if event_type == "npc-position":
            npc = self.world.npcs.get(_object_id(event.get("user")))

            if npc is not None:
                npc.position = _position(event["position"])

            return

        if event_type == "npc-delete":
            self.world.remove_npc(_object_id(event.get("user")))

            return

        if event_type == "npc-death":
            object_id = _object_id(event.get("user"))
            self.world.deaths[object_id] = self.world.deaths.get(object_id, 0) + 1
            self.world.incoming_attacks.pop(object_id, None)
            self.world.other_player_attacks.pop(object_id, None)

            if npc := self.world.npcs.get(object_id):
                npc.dead = True

            if object_id == self.world.target_id:
                self.world.target_health = None
                self.world.bow_attack = None

            return

        if event_type == "drop-info":
            object_id = _object_id(event.get("objectId"))
            item_id = event.get("itemId")
            count = event.get("count")
            source_id = _object_id(event.get("source"))
            if not object_id or not isinstance(item_id, int) or not isinstance(count, int):
                return

            previous = self.world.drops.get(object_id)
            if not source_id and previous is not None:
                source_id = previous.source_id

            self.world.drops[object_id] = Drop(
                object_id,
                item_id,
                _position(event["position"]),
                count,
                source_id,
            )

            return

        if event_type == "drop-delete":
            self.world.drops.pop(_object_id(event.get("objectId")), None)

            return

        if event_type == "drop-pickup":
            object_id = _object_id(event.get("objectId"))
            self.world.drops.pop(object_id, None)
            self.world.pickups.add(object_id)

            return

        if event_type == "inventory-count":
            item_id = event.get("itemId")
            count = event.get("count")
            if not isinstance(item_id, int) or not isinstance(count, int):
                return

            matching_keys = [
                key for key, (current_item_id, _) in self.world.inventory.items()
                if current_item_id == item_id
            ]
            for key in matching_keys:
                self.world.inventory.pop(key)

            key = -item_id
            if count > 0:
                self.world.inventory[key] = (item_id, count)
                self._ensure_item_details(item_id)

            return

        if event_type == "inventory-snapshot":
            inventory: dict[int, tuple[int, int]] = {}
            for item in event.get("items", []):
                object_id = _object_id(item.get("objectId"))
                item_id = item.get("itemId")
                count = item.get("count")
                if object_id and isinstance(item_id, int) and isinstance(count, int) and count > 0:
                    inventory[object_id] = (item_id, count)

            self.world.inventory.clear()
            self.world.inventory.update(inventory)
            for item_id in sorted({item_id for item_id, _ in inventory.values()}):
                self._ensure_item_details(item_id)

            self.inventory_ready = True

    def _leave_world(self) -> None:
        self.in_world = False
        self.inventory_ready = False
        self.movement_ready = False
        self.moving = False
        self.movement_destination = None
        self.sampled_position = None
        self.last_attack_dispatch = None
        self.last_skill_dispatch = None
        self.last_skill_start = None
        self.last_skill_resolution = None
        self.world.npcs.clear()
        self.world.drops.clear()
        self.world.inventory.clear()
        self.world.deaths.clear()
        self.world.pickups.clear()
        self.world.attacks.clear()
        self.world.other_hits.clear()
        self.world.attack_attempts.clear()
        self.world.attack_ready_at = 0.0
        self.world.target_id = None
        self.world.target_health = None
        self.world.sitting = False
        self.world.incoming_attacks.clear()
        self.world.other_player_attacks.clear()
        self.world.combat_skills = None
        self.world.skill_ready_at.clear()
        self.world.ranged_weapon = None
        self.world.bow_attack = None
        self.world.combat_busy = False
        self.world.active_buffs.clear()
        self.boundary_exit.reset()

    def _apply_player(self, event: dict) -> None:
        player = self.world.character
        object_id = _object_id(event.get("user"))
        reason = event.get("reason")

        if reason in {"pawn-ready", "user-info"}:
            if not self.in_world:
                self.in_world = True
                self.world_entry_cycle += 1

            self.restart_accepted = False

        if reason == "player-info":
            self.player_info_cycle += 1

        if object_id and object_id != player.object_id:
            self.world.incoming_attacks.clear()
            player.object_id = object_id

        if event.get("name"):
            player.name = event["name"]

        player.position = _position(event["position"])

        if isinstance(event.get("hp"), int):
            player.hp = event["hp"]

        if isinstance(event.get("maxHp"), int):
            player.max_hp = event["maxHp"]

        if isinstance(event.get("mp"), int):
            player.mp = event["mp"]

        if isinstance(event.get("maxMp"), int):
            player.max_mp = event["maxMp"]

        if isinstance(event.get("level"), int):
            player.level = event["level"]

        if isinstance(event.get("combatBusy"), bool):
            self.world.combat_busy = event["combatBusy"]

        ranged_weapon = event.get("rangedWeapon")
        if isinstance(ranged_weapon, bool):
            self.world.ranged_weapon = ranged_weapon
            if not ranged_weapon:
                self.world.bow_attack = None

        target = event.get("target")
        target_id = (_object_id(target.get("user")) or None) if isinstance(target, dict) else None
        if self.world.bow_attack is not None and self.world.bow_attack.target_id != target_id:
            self.world.bow_attack = None

        self.world.target_id = target_id
        self.world.target_health = None

        if self.world.target_id is not None:
            hp, max_hp = target.get("hp"), target.get("maxHp")
            if type(hp) is int and type(max_hp) is int and max_hp > 0 and 0 <= hp <= max_hp:
                self.world.target_health = hp, max_hp

        if event.get("state") == "dead" and event.get("hp") == 0:
            player.hp = 0

        if player.hp <= 0:
            self.world.incoming_attacks.clear()

        if reason in ("pawn-ready", "position"):
            self.sampled_position = player.position

        if reason == "move-start":
            self.moving = True
            self.movement_starts += 1
            destination = event.get("destination")
            self.movement_destination = _position(destination) if isinstance(destination, dict) else None

        if reason == "move-stop":
            self.moving = False
            self.movement_destination = None

        if reason == "attack-start" and self.world.target_id is not None:
            target_id = self.world.target_id
            self.world.attack_attempts[target_id] = self.world.attack_attempts.get(target_id, 0) + 1


@asynccontextmanager
async def connect_client(
    *,
    on_waiting: Callable[[], None],
    character: str = "",
    on_event: Callable[[str, dict], None] = lambda _name, _payload: None,
):
    events = NativeClientEvents(on_event)

    async with native_agent(on_message=events.message, on_detached=events.detached) as exports:
        session = NativeClientSession(events, exports, MonsterWiki(), ItemWiki())

        try:
            on_waiting()

            if not await session.wait(
                lambda: session.ready and session.inventory_ready and bool(session.world.character.name),
                120,
            ):
                raise ConnectionError(
                    "C1 world or inventory initialization timed out. "
                    "Enter the game world and try again."
                )

            if character and session.world.character.name != character:
                raise ConnectionError(
                    f"The C1 window entered as {session.world.character.name!r}. "
                    f"Expected {character!r}."
                )

            yield session
        finally:
            await session.close()
