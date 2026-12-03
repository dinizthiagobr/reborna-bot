"""Record observed walking routes and replay them through C1's short moves."""

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum, auto
from math import ceil, dist, hypot
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable, Sequence

from .session import GameSession, UnsupportedSessionOperation
from .world import Position

PATHS_DIRECTORY = Path(__file__).resolve().parents[1] / ".l2c1" / "paths"
SAMPLE_DISTANCE = 8
MAX_LEG_DISTANCE = 400
TURN_TOLERANCE = 12
JOIN_DISTANCE = 1_200
JOIN_ATTEMPTS = 3
ARRIVAL_DISTANCE = 16
ARRIVAL_HEIGHT = 60
WAYPOINT_LOOKAHEAD_DISTANCE = 75
LEG_STALL_TIMEOUT = 4
LEG_TIMEOUT = 20


class _WalkResult(Enum):
    ARRIVED = auto()
    NO_MOVEMENT = auto()
    STALLED = auto()


@dataclass(frozen=True, slots=True)
class SavedRoute:
    points: tuple[Position, ...]
    manually_created: bool = False
    calibrated: bool = True
    calibration_index: int = 0


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    message: str
    points: tuple[Position, ...] = ()
    failed_waypoint: int | None = None
    complete: bool = False


def load_routes(directory: Path = PATHS_DIRECTORY) -> dict[str, SavedRoute]:
    routes = {}
    names = set()
    for path in sorted(directory.glob("*.json")):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        if not isinstance(saved, dict):
            continue

        name, points = saved.get("name"), saved.get("points")
        manually_created = saved.get("manually_created", False)
        calibrated = saved.get("calibrated", True)
        calibration_index = saved.get("calibration_index", 0)
        if not (isinstance(name, str) and name.strip() and isinstance(points, list) and len(points) >= 2
                and all(isinstance(point, list) and len(point) == 3 and all(type(axis) is int for axis in point)
                        for point in points)
                and type(manually_created) is bool and type(calibrated) is bool
                and type(calibration_index) is int and 0 <= calibration_index <= len(points)):
            continue

        label = name
        number = 2
        while label.casefold() in names:
            label = f"{name} ({number})"
            number += 1

        names.add(label.casefold())
        routes[label] = SavedRoute(
            tuple(Position(*point) for point in points),
            manually_created,
            calibrated,
            calibration_index,
        )

    return routes


def load_paths(directory: Path = PATHS_DIRECTORY) -> dict[str, tuple[Position, ...]]:
    return {name: route.points for name, route in load_routes(directory).items()}


def save_path(name: str, points: tuple[Position, ...], directory: Path = PATHS_DIRECTORY, *,
              manually_created: bool = False, calibrated: bool = True, calibration_index: int = 0) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    pending = None
    destination = None

    for path in directory.glob("*.json"):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        if isinstance(saved, dict) and saved.get("name") == name:
            destination = path
            break

    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False) as stream:
            pending = Path(stream.name)
            json.dump({
                "name": name,
                "points": [point.coordinates() for point in points],
                "manually_created": manually_created,
                "calibrated": calibrated,
                "calibration_index": calibration_index,
            }, stream)

        pending.replace(destination or pending.with_suffix(".json"))
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def waypoint_distance(a: Position, b: Position) -> float:
    return dist(a.coordinates(), b.coordinates())


def _sharp_turn(previous: Position, corner: Position, following: Position) -> bool:
    incoming_x, incoming_y = corner.x - previous.x, corner.y - previous.y
    outgoing_x, outgoing_y = following.x - corner.x, following.y - corner.y
    incoming_length = hypot(incoming_x, incoming_y)
    outgoing_length = hypot(outgoing_x, outgoing_y)

    return (min(incoming_length, outgoing_length) >= SAMPLE_DISTANCE / 2
            and incoming_x * outgoing_x + incoming_y * outgoing_y < incoming_length * outgoing_length / 2)


def _waypoint_arrival_distance(points: Sequence[Position], index: int) -> int:
    if not 0 < index < len(points) - 1:
        return ARRIVAL_DISTANCE

    previous, point, following = points[index - 1:index + 2]
    if (_sharp_turn(previous, point, following)
            or abs(previous.z - point.z) > ARRIVAL_HEIGHT
            or abs(following.z - point.z) > ARRIVAL_HEIGHT):
        return ARRIVAL_DISTANCE

    shortest_leg = min(waypoint_distance(previous, point), waypoint_distance(point, following))

    return round(max(ARRIVAL_DISTANCE, min(WAYPOINT_LOOKAHEAD_DISTANCE, shortest_leg / 2)))


def _can_join_samples(samples: Sequence[Position], start: int, end: int) -> bool:
    origin = samples[start].coordinates()
    direction = tuple(b - a for a, b in zip(origin, samples[end].coordinates()))
    length_squared = sum(axis * axis for axis in direction)
    if not 0 < length_squared <= MAX_LEG_DISTANCE**2:
        return False

    previous = 0.0
    for point in samples[start + 1:end]:
        offset = tuple(axis - first for axis, first in zip(point.coordinates(), origin))
        fraction = sum(a * b for a, b in zip(offset, direction)) / length_squared
        if not previous <= fraction <= 1 or dist(offset, tuple(axis * fraction for axis in direction)) > TURN_TOLERANCE:
            return False

        previous = fraction

    return True


def simplify_path(samples: Sequence[Position]) -> tuple[Position, ...]:
    if not samples:
        return ()

    waypoints = [samples[0]]
    start = 0

    while start < len(samples) - 1:
        end = start + 1
        while (end + 1 < len(samples) and not _sharp_turn(samples[end - 1], samples[end], samples[end + 1])
               and _can_join_samples(samples, start, end + 1)):
            end += 1

        waypoints.append(samples[end])
        start = end

    return tuple(waypoints)


def _pre_route(origin: Position, destination: Position) -> tuple[Position, ...]:
    distance = waypoint_distance(origin, destination)
    if distance <= JOIN_DISTANCE:
        return (destination,)

    legs = ceil(distance / MAX_LEG_DISTANCE)

    return tuple(Position(
        round(origin.x + (destination.x - origin.x) * step / legs),
        round(origin.y + (destination.y - origin.y) * step / legs),
        round(origin.z + (destination.z - origin.z) * step / legs),
    ) for step in range(1, legs + 1))


def _stop_reason(session: GameSession) -> str | None:
    world = session.world
    if world.character.hp <= 0:
        return "character died"

    if world.sitting:
        return "character is sitting"

    if world.human_check_pending:
        return "human-check detected"

    return None


async def _walk_to(session: GameSession, point: Position, *, arrival_distance: int = ARRIVAL_DISTANCE,
                   calibrate_height: bool = False) -> _WalkResult:
    player = session.world.character
    sent_move = False
    made_progress = False

    def arrived() -> bool:
        return (player.position.distance(point) <= arrival_distance
                and (calibrate_height or abs(player.position.z - point.z) <= ARRIVAL_HEIGHT))

    try:
        async with asyncio.timeout(LEG_TIMEOUT):
            if arrived():
                return _WalkResult.ARRIVED

            if _stop_reason(session) is not None:
                return _WalkResult.NO_MOVEMENT

            height = await session.ground_height(point)
            if _stop_reason(session) is not None:
                return _WalkResult.NO_MOVEMENT

            destination = point
            if height is not None and (calibrate_height or abs(height - point.z) <= ARRIVAL_HEIGHT):
                destination = Position(point.x, point.y, height)

            sent_move = True
            await session.move_to(destination)

            while not arrived() and _stop_reason(session) is None:
                previous = player.position
                updated = await session.wait(lambda: arrived() or _stop_reason(session) is not None
                                             or waypoint_distance(player.position, previous) >= SAMPLE_DISTANCE,
                                             LEG_STALL_TIMEOUT)
                made_progress |= waypoint_distance(player.position, previous) >= SAMPLE_DISTANCE
                if not updated:
                    break

            if arrived() and _stop_reason(session) is None:
                return _WalkResult.ARRIVED
    except TimeoutError:
        pass
    finally:
        if sent_move and (not arrived() or _stop_reason(session) is not None):
            with suppress(OSError, TimeoutError, UnsupportedSessionOperation):
                async with asyncio.timeout(1):
                    await session.stop_movement()
                    await session.wait(lambda: not session.moving, 0.5)

    return _WalkResult.STALLED if made_progress else _WalkResult.NO_MOVEMENT


def _calibration_legs(origin: Position, destination: Position) -> tuple[Position, ...]:
    distance = hypot(destination.x - origin.x, destination.y - origin.y)
    count = max(1, ceil(distance / MAX_LEG_DISTANCE))

    return tuple(Position(
        round(origin.x + (destination.x - origin.x) * step / count),
        round(origin.y + (destination.y - origin.y) * step / count),
        origin.z,
    ) for step in range(1, count + 1))


def _expand_calibration_path(points: tuple[Position, ...], calibration_index: int) -> tuple[tuple[Position, ...], int]:
    expanded: list[Position] = []
    expanded_index = 0
    for index, point in enumerate(points):
        if index == 0:
            expanded.append(point)
        else:
            legs = _calibration_legs(points[index - 1], point)
            expanded.extend((*legs[:-1], point))

        if index < calibration_index:
            expanded_index = len(expanded)

    return tuple(expanded), expanded_index


async def calibrate_path(session: GameSession, points: tuple[Position, ...], *, calibration_index: int = 0,
                         progress: Callable[[tuple[Position, ...], int], None] = lambda _points, _index: None,
                         ) -> CalibrationResult:
    if len(points) < 2:
        return CalibrationResult("a route needs at least two waypoints")

    if (reason := _stop_reason(session)) is not None:
        return CalibrationResult(reason)

    player = session.world.character
    expanded, calibration_index = _expand_calibration_path(points, calibration_index)
    calibrated = list(expanded)
    progress(expanded, calibration_index)
    for index in range(calibration_index, len(calibrated)):
        waypoint = calibrated[index]
        legs = _calibration_legs(player.position, waypoint) if index == calibration_index else (waypoint,)
        for leg in legs:
            candidate = Position(leg.x, leg.y, player.position.z)
            result = await _walk_to(session, candidate, calibrate_height=True)
            if result is not _WalkResult.ARRIVED:
                if (reason := _stop_reason(session)) is not None:
                    return CalibrationResult(reason)

                failure = "C1 reported no movement toward" if result is _WalkResult.NO_MOVEMENT else "stalled at"

                return CalibrationResult(
                    f"{failure} calibration waypoint {index + 1} of {len(calibrated)}",
                    failed_waypoint=index,
                )

        calibrated[index] = Position(waypoint.x, waypoint.y, player.position.z)
        progress(tuple(calibrated), index + 1)

    return CalibrationResult("destination reached; route calibrated", tuple(calibrated), complete=True)


async def replay_path(session: GameSession, points: tuple[Position, ...], *,
                      z_tolerance: int, joined: Callable[[int], None],
                      approaching: Callable[[int, int, int], None] = lambda _index, _legs, _distance: None) -> str:
    if (reason := _stop_reason(session)) is not None:
        return reason

    player = session.world.character
    origin = player.position
    same_floor = sorted((i for i, point in enumerate(points) if abs(origin.z - point.z) <= z_tolerance),
                        key=lambda i: waypoint_distance(origin, points[i]))

    if not same_floor:
        return f"no waypoint within the configured Z tolerance ({z_tolerance:,})"

    made_progress = False
    index = same_floor[0]
    distance = round(waypoint_distance(origin, points[index]))
    if distance > JOIN_DISTANCE:
        pre_route = _pre_route(origin, points[index])
        approaching(index, len(pre_route), distance)
        for leg_number, point in enumerate(pre_route, 1):
            result = await _walk_to(session, point)
            if result is _WalkResult.ARRIVED:
                continue

            if (reason := _stop_reason(session)) is not None:
                return reason

            failure = "C1 reported no movement toward" if result is _WalkResult.NO_MOVEMENT else "stalled at"

            return f"{failure} pre-route leg {leg_number} of {len(pre_route)}"
    else:
        nearby = (i for i in same_floor if waypoint_distance(origin, points[i]) <= JOIN_DISTANCE)
        for index in tuple(nearby)[:JOIN_ATTEMPTS]:
            result = await _walk_to(session, points[index])
            if result is _WalkResult.ARRIVED:
                break

            if (reason := _stop_reason(session)) is not None:
                return reason

            made_progress |= result is _WalkResult.STALLED
        else:
            return ("could not reach a nearby waypoint" if made_progress
                    else "C1 reported no movement toward nearby waypoints")

    joined(index)
    for next_index in range(index + 1, len(points)):
        arrival_distance = _waypoint_arrival_distance(points, next_index)
        result = await _walk_to(session, points[next_index], arrival_distance=arrival_distance)
        if result is not _WalkResult.ARRIVED:
            waypoint = f"waypoint {next_index + 1} of {len(points)}"
            failure = "C1 reported no movement toward" if result is _WalkResult.NO_MOVEMENT else "stalled at"

            return _stop_reason(session) or f"{failure} {waypoint}"

    return "destination reached"
