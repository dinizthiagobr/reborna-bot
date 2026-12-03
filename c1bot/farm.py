"""Farming policy over observed game state and ordinary character actions."""

import asyncio
import logging
import random
import time
from collections.abc import Collection
from collections import Counter
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from enum import Enum, auto
from math import atan2, cos, hypot, pi, sin
from typing import Callable

from .boundary import BoundaryReached, FarmBoundary, FarmRadius
from .session import GameSession, SocialTargetLimit, UnsupportedSessionOperation
from .world import CombatSkill, Drop, Npc, Position, SkillConditions, World

LOGGER = logging.getLogger(__name__)
ADENA_ITEM_ID = 57
DEFAULT_RETREAT_DISTANCE = 180
DEFAULT_MONSTER_Z_TOLERANCE = 500
DEFAULT_SOCIAL_RADIUS = 300
DEFAULT_AGGRO_RADIUS = 1000
AGGRO_PRIORITY_MARGIN = 150
TARGET_SELECTION_TIMEOUT = 3
SELECTION_FAILURE_RETRY_DELAY = 1.0
CLIENT_ACTION_STALL_SELECTION_FAILURES = 3
DEATH_CONFIRMATION_GRACE = 2
ATTACK_COOLDOWN_GRACE = 0.05
ATTACK_CONFIRMATION_TIMEOUT = 1.0
ATTACK_APPROACH_TIMEOUT = 20.0
ATTACK_APPROACH_STALL_TIMEOUT = 4.0
ATTACK_APPROACH_PROGRESS_DISTANCE = 40
ATTACK_REFRESH_INTERVAL = 10
BOW_AUTO_ATTACK_GRACE = 0.25
BOW_UNCONFIRMED_REQUEST_LIMIT = 3
SKILL_RETRY_DELAY = 1.0
FIGHT_PROGRESS_TIMEOUT = 45
TARGET_RETRY_DELAY = 15
FAILED_ATTACK_SIDE_STEP_MIN = 80
FAILED_ATTACK_SIDE_STEP_MAX = 120
HUMAN_CHECK_STOP_REASON = "human-check detected"
CLIENT_ACTION_STALL_STOP_REASON = "client stopped accepting actions"
RETREAT_START_TIMEOUT = 1.0
RETREAT_TRAVEL_TIMEOUT = 4.0
RETREAT_STOP_TIMEOUT = 0.5
RETREAT_MIN_PROGRESS = 10
RETREAT_ARRIVAL_TOLERANCE = 20
RETREAT_STEPS = (60, 120, 240)
RETREAT_RETRY_DELAY = 1.0
RETREAT_HEADING_MATCH = cos(pi / 8)
RETREAT_BOUNDARY_CLEARANCE_TOLERANCE = 20
RETREAT_BOUNDARY_PRIORITY_DISTANCE = RETREAT_STEPS[-1] + RETREAT_BOUNDARY_CLEARANCE_TOLERANCE
RECOVERY_STANCE_TIMEOUT = 3
IDLE_RECENTER_DELAY = 3.0
IDLE_RECENTER_STEP = 150
IDLE_RECENTER_DEAD_ZONE = 100
IDLE_RECENTER_TARGET_RADIUS = 75
IDLE_RECENTER_ARRIVAL_TOLERANCE = 20
IDLE_RECENTER_TRAVEL_TIMEOUT = 3.0
IDLE_RECENTER_RETRY_DELAY = 5.0


@dataclass(frozen=True, slots=True)
class FarmProfile:
    target_ids: frozenset[int]
    radius: int
    duration: float | None
    kill_limit: int | None
    rest_threshold: float
    center: Position | None = None
    boundary: FarmBoundary | None = None
    maintain_distance: bool = False
    retreat_distance: int = DEFAULT_RETREAT_DISTANCE
    mp_rest_threshold: float = 0.0
    monster_z_tolerance: int = DEFAULT_MONSTER_Z_TOLERANCE
    aggro_range: int = DEFAULT_AGGRO_RADIUS
    skill_priority: tuple[int, ...] = ()
    skill_conditions: dict[int, SkillConditions] = field(default_factory=dict)
    buff_priority: tuple[int, ...] = ()
    buff_conditions: dict[int, SkillConditions] = field(default_factory=dict)
    social_radius: int = DEFAULT_SOCIAL_RADIUS
    social_count: int = 0
    recenter_while_idle: bool = True
    panic_hp_threshold: float | None = None


@dataclass(slots=True)
class FarmReport:
    kills: int = 0
    experience: int = 0
    loot: Counter[int] = field(default_factory=Counter)
    seconds_by_phase: Counter[str] = field(default_factory=Counter)
    missed_pickups: int = 0
    elapsed: float = 0.0
    stop_reason: str = "time limit"
    _experience_start: int | None = field(default=None, repr=False)

    @contextmanager
    def phase(self, name: str):
        start = time.monotonic()

        try:
            yield
        finally:
            self.seconds_by_phase[name] += time.monotonic() - start

    def kill_rate(self, elapsed: float | None = None) -> float:
        seconds = self.elapsed if elapsed is None else elapsed

        return self.kills * 3600 / seconds if seconds > 0 else 0.0

    def observe_experience(self, total: int | None) -> None:
        if total is None:
            return

        if self._experience_start is None:
            self._experience_start = total

        self.experience = total - self._experience_start

    def experience_rate(self, elapsed: float | None = None) -> float:
        seconds = self.elapsed if elapsed is None else elapsed

        return self.experience * 3600 / seconds if seconds > 0 else 0.0

    def summary(self) -> dict:
        return {
            "stop_reason": self.stop_reason,
            "elapsed_seconds": round(self.elapsed, 2),
            "kills": self.kills,
            "kills_per_hour": round(self.kill_rate(), 1),
            "experience": self.experience,
            "experience_per_hour": round(self.experience_rate()),
            "loot_by_item_id": dict(self.loot),
            "unconfirmed_pickups": self.missed_pickups,
            "seconds_by_phase": {phase: round(seconds, 2) for phase, seconds in self.seconds_by_phase.items()},
        }


def _movement_allowed(origin: Position, destination: Position, center: Position, profile: FarmProfile) -> bool:
    if profile.boundary is not None:
        return profile.boundary.allows(origin, destination)

    return destination.distance(center) <= profile.radius


@contextmanager
def _permit_defensive_boundary_exit(session: GameSession):
    boundary = session.movement_boundary
    boundary_exit = getattr(session, "boundary_exit", None)
    if boundary is None:
        yield

        return

    session.movement_boundary = None
    if boundary_exit is not None:
        boundary_exit.reset()

    try:
        yield
    finally:
        if boundary.contains(session.world.character.position):
            session.movement_boundary = boundary

        if boundary_exit is not None:
            boundary_exit.reset()


def _monster_in_farm_area(player: Position, monster: Position, center: Position, profile: FarmProfile) -> bool:
    if abs(monster.z - player.z) > profile.monster_z_tolerance:
        return False

    if profile.boundary is not None:
        return profile.boundary.allows_xy(player, monster)

    return monster.distance(center) <= profile.radius


def _social_name_edges(name: str) -> tuple[str, str]:
    words = name.casefold().split()

    return (words[0], words[-1]) if words else ("", "")


def _same_social_name_group(left: str, right: str) -> bool:
    left_first, left_last = _social_name_edges(left)
    right_first, right_last = _social_name_edges(right)

    return bool(left_first and right_first
                and (left_first == right_first or left_last == right_last))


def _reaches_social_limit(target: Npc, social_mobs: tuple[Npc, ...], profile: FarmProfile) -> bool:
    if not target.name.strip():
        return False

    count = 0
    for mob in social_mobs:
        if (mob.object_id != target.object_id
                and abs(mob.position.z - target.position.z) <= profile.monster_z_tolerance
                and mob.position.distance(target.position) <= profile.social_radius
                and _same_social_name_group(target.name, mob.name)):
            count += 1
            if count >= profile.social_count:
                return True

    return False


def _known_social_mobs(world: World) -> tuple[Npc, ...]:
    return tuple(npc for npc in world.npcs.values()
                 if npc.attackable and not npc.dead and npc.behavior is not None and npc.behavior.social is True)


def _aggro_safety_radius(profile: FarmProfile) -> int:
    return profile.aggro_range + AGGRO_PRIORITY_MARGIN


def _is_imminent_aggressor(world: World, npc: Npc, profile: FarmProfile) -> bool:
    behavior = npc.behavior
    if behavior is None or behavior.aggro is not True:
        return False

    player = world.character.position

    return (abs(npc.position.z - player.z) <= profile.monster_z_tolerance
            and player.distance(npc.position) <= _aggro_safety_radius(profile))


def _route_intersects_aggressor(origin: Position, destination: Position, npc: Npc,
                                profile: FarmProfile) -> bool:
    behavior = npc.behavior
    if behavior is None or behavior.aggro is not True:
        return False

    lowest = min(origin.z, destination.z) - profile.monster_z_tolerance
    highest = max(origin.z, destination.z) + profile.monster_z_tolerance
    if not lowest <= npc.position.z <= highest:
        return False

    dx, dy = destination.x - origin.x, destination.y - origin.y
    length_squared = dx * dx + dy * dy
    radius = _aggro_safety_radius(profile)
    if length_squared == 0:
        return origin.distance(npc.position) <= radius

    x, y = npc.position.x - origin.x, npc.position.y - origin.y
    fraction = max(0.0, min(1.0, (x * dx + y * dy) / length_squared))
    nearest_x = origin.x + dx * fraction
    nearest_y = origin.y + dy * fraction

    return hypot(npc.position.x - nearest_x, npc.position.y - nearest_y) <= radius


def _nearest_approach_aggressor(world: World, target: Npc, center: Position,
                                profile: FarmProfile) -> Npc | None:
    recent_attackers = {npc.object_id for npc in world.recent_attackers()}
    player = world.character.position
    target_distance = player.distance(target.position)
    candidates = (
        npc for npc in world.npcs.values()
        if npc.object_id != target.object_id
        and npc.attackable
        and not npc.dead
        and (npc.object_id in recent_attackers
             or (_is_imminent_aggressor(world, npc, profile)
                 and player.distance(npc.position) < target_distance))
        and not world.should_yield_target(npc.object_id)
        and _monster_in_farm_area(world.character.position, npc.position, center, profile)
    )

    return min(candidates, key=lambda npc: player.distance(npc.position), default=None)


def _pick_target(world: World, center: Position, profile: FarmProfile, blocked_at: dict[int, float],
                 target_ids: frozenset[int], *, attackers_only: bool = False,
                 unavailable_until: dict[int, float] | None = None,
                 allow_outside_attackers: bool = False) -> Npc | None:
    if not target_ids:
        return None

    now = time.monotonic()
    current = world.character.position
    attackers = world.recent_attackers()
    recent_attackers = {npc.object_id for npc in attackers}
    candidates = attackers if attackers_only else world.npcs.values()
    unavailable = unavailable_until or {}

    def can_retry(npc: Npc) -> bool:
        blocked_since = blocked_at.get(npc.object_id, float("-inf"))

        # An attack after we abandoned this target can justify an immediate retry.
        return (unavailable.get(npc.object_id, float("-inf")) <= now
                and (blocked_since + TARGET_RETRY_DELAY <= now
                     or world.incoming_attacks.get(npc.object_id, float("-inf")) > blocked_since))

    eligible = tuple(
        npc for npc in candidates
        if npc.attackable
        and not npc.dead
        and (npc.object_id in recent_attackers or npc.display_id in target_ids
             or _is_imminent_aggressor(world, npc, profile))
        and not world.should_yield_target(npc.object_id)
        and can_retry(npc)
        and (allow_outside_attackers and npc.object_id in recent_attackers
             or _monster_in_farm_area(current, npc.position, center, profile))
    )

    def priority(npc: Npc) -> tuple[int, float]:
        if npc.object_id in recent_attackers:
            tier = 0
        elif _is_imminent_aggressor(world, npc, profile):
            tier = 1
        else:
            tier = 2

        return tier, current.distance(npc.position)

    if profile.social_count <= 0 or attackers_only:
        ordered = sorted(eligible, key=priority)
    else:
        social_mobs = _known_social_mobs(world)
        ordered = sorted(eligible, key=priority)
        ordered = [
            npc for npc in ordered
            if (npc.object_id in recent_attackers or _is_imminent_aggressor(world, npc, profile)
                or not _reaches_social_limit(npc, social_mobs, profile))
        ]

    target = next(iter(ordered), None)

    if target is None or priority(target)[0] < 2:
        return target

    def route_is_safe(candidate: Npc) -> bool:
        distance = current.distance(candidate.position)

        return not any(
            npc.object_id != candidate.object_id
            and npc.attackable
            and not npc.dead
            and current.distance(npc.position) < distance
            and _monster_in_farm_area(current, npc.position, center, profile)
            and _route_intersects_aggressor(current, candidate.position, npc, profile)
            for npc in world.npcs.values()
        )

    return next((candidate for candidate in ordered if route_is_safe(candidate)), target)


async def _wait_for_target(session: GameSession, available: Callable[[], bool]) -> None:
    while not await session.wait(available, 0.5):
        pass


def _idle_recenter_destination(origin: Position, center: Position, profile: FarmProfile) -> Position | None:
    distance = origin.distance(center)
    if distance <= IDLE_RECENTER_DEAD_ZONE:
        return None

    radius = random.uniform(0, IDLE_RECENTER_TARGET_RADIUS)
    angle = random.uniform(-pi, pi)
    destination = Position(
        round(center.x + radius * cos(angle)),
        round(center.y + radius * sin(angle)),
        origin.z,
    )
    if not _movement_allowed(origin, destination, center, profile):
        destination = Position(center.x, center.y, origin.z)

    return destination if _movement_allowed(origin, destination, center, profile) else None


async def _recenter_idle(session: GameSession, center: Position, profile: FarmProfile,
                         interrupted: Callable[[], bool]) -> bool:
    world = session.world
    origin = world.character.position
    destination = _idle_recenter_destination(origin, center, profile)
    if destination is None:
        return False

    ground_z = await session.ground_height(destination)
    if interrupted():
        return False

    if ground_z is not None:
        destination = Position(destination.x, destination.y, ground_z)

    if not _movement_allowed(world.character.position, destination, center, profile):
        return False

    if any(
        npc.attackable
        and not npc.dead
        and _route_intersects_aggressor(world.character.position, destination, npc, profile)
        for npc in world.npcs.values()
    ):
        LOGGER.info("Recentering held because the route crosses an aggressive mob's safety range.")

        return False

    movement_starts = session.movement_starts
    progress_origin = world.character.position

    def arrived() -> bool:
        return world.character.position.distance(destination) <= IDLE_RECENTER_ARRIVAL_TOLERANCE

    def movement_ended() -> bool:
        return session.movement_starts != movement_starts and not session.moving

    def progressed() -> bool:
        return world.character.position.distance(progress_origin) >= RETREAT_MIN_PROGRESS

    LOGGER.info("Recentering continuously toward the farming anchor at %s.", destination.coordinates())
    await session.move_to(destination)
    stalled = False
    while not interrupted() and not arrived() and not movement_ended():
        updated = await session.wait(
            lambda: interrupted() or arrived() or movement_ended() or progressed(),
            IDLE_RECENTER_TRAVEL_TIMEOUT,
        )
        if not updated:
            stalled = True
            break

        progress_origin = world.character.position

    if interrupted() or stalled or (session.moving and not arrived()):
        await session.stop_movement()
        await session.wait(lambda: not session.moving, RETREAT_STOP_TIMEOUT)

    return arrived()


async def _return_to_farm_area(session: GameSession, center: Position, area: FarmBoundary | FarmRadius,
                               interrupted: Callable[[], bool]) -> bool:
    world = session.world
    player = world.character
    LOGGER.info("Returning to the farming area after combat.")

    while not area.contains(player.position):
        if interrupted():
            return False

        origin = player.position
        distance = origin.distance(center)
        fraction = min(1.0, IDLE_RECENTER_STEP / distance) if distance else 1.0
        destination = Position(
            round(origin.x + (center.x - origin.x) * fraction),
            round(origin.y + (center.y - origin.y) * fraction),
            origin.z,
        )
        ground_z = await session.ground_height(destination)
        if interrupted():
            return False

        if ground_z is not None:
            destination = Position(destination.x, destination.y, ground_z)

        movement_starts = session.movement_starts

        def moved() -> bool:
            return player.position.distance(origin) >= RETREAT_MIN_PROGRESS

        def movement_ended() -> bool:
            return session.movement_starts != movement_starts and not session.moving

        await session.move_to(destination)
        updated = await session.wait(
            lambda: interrupted() or area.contains(player.position) or moved() or movement_ended(),
            IDLE_RECENTER_TRAVEL_TIMEOUT,
        )
        if interrupted():
            if session.moving:
                await session.stop_movement()
                await session.wait(lambda: not session.moving, RETREAT_STOP_TIMEOUT)

            return False

        if not updated or not moved() and not area.contains(player.position):
            if session.moving:
                await session.stop_movement()
                await session.wait(lambda: not session.moving, RETREAT_STOP_TIMEOUT)

            return False

    LOGGER.info("Returned to the farming area at %s.", player.position.coordinates())

    return True


async def _side_step_after_failed_attack(session: GameSession, target: Npc, center: Position,
                                         profile: FarmProfile) -> bool:
    world = session.world
    origin = world.character.position
    current = world.npcs.get(target.object_id)
    enemy = current.position if current is not None else target.position
    heading = atan2(enemy.y - origin.y, enemy.x - origin.x)
    distance = random.randint(FAILED_ATTACK_SIDE_STEP_MIN, FAILED_ATTACK_SIDE_STEP_MAX)
    first_side = random.choice((-1, 1))

    def interrupted() -> bool:
        return world.character.hp <= 0 or world.human_check_pending

    for side in (first_side, -first_side):
        angle = heading + side * pi / 2
        destination = Position(
            origin.x + round(distance * cos(angle)),
            origin.y + round(distance * sin(angle)),
            origin.z,
        )
        if not _movement_allowed(origin, destination, center, profile):
            continue

        ground_z = await session.ground_height(destination)
        if interrupted():
            return False

        if ground_z is not None:
            destination = Position(destination.x, destination.y, ground_z)

        if not _movement_allowed(origin, destination, center, profile):
            continue

        def route_is_clear(waypoint: Position) -> bool:
            return _movement_allowed(origin, waypoint, center, profile)

        LOGGER.info("Side-stepping %d units after an unconfirmed attack.", distance)

        return await _retreat(session, destination, interrupted, route_is_clear)

    LOGGER.info("Skipped the failed-attack side step because both directions leave the farming area.")

    return False


def _retreat_threats(world: World, target: Npc, aggro_range: int | None = None) -> tuple[tuple[Position, int], ...]:
    threats = []
    for mob in world.npcs.values():
        behavior = mob.behavior
        if mob.object_id == target.object_id or not mob.attackable or mob.dead or behavior is None:
            continue

        radius = 0
        if behavior.aggro is True:
            radius = aggro_range if aggro_range is not None else behavior.aggro_range or DEFAULT_AGGRO_RADIUS

        if behavior.social is True and _same_social_name_group(target.name, mob.name):
            radius = max(radius, behavior.social_range or DEFAULT_SOCIAL_RADIUS)

        if radius > 0:
            threats.append((mob.position, radius))

    return tuple(threats)


def _retreat_route_is_clear(origin: Position, destination: Position, threats: tuple[tuple[Position, int], ...],
                           z_tolerance: int) -> bool:
    dx, dy = destination.x - origin.x, destination.y - origin.y
    length_squared = dx * dx + dy * dy
    lowest = min(origin.z, destination.z) - z_tolerance
    highest = max(origin.z, destination.z) + z_tolerance
    for mob, radius in threats:
        if not lowest <= mob.z <= highest:
            continue

        x, y = mob.x - origin.x, mob.y - origin.y
        projection = x * dx + y * dy
        # A retreat can leave a range it already overlaps if it always moves farther from that mob.
        if projection <= 0:
            continue

        fraction = min(1, projection / length_squared)
        if (x - dx * fraction) ** 2 + (y - dy * fraction) ** 2 <= radius * radius:
            return False

    return True


def _distance_to_segment(position: Position, start: tuple[int, int], end: tuple[int, int]) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_squared = dx * dx + dy * dy
    if length_squared == 0:
        return hypot(position.x - start[0], position.y - start[1])

    fraction = max(0.0, min(1.0, ((position.x - start[0]) * dx + (position.y - start[1]) * dy)
                            / length_squared))
    closest_x = start[0] + fraction * dx
    closest_y = start[1] + fraction * dy

    return hypot(position.x - closest_x, position.y - closest_y)


def _farm_area_clearance(position: Position, center: Position, profile: FarmProfile) -> float:
    if profile.boundary is not None:
        return min(_distance_to_segment(position, start, end) for start, end in profile.boundary.edges())

    return profile.radius - position.distance(center)


def _retreat_destination(origin: Position, enemy: Position, center: Position, profile: FarmProfile,
                         *, threats: tuple[tuple[Position, int], ...] = (),
                         failed_headings: tuple[float, ...] = (), force: bool = False) -> Position | None:
    distance = origin.distance(enemy)

    if ((distance > profile.retreat_distance and not force)
            or not _movement_allowed(origin, origin, center, profile)
            or not _monster_in_farm_area(origin, enemy, center, profile)):
        return None

    away = atan2(origin.y - enemy.y, origin.x - enemy.x)
    offsets = (0, 1, -1, 2, -2) if distance else (0, 1, -1, 2, -2, 3, -3, 4)
    headings = tuple(away + offset * pi / 4 for offset in offsets)
    candidates: list[tuple[Position, float, float]] = []
    current_clearance = _farm_area_clearance(origin, center, profile)

    for step in RETREAT_STEPS:
        for angle in headings:
            if any(cos(angle - failed) >= RETREAT_HEADING_MATCH for failed in failed_headings):
                continue

            destination = Position(origin.x + round(step * cos(angle)), origin.y + round(step * sin(angle)), origin.z)
            separation = destination.distance(enemy)

            if (separation >= distance
                    and _movement_allowed(origin, destination, center, profile)
                    and _retreat_route_is_clear(origin, destination, threats, profile.monster_z_tolerance)):
                clearance = _farm_area_clearance(destination, center, profile)
                candidates.append((destination, separation, clearance))

    if not candidates:
        return None

    boundary_preserving = (
        [
            candidate for candidate in candidates
            if candidate[2] + RETREAT_BOUNDARY_CLEARANCE_TOLERANCE >= current_clearance
        ]
        if current_clearance <= RETREAT_BOUNDARY_PRIORITY_DISTANCE else []
    )
    prioritize_clearance = bool(boundary_preserving)
    if boundary_preserving:
        candidates = boundary_preserving
    else:
        candidates = [candidate for candidate in candidates if candidate[1] >= distance + 40]

    if not candidates:
        return None

    desired = profile.retreat_distance + 40
    safe = [candidate for candidate in candidates if candidate[1] >= desired]

    if safe:
        if prioritize_clearance:
            return max(safe, key=lambda candidate: (candidate[2], -(candidate[1] - desired)))[0]

        return min(safe, key=lambda candidate: candidate[1] - desired)[0]

    if prioritize_clearance:
        return max(candidates, key=lambda candidate: (candidate[2], candidate[1]))[0]

    return max(candidates, key=lambda candidate: candidate[1])[0]


async def _retreat(session: GameSession, destination: Position, interrupted: Callable[[], bool],
                   route_is_clear: Callable[[Position], bool]) -> bool:
    world = session.world
    player = world.character
    starting_distance = player.position.distance(destination)
    movement_starts = session.movement_starts

    def moved_toward_destination() -> bool:
        return starting_distance - player.position.distance(destination) >= RETREAT_MIN_PROGRESS

    def arrived() -> bool:
        return player.position.distance(destination) <= RETREAT_ARRIVAL_TOLERANCE

    def unsafe_route() -> bool:
        waypoint = session.movement_destination if session.movement_starts != movement_starts else None

        return not route_is_clear(waypoint or destination)

    def started_or_interrupted() -> bool:
        return interrupted() or moved_toward_destination() or unsafe_route()

    await session.move_to(destination)
    if not await session.wait(started_or_interrupted, RETREAT_START_TIMEOUT):
        cooldown_remaining = world.attack_ready_at - asyncio.get_running_loop().time()

        if cooldown_remaining > 0:
            await session.wait(started_or_interrupted, min(cooldown_remaining, RETREAT_TRAVEL_TIMEOUT))

    if interrupted():
        return False

    started = moved_toward_destination()
    if started and not unsafe_route():
        await session.wait(
            lambda: (interrupted() or arrived() or unsafe_route()
                     or (session.movement_starts != movement_starts and not session.moving)),
            RETREAT_TRAVEL_TIMEOUT,
        )

    if interrupted():
        return False

    unsafe = unsafe_route()
    if unsafe:
        LOGGER.info("Retreat stopped to avoid a nearby mob's range.")

    if unsafe or (started and not arrived() and session.moving):
        await session.stop_movement()
        await session.wait(lambda: interrupted() or not session.moving, RETREAT_STOP_TIMEOUT)

    return not unsafe and started and moved_toward_destination()


async def _retreat_after_selection_failure(session: GameSession, target: Npc, center: Position,
                                           profile: FarmProfile) -> bool:
    world = session.world
    current = world.npcs.get(target.object_id)
    if current is None or current.dead:
        return False

    origin = world.character.position
    threats = _retreat_threats(world, current, _aggro_safety_radius(profile))
    destination = _retreat_destination(origin, current.position, center, profile, threats=threats, force=True)
    if destination is None:
        LOGGER.info("Could not find a defensive move after selection failed for NPC %d.", target.object_id)

        return False

    def interrupted() -> bool:
        latest = world.npcs.get(target.object_id)

        return (world.character.hp <= 0 or world.human_check_pending
                or latest is None or latest.dead)

    def route_is_clear(waypoint: Position) -> bool:
        latest = world.npcs.get(target.object_id)
        if latest is None or latest.dead:
            return False

        latest_threats = _retreat_threats(world, latest, _aggro_safety_radius(profile))

        return (_movement_allowed(world.character.position, waypoint, center, profile)
                and _retreat_route_is_clear(world.character.position, waypoint, latest_threats,
                                            profile.monster_z_tolerance))

    ground_z = await session.ground_height(destination)
    if interrupted():
        return False

    if ground_z is not None:
        destination = Position(destination.x, destination.y, ground_z)

    if not route_is_clear(destination):
        LOGGER.info("Defensive move after selection failure was no longer safe for NPC %d.", target.object_id)

        return False

    LOGGER.info("Moving defensively after target selection failed for NPC %d.", target.object_id)

    with _permit_defensive_boundary_exit(session):
        return await _retreat(session, destination, interrupted, route_is_clear)


class FightOutcome(Enum):
    KILLED = auto()
    ENDED = auto()
    FAILED = auto()
    SELECTION_FAILED = auto()
    YIELDED = auto()


@dataclass(slots=True)
class _AttackApproach:
    deadline: float
    stall_deadline: float | None = None
    movement_starts: int = 0
    position: Position | None = None
    progress: float = 0
    retried: bool = False

    def record_request(self, session: GameSession, now: float) -> None:
        if self.stall_deadline is None:
            self.movement_starts = session.movement_starts
        else:
            self.retried = True

        self.position = session.sampled_position or session.world.character.position
        self.progress = 0
        self.stall_deadline = now + ATTACK_APPROACH_STALL_TIMEOUT

    def observe(self, session: GameSession, now: float) -> None:
        waypoint = session.movement_destination
        position = session.sampled_position
        if self.stall_deadline is None or position is None or position == self.position:
            return

        if self.position is not None and waypoint is not None and session.movement_starts != self.movement_starts:
            # Use pawn samples so repeated server waypoints cannot extend the approach by themselves.
            advance = self.position.distance(waypoint) - position.distance(waypoint)
            self.progress = max(0, self.progress + advance)
            if self.progress >= ATTACK_APPROACH_PROGRESS_DISTANCE:
                self.progress = 0
                self.stall_deadline = now + ATTACK_APPROACH_STALL_TIMEOUT

        self.position = position


def _choose_skill(world: World, profile: FarmProfile, distance: float, now: float,
                  cooldown_ends: float) -> tuple[CombatSkill | None, float]:
    next_skill_at = float("inf")
    skills = world.combat_skills or {}

    for skill_id in profile.skill_priority:
        skill = skills.get(skill_id)
        if (skill is None or (skill.mp_cost is not None and skill.mp_cost > world.character.mp)
                or (skill.cast_range is not None and skill.cast_range < distance)):
            continue

        conditions = profile.skill_conditions.get(skill_id)
        if conditions is not None and not conditions.allows(world.target_health, world.character):
            continue

        ready_at = max(world.skill_ready_at.get(skill_id, 0.0), cooldown_ends)
        if ready_at <= now:
            return skill, ready_at

        next_skill_at = min(next_skill_at, ready_at)

    return None, next_skill_at


async def _fight(session: GameSession, target: Npc, report: FarmReport, center: Position,
                 profile: FarmProfile) -> FightOutcome:
    approach_timeout = asyncio.timeout(ATTACK_APPROACH_TIMEOUT)
    try:
        async with approach_timeout:
            return await _fight_target(session, target, report, center, profile, approach_timeout)
    except TimeoutError:
        if not approach_timeout.expired():
            raise

    LOGGER.info("NPC %d exceeded the attack approach limit.", target.object_id)

    return FightOutcome.FAILED


async def _fight_target(session: GameSession, target: Npc, report: FarmReport, center: Position,
                        profile: FarmProfile, approach_timeout: asyncio.Timeout) -> FightOutcome:
    world = session.world
    loop = asyncio.get_running_loop()
    approach = _AttackApproach(loop.time() + ATTACK_APPROACH_TIMEOUT)
    object_id = target.object_id
    initial_deaths = world.deaths.get(object_id, 0)
    initial_other_hits = world.other_hits.get(object_id, 0)
    observed_attempts = world.attack_attempts.get(object_id, 0)
    observed_bow_attack = None
    observed_hits = world.attacks.get(object_id, 0)
    hits_before_damage = None

    def died() -> bool:
        return world.deaths.get(object_id, 0) > initial_deaths

    def combat_has_started() -> bool:
        bow_attack = world.bow_attack

        return (world.attack_attempts.get(object_id, 0) != observed_attempts
                or world.attacks.get(object_id, 0) > observed_hits
                or (bow_attack is not None and bow_attack is not observed_bow_attack
                    and bow_attack.target_id == object_id and not bow_attack.canceled))

    def approach_aggressor() -> Npc | None:
        if approach is None or combat_has_started():
            return None

        if any(attacker.object_id == object_id for attacker in world.recent_attackers()):
            return None

        return _nearest_approach_aggressor(world, target, center, profile)

    def approach_blocked() -> bool:
        if profile.social_count <= 0 or approach is None or combat_has_started():
            return False

        current = world.npcs.get(object_id)

        return (current is not None and not current.dead
                and all(attacker.object_id != object_id for attacker in world.recent_attackers())
                and not _is_imminent_aggressor(world, current, profile)
                and _reaches_social_limit(current, _known_social_mobs(world), profile))

    def social_attack_options() -> dict[str, SocialTargetLimit]:
        if profile.social_count <= 0 or approach is None:
            return {}

        current = world.npcs[object_id]
        if (_is_imminent_aggressor(world, current, profile)
                or any(attacker.object_id == object_id for attacker in world.recent_attackers())):
            return {}

        if not current.name.strip():
            return {}

        npc_ids = {
            npc.display_id
            for npc in _known_social_mobs(world)
            if _same_social_name_group(current.name, npc.name)
        }
        if not npc_ids:
            return {}

        return {"social_limit": SocialTargetLimit(profile.social_radius, profile.social_count,
                                                  profile.monster_z_tolerance, tuple(sorted(npc_ids)))}

    def finished() -> bool:
        current = world.npcs.get(object_id)

        return (died() or world.character.hp <= 0 or current is None or current.display_id != target.display_id
                or world.should_yield_target(object_id)
                or (not _monster_in_farm_area(world.character.position, current.position, center, profile)
                    and session.movement_boundary is not None)
                or approach_aggressor() is not None
                or approach_blocked())

    def interrupted() -> bool:
        return finished() or world.target_id != object_id

    def selection_done() -> bool:
        return world.target_id == object_id or finished()

    def retreat_route_is_clear(destination: Position) -> bool:
        threats = _retreat_threats(world, world.npcs[object_id], _aggro_safety_radius(profile))

        return _retreat_route_is_clear(world.character.position, destination, threats, profile.monster_z_tolerance)

    with report.phase("approach"):
        await session.select(object_id)
        if not await session.wait(selection_done, TARGET_SELECTION_TIMEOUT):
            await session.select(object_id)
            if not await session.wait(selection_done, TARGET_SELECTION_TIMEOUT):
                LOGGER.info("C1 did not confirm target selection for NPC %d after a retry.", object_id)

                return FightOutcome.SELECTION_FAILED

    target_health = world.target_health
    target_is_recent_attacker = any(npc.object_id == object_id for npc in world.recent_attackers())
    if (not finished() and target_health is not None and target_health[0] < target_health[1]
            and observed_attempts == 0 and observed_hits == 0 and not target_is_recent_attacker):
        world.mark_target_contested(object_id)
        LOGGER.info("Yielding NPC %d because it was already damaged at %d/%d HP.", object_id, *target_health)

        return FightOutcome.YIELDED

    next_attack_at = loop.time()
    progress_deadline = next_attack_at + FIGHT_PROGRESS_TIMEOUT
    bow_retry_at = None
    unconfirmed_bow_requests = 0
    bow_target_reset = False
    closest = world.character.position.distance(target.position)
    retreated_since_attack = False
    next_retreat_at = 0.0
    failed_retreat_origin = world.character.position
    failed_retreat_headings: tuple[float, ...] = ()
    holding_for_threats = False
    attack_required = True

    def confirm_combat() -> None:
        nonlocal approach, progress_deadline
        approach_timeout.reschedule(None)
        approach = None
        progress_deadline = loop.time() + FIGHT_PROGRESS_TIMEOUT

    while not finished():
        if world.npcs[object_id].dead:
            await session.wait(finished, DEATH_CONFIRMATION_GRACE)
            break

        if world.target_id != object_id:
            with report.phase("combat"):
                await session.wait(selection_done, DEATH_CONFIRMATION_GRACE)

                if finished():
                    break

                if world.target_id != object_id:
                    await session.select(object_id)
                    await session.wait(selection_done, TARGET_SELECTION_TIMEOUT)

            if finished():
                break

            if world.target_id != object_id:
                LOGGER.info("NPC %d remained unselected after a combat retry.", object_id)

                return FightOutcome.SELECTION_FAILED

            next_attack_at = loop.time()
            bow_retry_at = None
            observed_attempts = world.attack_attempts.get(object_id, 0)
            attack_required = True

        now = loop.time()
        position = world.character.position
        target_position = world.npcs[object_id].position
        distance = position.distance(target_position)
        hits = world.attacks.get(object_id, 0)
        attempts = world.attack_attempts.get(object_id, 0)
        bow_attack = world.bow_attack

        if approach is not None:
            if combat_has_started():
                confirm_combat()
                closest = distance
            else:
                approach.observe(session, now)
                if now >= approach.deadline:
                    LOGGER.info("NPC %d exceeded the attack approach limit.", object_id)
                    break

                if approach.retried and approach.stall_deadline is not None and now >= approach.stall_deadline:
                    LOGGER.info("Approach to NPC %d stalled after retrying the attack.", object_id)
                    break

        approaching = approach is None and closest - distance >= 40
        if hits > observed_hits or approaching:
            if hits > observed_hits:
                bow_target_reset = False

            progress_deadline = now + FIGHT_PROGRESS_TIMEOUT
            observed_hits = hits
            closest = min(closest, distance)

        if approach is None and now >= progress_deadline:
            LOGGER.info("NPC %d did not take damage or get closer before the combat deadline.", object_id)
            break

        if attempts != observed_attempts:
            observed_attempts = attempts
            unconfirmed_bow_requests = 0

            if not attack_required:
                if not world.ranged_weapon:
                    next_attack_at = max(now, world.attack_ready_at) + ATTACK_REFRESH_INTERVAL

                retreated_since_attack = False
        elif approaching and next_attack_at > now:
            next_attack_at = max(next_attack_at, now + ATTACK_CONFIRMATION_TIMEOUT)

        # Consecutive bow gauges can describe the same target while starting distinct shots.
        if bow_attack is not observed_bow_attack:
            observed_bow_attack = bow_attack
            if bow_attack is None or bow_attack.target_id != object_id:
                bow_retry_at = None
            elif bow_attack.canceled:
                bow_retry_at = now
            else:
                bow_retry_at = world.attack_ready_at + BOW_AUTO_ATTACK_GRACE
                unconfirmed_bow_requests = 0
                bow_target_reset = False
                attack_required = False
                retreated_since_attack = False

        if distance > profile.retreat_distance:
            retreated_since_attack = False
            next_retreat_at = 0.0
            failed_retreat_headings = ()
            holding_for_threats = False

        if failed_retreat_headings and position.distance(failed_retreat_origin) >= RETREAT_STEPS[0]:
            failed_retreat_headings = ()

        destination = None
        if (profile.maintain_distance and distance <= profile.retreat_distance
                and not retreated_since_attack and now >= next_retreat_at):
            threats = _retreat_threats(world, world.npcs[object_id], _aggro_safety_radius(profile))
            destination = _retreat_destination(position, target_position, center, profile,
                                               threats=threats, failed_headings=failed_retreat_headings)

            if (destination is None and threats and not holding_for_threats
                    and _retreat_destination(position, target_position, center, profile,
                                             failed_headings=failed_retreat_headings) is not None):
                LOGGER.info("Holding position to avoid nearby aggressive or same-group social mobs.")
                holding_for_threats = True

            if destination is None and failed_retreat_headings:
                failed_retreat_headings = ()
                next_retreat_at = now + RETREAT_RETRY_DELAY

        if destination is not None:
            holding_for_threats = False
            with report.phase("retreat"):
                ground_z = await session.ground_height(destination)
                if interrupted():
                    continue

                if ground_z is not None:
                    destination = Position(destination.x, destination.y, ground_z)

                within_area = _movement_allowed(world.character.position, destination, center, profile)
                allowed = within_area and retreat_route_is_clear(destination)
                moved = False
                if allowed:
                    LOGGER.info("Maintaining distance from NPC %d at %.0f units.", object_id, distance)
                    with _permit_defensive_boundary_exit(session):
                        moved = await _retreat(session, destination, interrupted, retreat_route_is_clear)
                elif not within_area:
                    LOGGER.info("Retreat skipped because resolved destination %s is outside the farm area.",
                                destination.coordinates())
                else:
                    LOGGER.info("Retreat skipped to avoid a nearby mob's range.")

            if interrupted():
                continue

            if moved:
                retreated_since_attack = True
                failed_retreat_headings = ()
                next_retreat_at = 0.0
                unconfirmed_bow_requests = 0
                observed_attempts = world.attack_attempts.get(object_id, 0)
                observed_bow_attack = world.bow_attack
                bow_retry_at = None
                next_attack_at = loop.time()
                attack_required = True
            else:
                if not failed_retreat_headings:
                    failed_retreat_origin = position

                heading = atan2(destination.y - position.y, destination.x - position.x)
                failed_retreat_headings += (heading,)
                next_retreat_at = (world.attack_ready_at + ATTACK_COOLDOWN_GRACE if world.attack_ready_at > now
                                   else loop.time() + RETREAT_RETRY_DELAY)
                if allowed:
                    LOGGER.info("Retreat ended early. Will try another direction when available.")

            continue

        cooldown_ends = world.attack_ready_at + ATTACK_COOLDOWN_GRACE
        attack_at = max(bow_retry_at if bow_retry_at is not None else next_attack_at, cooldown_ends)
        if approach is not None and approach.stall_deadline is not None:
            if approach.retried:
                attack_at = float("inf")
            elif not attack_required:
                attack_at = max(cooldown_ends, approach.stall_deadline)

        skill, skill_at = _choose_skill(world, profile, distance, now, cooldown_ends)

        if skill is not None:
            previous_ready_at = world.skill_ready_at.get(skill.skill_id)
            conditions = profile.skill_conditions.get(skill.skill_id)
            skill_approach_options = ({"approach_blocked": approach_blocked}
                                      if approach is not None and profile.social_count > 0 else {})

            with report.phase("combat"):
                dispatch_hits = await session.cast_skill(skill.skill_id, object_id, conditions=conditions,
                                                         on_start=confirm_combat if approach is not None else None,
                                                         **social_attack_options(), **skill_approach_options)

            if world.skill_ready_at.get(skill.skill_id) == previous_ready_at:
                world.skill_ready_at[skill.skill_id] = loop.time() + SKILL_RETRY_DELAY

            if dispatch_hits is not None:
                if hits_before_damage is None:
                    hits_before_damage = dispatch_hits

                attack_required = True
                bow_retry_at = None
                next_attack_at = loop.time()

            continue

        if now >= attack_at:
            if approach is None and world.ranged_weapon and unconfirmed_bow_requests >= BOW_UNCONFIRMED_REQUEST_LIMIT:
                if bow_target_reset:
                    LOGGER.info("Bow attacks on NPC %d remained unconfirmed after reselecting it.", object_id)
                    break

                LOGGER.info("Reselecting NPC %d after %d unconfirmed bow attacks.", object_id, unconfirmed_bow_requests)
                bow_target_reset = True
                unconfirmed_bow_requests = 0
                with report.phase("combat"):
                    await session.select(object_id, force=True)

                continue

            if approach is not None:
                approach.record_request(session, now)

            with report.phase("approach" if approach is not None else "combat"):
                dispatch_hits = await session.attack(object_id, **social_attack_options())

            if hits_before_damage is None:
                hits_before_damage = dispatch_hits

            if approach is None and world.ranged_weapon and dispatch_hits is not None:
                unconfirmed_bow_requests += 1

            attack_required = False
            bow_retry_at = None
            next_attack_at = loop.time() + ATTACK_CONFIRMATION_TIMEOUT
            continue

        attack_cycle = world.attack_cycle
        skill_cycle = world.skill_cycle
        mp = world.character.mp
        max_mp = world.character.max_mp
        target_health = world.target_health
        sampled_position = session.sampled_position
        waypoint = session.movement_destination
        if approach is None:
            wake_at = min(attack_at, skill_at, progress_deadline)
        else:
            wake_at = min(attack_at, skill_at, approach.deadline)
            if approach.retried and approach.stall_deadline is not None:
                wake_at = min(wake_at, approach.stall_deadline)

        if now < next_retreat_at:
            wake_at = min(wake_at, next_retreat_at)

        with report.phase("approach" if approach is not None else "combat"):
            await session.wait(
                lambda: (
                    interrupted()
                    or world.npcs[object_id].dead
                    or world.character.position != position
                    or (approach is not None and (session.sampled_position != sampled_position
                                                  or session.movement_destination != waypoint))
                    or world.npcs[object_id].position != target_position
                    or world.attack_attempts.get(object_id, 0) != observed_attempts
                    or world.attack_cycle != attack_cycle
                    or world.bow_attack is not observed_bow_attack
                    or (bool(profile.skill_priority) and (
                        world.skill_cycle != skill_cycle or world.character.mp != mp or world.character.max_mp != max_mp
                        or (bool(profile.skill_conditions) and world.target_health != target_health)
                    ))
                ),
                wake_at - now,
            )

    if died():
        if (hits_before_damage is not None and world.attacks.get(object_id, 0) > hits_before_damage
                and world.other_hits.get(object_id, 0) == initial_other_hits):
            return FightOutcome.KILLED

        LOGGER.info("NPC %d died without an uncontested local hit.", object_id)
    elif world.should_yield_target(object_id):
        LOGGER.info("Yielding NPC %d because another player is attacking it.", object_id)

        return FightOutcome.YIELDED
    elif aggressor := approach_aggressor():
        LOGGER.info("Abandoning approach to NPC %d for imminent aggressor NPC %d.", object_id,
                    aggressor.object_id)

        return FightOutcome.ENDED
    elif approach_blocked():
        LOGGER.info("Skipping NPC %d because nearby social mobs reached the configured limit.", object_id)

        return FightOutcome.ENDED

    return FightOutcome.ENDED if finished() else FightOutcome.FAILED


async def _loot(session: GameSession, target: Npc, report: FarmReport, area: FarmBoundary | FarmRadius) -> None:
    await _loot_sources(session, (target.object_id,), report, area)


def _pickup_route_aggressor(world: World, destination: Position, profile: FarmProfile) -> Npc | None:
    origin = world.character.position
    candidates = (
        npc for npc in world.npcs.values()
        if npc.attackable
        and not npc.dead
        and _route_intersects_aggressor(origin, destination, npc, profile)
    )

    return min(candidates, key=lambda npc: origin.distance(npc.position), default=None)


async def _loot_sources(session: GameSession, source_ids: Collection[int], report: FarmReport,
                        area: FarmBoundary | FarmRadius, *,
                        profile: FarmProfile | None = None,
                        interrupted: Callable[[], bool] = lambda: False) -> bool:
    world = session.world

    with report.phase("loot"):
        if interrupted():
            return False

        await session.observe(0.75)
        if interrupted():
            return False

        remaining = {
            drop.object_id: drop for drop in world.drops.values()
            if drop.source_id in source_ids
        }

        while remaining:
            if world.character.hp <= 0 or interrupted():
                return False

            routes = {
                drop.object_id: (
                    _pickup_route_aggressor(world, drop.position, profile)
                    if profile is not None
                    and drop.object_id not in world.pickups
                    and drop.object_id in world.drops
                    else None
                )
                for drop in remaining.values()
            }
            safe = [drop for drop in remaining.values() if routes[drop.object_id] is None]
            if not safe:
                for drop in remaining.values():
                    blocker = routes[drop.object_id]
                    if blocker is not None:
                        LOGGER.info(
                            "Skipped item %d because its pickup route enters the safety range of NPC %d (%d).",
                            drop.item_id,
                            blocker.display_id,
                            blocker.object_id,
                        )

                break

            drop = min(safe, key=lambda current: world.character.position.distance(current.position))
            remaining.pop(drop.object_id)

            if drop.object_id not in world.pickups:
                if drop.object_id not in world.drops:
                    continue

                if not area.allows_xy(world.character.position, drop.position):
                    LOGGER.info("Skipped item %d outside the reachable farm area.", drop.item_id)
                    continue

            if not await _pick_up(session, drop, report, interrupted=interrupted):
                return False

    return not interrupted()


async def _pick_up(session: GameSession, drop: Drop, report: FarmReport, *,
                   interrupted: Callable[[], bool] = lambda: False) -> bool:
    world = session.world
    object_id = drop.object_id

    def received_or_interrupted() -> bool:
        return object_id in world.pickups or world.character.hp <= 0 or interrupted()

    for attempt in range(2):
        if received_or_interrupted():
            break

        await session.pickup(object_id)
        await session.wait(lambda: received_or_interrupted() or object_id not in world.drops, 5)

        if received_or_interrupted():
            break

        if object_id not in world.drops:
            await session.wait(received_or_interrupted, 3)
            break

        if attempt == 0:
            LOGGER.info("Retrying pickup of item %d.", drop.item_id)

    if object_id not in world.pickups and (world.character.hp <= 0 or interrupted()):
        return False

    if object_id not in world.pickups:
        report.missed_pickups += 1
        LOGGER.warning("Pickup of item %d was unconfirmed (no player pickup event for drop %d).",
                       drop.item_id, object_id)
    else:
        if drop.item_id != ADENA_ITEM_ID:
            report.loot[drop.item_id] += drop.count

        LOGGER.info("Confirmed pickup of item %d x%d.", drop.item_id, drop.count)

    world.pickups.discard(object_id)

    return True


def _resource_fraction(current: int, maximum: int) -> float:
    return current / maximum if maximum > 0 else 1.0


async def _recover(session: GameSession, report: FarmReport, *, hp_goal: float, mp_goal: float) -> bool:
    world = session.world

    def shortfall() -> float:
        player = world.character
        hp_missing = max(0.0, hp_goal - _resource_fraction(player.hp, player.max_hp))
        mp_missing = max(0.0, mp_goal - _resource_fraction(player.mp, player.max_mp))

        return hp_missing + mp_missing

    def interrupted() -> bool:
        return world.character.hp <= 0 or world.human_check_pending or bool(world.recent_attackers())

    with report.phase("recovery"):
        if not interrupted():
            player = world.character
            LOGGER.info("Resting at %d/%d HP and %d/%d MP.", player.hp, player.max_hp, player.mp, player.max_mp)

        # The first request can arrive during the last attack's recovery time.
        for _ in range(2):
            if world.sitting or interrupted() or shortfall() == 0:
                break

            await session.rest(True)
            # An attack can arrive before the in-flight sit request is acknowledged.
            await session.wait(lambda: world.sitting or world.character.hp <= 0, RECOVERY_STANCE_TIMEOUT)

        remaining = shortfall()

        # Large MP pools can take more than 90 seconds to refill. Time out only if recovery stalls.
        while remaining and world.sitting and not interrupted():
            if not await session.wait(lambda: interrupted() or not world.sitting or shortfall() < remaining, 90):
                break

            remaining = shortfall()

        if world.character.hp <= 0:
            return False

        interrupted_by_attacker = bool(world.recent_attackers())

        if interrupted_by_attacker:
            LOGGER.info("Ending recovery because a monster is attacking.")

        if world.sitting:
            await session.rest(False)
            await session.wait(lambda: not world.sitting or world.character.hp <= 0, RECOVERY_STANCE_TIMEOUT)

    return (world.character.hp > 0 and not world.sitting
            and (world.human_check_pending or interrupted_by_attacker
                 or shortfall() == 0 or bool(world.recent_attackers())))


async def farm(session: GameSession, profile: FarmProfile, *, report: FarmReport | None = None,
               selected_targets: Callable[[], frozenset[int]] | None = None,
               allow_initial_recenter: bool = False) -> FarmReport:
    world = session.world
    center = profile.center or world.character.position
    area = profile.boundary or FarmRadius(center, profile.radius)
    started_inside = area.contains(world.character.position)
    report = report if report is not None else FarmReport()
    started = time.monotonic()
    blocked_at: dict[int, float] = {}
    selection_unavailable_until: dict[int, float] = {}
    failures = 0
    selection_failures = 0
    attempted_buffs: set[int] = set()
    pending_loot_sources: set[int] = set()
    human_check_announced = False
    next_idle_recenter_at: float | None = None
    loop = asyncio.get_running_loop()

    def choose_target(*, attackers_only: bool = False, allow_outside_attackers: bool = False) -> Npc | None:
        target_ids = selected_targets() if selected_targets is not None else profile.target_ids

        return _pick_target(
            world,
            center,
            profile,
            blocked_at,
            target_ids,
            attackers_only=attackers_only,
            unavailable_until=selection_unavailable_until,
            allow_outside_attackers=allow_outside_attackers,
        )

    def low_resources() -> tuple[bool, bool]:
        player = world.character

        return (
            _resource_fraction(player.hp, player.max_hp) < profile.rest_threshold,
            _resource_fraction(player.mp, player.max_mp) < profile.mp_rest_threshold,
        )

    def ready_buff() -> CombatSkill | None:
        attempted_buffs.difference_update(world.active_buffs)
        now = loop.time()

        for skill_id in profile.buff_priority:
            skill = (world.combat_skills or {}).get(skill_id)
            if (skill is None or skill_id in attempted_buffs or skill_id in world.active_buffs
                    or world.skill_ready_at.get(skill_id, 0.0) > now
                    or (skill.mp_cost is not None and skill.mp_cost > world.character.mp)):
                continue

            conditions = profile.buff_conditions.get(skill_id)
            if conditions is None or conditions.allows(None, world.character):
                return skill

        return None

    def safe_to_buff() -> bool:
        return not world.sitting and not world.combat_busy and not world.recent_attackers()

    previous_area = session.movement_boundary
    session.movement_boundary = area
    boundary_exit = getattr(session, "boundary_exit", None)

    if boundary_exit is not None:
        boundary_exit.reset()

    try:
        if not started_inside and not allow_initial_recenter:
            raise BoundaryReached(area.exclusion_reason(world.character.position))

        LOGGER.info("Rest thresholds are %.0f%% HP and %.0f%% MP.",
                    profile.rest_threshold * 100, profile.mp_rest_threshold * 100)
        LOGGER.info("Aggro range is %d units with a %d-unit anticipation margin.",
                    profile.aggro_range, AGGRO_PRIORITY_MARGIN)
        if profile.social_count > 0:
            LOGGER.info("Skipping targets with at least %d social mobs from the same name group within %d units.",
                        profile.social_count, profile.social_radius)

        async with asyncio.timeout(profile.duration):
            while True:
                player = world.character

                if player.hp <= 0:
                    report.stop_reason = "character died"
                    break

                kill_limit_reached = profile.kill_limit is not None and report.kills >= profile.kill_limit

                # Check the current position before a phase that might dispatch without waiting.
                await session.wait(lambda: True, 0)
                low_hp, low_mp = low_resources()
                needs_recovery = low_hp or low_mp
                human_check = world.human_check_pending
                if human_check and not human_check_announced:
                    LOGGER.warning("Human check detected; finishing defensive combat before disconnecting.")
                    human_check_announced = True

                outside_area = not area.contains(player.position)
                if outside_area:
                    session.movement_boundary = None
                    if boundary_exit is not None:
                        boundary_exit.reset()

                target = choose_target(
                    attackers_only=human_check or kill_limit_reached or outside_area,
                    allow_outside_attackers=outside_area,
                )
                if human_check and target is None:
                    report.stop_reason = HUMAN_CHECK_STOP_REASON
                    break

                under_attack = bool(world.recent_attackers())
                if outside_area and needs_recovery and not under_attack:
                    hp_goal = 0.9 if low_hp or world.sitting else profile.rest_threshold
                    mp_goal = 0.9 if low_mp else profile.mp_rest_threshold

                    if not await _recover(session, report, hp_goal=hp_goal, mp_goal=mp_goal):
                        report.stop_reason = "character died" if world.character.hp <= 0 else "recovery failed"
                        break

                    continue

                if outside_area and target is None:
                    def return_interrupted() -> bool:
                        return (world.character.hp <= 0 or world.human_check_pending
                                or bool(world.recent_attackers()))

                    with report.phase("recenter"):
                        returned = await _return_to_farm_area(session, center, area, return_interrupted)

                    if returned:
                        session.movement_boundary = area
                        if boundary_exit is not None:
                            boundary_exit.reset()
                    elif not return_interrupted():
                        await session.wait(return_interrupted, IDLE_RECENTER_RETRY_DELAY)

                    next_idle_recenter_at = None

                    continue

                if kill_limit_reached and target is None and not under_attack and not pending_loot_sources:
                    report.stop_reason = "kill limit"
                    break

                defending = target is not None and target.object_id in world.incoming_attacks
                if target is not None or world.sitting or needs_recovery:
                    next_idle_recenter_at = None

                imminent_threat = target is not None and _is_imminent_aggressor(world, target, profile)
                if (pending_loot_sources and not under_attack and not imminent_threat
                        and not human_check and not world.sitting):
                    LOGGER.info("Collecting queued drops from %d defeated monster(s).", len(pending_loot_sources))

                    def loot_interrupted() -> bool:
                        return (world.character.hp <= 0 or world.human_check_pending
                                or bool(world.recent_attackers()))

                    completed = await _loot_sources(
                        session,
                        pending_loot_sources,
                        report,
                        area,
                        profile=profile,
                        interrupted=loot_interrupted,
                    )
                    if completed:
                        pending_loot_sources.clear()
                    else:
                        await session.stop_farm_movement()

                    continue

                if world.sitting or (needs_recovery and not under_attack):
                    hp_goal = 0.9 if low_hp or world.sitting else profile.rest_threshold
                    mp_goal = 0.9 if low_mp else profile.mp_rest_threshold

                    if not await _recover(session, report, hp_goal=hp_goal, mp_goal=mp_goal):
                        report.stop_reason = "character died" if world.character.hp <= 0 else "recovery failed"
                        break

                    continue

                if needs_recovery and not defending:
                    LOGGER.info("Holding off on rest while a monster is attacking.")

                    with report.phase("search"):
                        await _wait_for_target(session, lambda: world.character.hp <= 0 or world.sitting
                                               or not any(low_resources()) or not world.recent_attackers()
                                               or world.human_check_pending
                                               or choose_target(attackers_only=True) is not None)

                    continue

                if profile.buff_priority and safe_to_buff() and (buff := ready_buff()) is not None:
                    next_idle_recenter_at = None
                    LOGGER.info("Trying self-buff %s.", buff.name)
                    with report.phase("buff"):
                        await session.cast_buff(buff.skill_id, conditions=profile.buff_conditions.get(buff.skill_id))

                    if not world.recent_attackers():
                        attempted_buffs.add(buff.skill_id)

                    continue

                if target is None:
                    LOGGER.info("Waiting for an eligible mob in the farming area.")

                    if next_idle_recenter_at is None:
                        next_idle_recenter_at = loop.time() + IDLE_RECENTER_DELAY

                    def idle_recenter_interrupted() -> bool:
                        return (world.character.hp <= 0 or world.sitting or world.combat_busy
                                or any(low_resources()) or bool(world.recent_attackers())
                                or world.human_check_pending or choose_target() is not None
                                or (bool(profile.buff_priority) and safe_to_buff() and ready_buff() is not None))

                    def idle_recenter_due() -> bool:
                        return (profile.recenter_while_idle and not idle_recenter_interrupted()
                                and world.character.position.distance(center) > IDLE_RECENTER_DEAD_ZONE
                                and loop.time() >= next_idle_recenter_at)

                    with report.phase("search"):
                        await _wait_for_target(session, lambda: world.character.hp <= 0 or world.sitting
                                               or any(low_resources()) or choose_target() is not None
                                               or world.human_check_pending
                                               or (bool(pending_loot_sources) and not world.recent_attackers())
                                               or idle_recenter_due()
                                               or (bool(profile.buff_priority) and safe_to_buff() and ready_buff() is not None))

                    if idle_recenter_due():
                        with report.phase("recenter"):
                            await _recenter_idle(session, center, profile, idle_recenter_interrupted)

                        next_idle_recenter_at = loop.time() + IDLE_RECENTER_RETRY_DELAY

                    continue

                if defending:
                    reason = " · recent attacker"
                elif _is_imminent_aggressor(world, target, profile):
                    reason = " · imminent aggressor"
                else:
                    reason = ""

                LOGGER.info("Engaging NPC %d (%d) at %.0f units%s.", target.display_id, target.object_id,
                            player.position.distance(target.position), reason)
                outcome = await _fight(session, target, report, center, profile)

                if outcome is not FightOutcome.KILLED and world.character.hp <= 0:
                    report.stop_reason = "character died"
                    break

                if outcome is FightOutcome.SELECTION_FAILED:
                    selection_failures += 1
                    attacker = any(npc.object_id == target.object_id for npc in world.recent_attackers())
                    if attacker:
                        with report.phase("retreat"):
                            await _retreat_after_selection_failure(session, target, center, profile)

                    if selection_failures >= CLIENT_ACTION_STALL_SELECTION_FAILURES:
                        LOGGER.warning(
                            "Refreshing the client input context after %d consecutive selection failures.",
                            selection_failures,
                        )
                        with report.phase("client recovery"):
                            recovered = await session.recover_client_actions(selection_failures)

                        if recovered:
                            LOGGER.info("Client action recovery succeeded; resuming farming.")
                            selection_failures = 0
                            selection_unavailable_until.clear()

                            continue

                        report.stop_reason = CLIENT_ACTION_STALL_STOP_REASON
                        break

                    if attacker:
                        selection_unavailable_until[target.object_id] = (
                            time.monotonic() + SELECTION_FAILURE_RETRY_DELAY
                        )
                        await session.wait(
                            lambda: world.character.hp <= 0 or world.human_check_pending,
                            SELECTION_FAILURE_RETRY_DELAY,
                        )
                    else:
                        selection_unavailable_until[target.object_id] = time.monotonic() + TARGET_RETRY_DELAY

                    continue

                selection_failures = 0
                attempted_buffs.clear()

                if outcome is not FightOutcome.KILLED:
                    if outcome is FightOutcome.YIELDED:
                        await session.cancel_target()

                        if session.moving:
                            await session.stop_farm_movement()

                        continue

                    blocked_at[target.object_id] = time.monotonic()

                    await session.stop_farm_movement()

                    if outcome is FightOutcome.ENDED:
                        continue

                    await _side_step_after_failed_attack(session, target, center, profile)

                    failures += 1
                    LOGGER.warning("Fight with target %d was unconfirmed.", target.object_id)

                    if failures >= 3:
                        report.stop_reason = "three consecutive unconfirmed fights"
                        break

                    continue

                failures = 0
                report.kills += 1
                pending_loot_sources.add(target.object_id)
                LOGGER.info("Kill %d confirmed.", report.kills)

                if (profile.buff_priority and world.combat_busy and world.target_id == target.object_id
                        and not world.recent_attackers() and ready_buff() is not None):
                    await session.cancel_target()
                    await session.wait(lambda: not world.combat_busy or bool(world.recent_attackers()), 1.0)
    except TimeoutError:
        report.stop_reason = "time limit"
    except asyncio.CancelledError:
        report.stop_reason = "stopped by operator"
    except BoundaryReached as error:
        report.stop_reason = str(error)
    except OSError as error:
        report.stop_reason = f"connection ended: {error}"
    finally:
        session.movement_boundary = previous_area

        if boundary_exit is not None:
            boundary_exit.reset()

        if ((started_inside or allow_initial_recenter) and world.character.hp > 0
                and (profile.boundary is not None or report.stop_reason != "kill limit")):
            with suppress(OSError, UnsupportedSessionOperation):
                await session.stop_farm_movement()

        report.elapsed = time.monotonic() - started

    return report
