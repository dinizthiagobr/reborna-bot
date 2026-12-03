"""Client-neutral game state and action contract used by the bot."""

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol, TypeVar

from .boundary import BoundaryExitGuard, BoundaryReached, FarmBoundary, FarmRadius
from .world import Position, SkillConditions, World


class UnsupportedSessionOperation(NotImplementedError):
    """A session contract method whose native client primitive is not known yet."""


@dataclass(frozen=True, slots=True)
class SocialTargetLimit:
    radius: int
    count: int
    z_tolerance: int
    npc_ids: tuple[int, ...]


class GameSession(Protocol):
    world: World
    movement_boundary: FarmBoundary | FarmRadius | None
    moving: bool
    movement_starts: int
    movement_destination: Position | None
    sampled_position: Position | None

    async def wait(self, predicate: Callable[[], bool], timeout: float) -> bool: ...
    async def observe(self, seconds: float) -> None: ...
    async def select(self, object_id: int, *, force: bool = False) -> None: ...
    async def attack(self, object_id: int, *, social_limit: SocialTargetLimit | None = None) -> int | None:
        """Return the target's local hit count at dispatch, or None if the attack was skipped."""
        ...
    async def cast_skill(self, skill_id: int, object_id: int, *, conditions: SkillConditions | None = None,
                         on_start: Callable[[], None] | None = None, social_limit: SocialTargetLimit | None = None,
                         approach_blocked: Callable[[], bool] | None = None) -> int | None:
        """Wait for the cast to resolve and return the local hit count at dispatch, if sent."""
        ...
    async def cast_buff(self, skill_id: int, *, conditions: SkillConditions | None = None) -> None: ...
    async def recover_client_actions(self, selection_failures: int) -> bool: ...
    async def pickup(self, object_id: int) -> None: ...
    async def cancel_target(self, *, force: bool = False) -> None: ...
    async def ground_height(self, point: Position) -> int | None:
        """Return the ground Z at the point's X/Y, using its Z to select the nearby floor."""
        ...
    async def request_disconnect(self) -> bool:
        """Request removal from the active world and return whether the server accepted it."""
        ...
    async def reenter_world(self, character: str = "") -> None:
        """Re-enter the last selected character after an accepted restart."""
        ...
    async def move_to(self, destination: Position) -> None: ...
    async def stop_movement(self) -> None: ...
    async def stop_farm_movement(self) -> None: ...
    async def rest(self, sitting: bool) -> None: ...


Event = TypeVar("Event")


async def wait_for_world(predicate: Callable[[], bool], timeout: float, receive: Callable[[], Awaitable[Event]],
                         apply: Callable[[Event], None], position: Callable[[], Position],
                         boundary: FarmBoundary | FarmRadius | None, guard: BoundaryExitGuard) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    while True:
        now = loop.time()

        if boundary is not None:
            if reason := guard.check(boundary, position(), now):
                raise BoundaryReached(reason)

        if predicate():
            return True

        if now >= deadline:
            return False

        wake_at = min(deadline, guard.deadline) if guard.deadline is not None else deadline

        try:
            async with asyncio.timeout_at(wake_at) as receive_timeout:
                event = await receive()
        except TimeoutError:
            if not receive_timeout.expired():
                raise

            continue

        apply(event)
