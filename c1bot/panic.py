"""Latched low-health escape behavior shared by farming and route operations."""

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass
from math import atan2, cos, pi, sin

from .session import GameSession, UnsupportedSessionOperation
from .world import Npc, Position, World

PANIC_STEP_MIN = 300
PANIC_STEP_MAX = 500
PANIC_ARRIVAL_TOLERANCE = 60
PANIC_MIN_PROGRESS = 25
PANIC_LEG_TIMEOUT = 3.0
PANIC_START_TIMEOUT = 1.0
PANIC_HEADING_COUNT = 24
DISCONNECT_RETRY_DELAY = 0.25


@dataclass(frozen=True, slots=True)
class PanicTrigger:
    hp: int
    max_hp: int
    threshold: float

    @property
    def percent(self) -> int:
        return round(self.threshold * 100)


def panic_trigger(world: World, threshold: float | None) -> PanicTrigger | None:
    player = world.character
    if threshold is None or player.hp <= 0 or player.max_hp <= 0:
        return None

    if player.hp < player.max_hp * threshold:
        return PanicTrigger(player.hp, player.max_hp, threshold)

    return None


def _angle_distance(left: float, right: float) -> float:
    return abs((left - right + pi) % (2 * pi) - pi)


def _fallback_heading(world: World) -> float:
    player = world.character.position
    target = world.npcs.get(world.target_id) if world.target_id is not None else None
    if target is not None and not target.dead:
        return atan2(player.y - target.position.y, player.x - target.position.x)

    return 0.0


def escape_heading(position: Position, threats: tuple[Npc, ...], fallback: float, *,
                   blocked_heading: float | None = None) -> float:
    if not threats:
        if blocked_heading is None:
            return fallback

        return fallback + pi / 3

    best_heading = fallback
    best_score: tuple[float, float, float] | None = None
    for index in range(PANIC_HEADING_COUNT):
        heading = 2 * pi * index / PANIC_HEADING_COUNT
        destination = Position(
            round(position.x + PANIC_STEP_MAX * cos(heading)),
            round(position.y + PANIC_STEP_MAX * sin(heading)),
            position.z,
        )
        minimum_distance = min(destination.distance(threat.position) for threat in threats)
        total_distance = sum(destination.distance(threat.position) for threat in threats)
        blocked_penalty = (
            -1.0 if blocked_heading is not None and _angle_distance(heading, blocked_heading) < pi / 6 else 0.0
        )
        score = blocked_penalty, minimum_distance, total_distance

        if best_score is None or score > best_score:
            best_heading = heading
            best_score = score

    return best_heading


async def _request_disconnect(session: GameSession) -> bool:
    try:
        return await session.request_disconnect()
    except UnsupportedSessionOperation:
        return False


async def disconnect_until_accepted(session: GameSession,
                                    interrupted: Callable[[], bool] = lambda: False) -> str:
    """Retry the ordinary restart request until the server accepts it."""
    while True:
        if interrupted():
            raise asyncio.CancelledError

        if await _request_disconnect(session):
            return "restart accepted"

        await session.wait(interrupted, DISCONNECT_RETRY_DELAY)


async def flee_until_disconnected(session: GameSession, *, random_source: random.Random | None = None,
                                  interrupted: Callable[[], bool] = lambda: False) -> str:
    """Keep issuing escape legs until death or an emergency restart is accepted."""
    rng = random_source or random.Random()
    world = session.world
    previous_boundary = session.movement_boundary
    heading = _fallback_heading(world)
    blocked_heading = None
    session.movement_boundary = None

    try:
        if world.sitting:
            await session.rest(False)

        await session.cancel_target(force=True)

        while world.character.hp > 0:
            if interrupted():
                raise asyncio.CancelledError

            origin = world.character.position
            threats = world.recent_attackers()
            heading = escape_heading(origin, threats, heading, blocked_heading=blocked_heading)
            distance = rng.randint(PANIC_STEP_MIN, PANIC_STEP_MAX)
            destination = Position(
                round(origin.x + distance * cos(heading)),
                round(origin.y + distance * sin(heading)),
                origin.z,
            )

            try:
                ground = await session.ground_height(destination)
            except UnsupportedSessionOperation:
                ground = None

            if ground is not None:
                destination = Position(destination.x, destination.y, ground)

            initial_movement_starts = session.movement_starts
            await session.move_to(destination)

            if await _request_disconnect(session):
                return "panic restart accepted"

            started = await session.wait(
                lambda: (
                    world.character.hp <= 0
                    or interrupted()
                    or world.character.position.distance(destination) <= PANIC_ARRIVAL_TOLERANCE
                    or session.movement_starts > initial_movement_starts
                ),
                PANIC_START_TIMEOUT,
            )

            if interrupted():
                raise asyncio.CancelledError

            if started and session.moving and world.character.hp > 0:
                await session.wait(
                    lambda: (
                        world.character.hp <= 0
                        or interrupted()
                        or world.character.position.distance(destination) <= PANIC_ARRIVAL_TOLERANCE
                        or world.character.position.distance(origin) >= distance * 0.6
                        or not session.moving
                    ),
                    PANIC_LEG_TIMEOUT - PANIC_START_TIMEOUT,
                )

            if interrupted():
                raise asyncio.CancelledError

            progress = origin.distance(world.character.position)
            blocked_heading = heading if progress < PANIC_MIN_PROGRESS else None

        await disconnect_until_accepted(session, interrupted)

        return "panic restart accepted after character died"
    finally:
        session.movement_boundary = previous_boundary
