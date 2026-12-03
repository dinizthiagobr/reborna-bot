"""A fixed polygon on one floor of the game world."""

from dataclasses import dataclass

from .world import Position

Point = tuple[int, int]
FLOOR_TOLERANCE = 500
BOUNDARY_EXIT_GRACE = 1.0


class BoundaryReached(Exception):
    pass


@dataclass(slots=True)
class BoundaryExitGuard:
    boundary: "FarmBoundary | FarmRadius | None" = None
    outside_since: float | None = None

    def reset(self) -> None:
        self.boundary = None
        self.outside_since = None

    @property
    def deadline(self) -> float | None:
        if self.outside_since is not None:
            return self.outside_since + BOUNDARY_EXIT_GRACE

        return None

    def check(self, boundary: "FarmBoundary | FarmRadius", position: Position, now: float) -> str | None:
        if self.boundary is not boundary:
            self.boundary = boundary
            self.outside_since = None

        reason = boundary.exclusion_reason(position)
        if reason is None:
            self.outside_since = None

            return None

        if isinstance(boundary, FarmRadius):
            return reason

        if self.outside_since is None:
            self.outside_since = now

            return None

        return reason if now >= self.outside_since + BOUNDARY_EXIT_GRACE else None


@dataclass(frozen=True, slots=True)
class FarmRadius:
    center: Position
    radius: int

    def contains(self, position: Position) -> bool:
        return position.distance(self.center) <= self.radius

    def exclusion_reason(self, position: Position) -> str | None:
        if not self.contains(position):
            return "character left the farming area"

        return None

    def allows(self, origin: Position, destination: Position) -> bool:
        return self.contains(origin) and self.contains(destination)

    allows_xy = allows


def _cross(a: Point, b: Point, c: Point) -> int:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _between(a: Point, b: Point, p: Point) -> bool:
    return all(min(start, end) <= value <= max(start, end) for start, end, value in zip(a, b, p))


def _intersects(a: Point, b: Point, c: Point, d: Point) -> bool:
    ac, ad = _cross(a, b, c), _cross(a, b, d)
    ca, cb = _cross(c, d, a), _cross(c, d, b)

    return (ac * ad < 0 and ca * cb < 0 or
            ac == 0 and _between(a, b, c) or ad == 0 and _between(a, b, d) or
            ca == 0 and _between(c, d, a) or cb == 0 and _between(c, d, b))


@dataclass(frozen=True, slots=True)
class FarmBoundary:
    vertices: tuple[Point, ...]
    floor: int

    def __post_init__(self) -> None:
        if not 3 <= len(self.vertices) <= 32 or len(set(self.vertices)) != len(self.vertices):
            raise ValueError("Draw an area with 3 to 32 distinct corners.")

        edges = self.edges()

        for index, (a, b) in enumerate(edges):
            if any(_intersects(a, b, c, d) for c, d in edges[index + 2:] if d != a):
                raise ValueError("The boundary crosses itself. Undo a corner and try again.")

            c = edges[(index + 1) % len(edges)][1]

            if _cross(a, b, c) == 0 and not _between(a, c, b):
                raise ValueError("The boundary doubles back. Undo a corner and try again.")

    def edges(self) -> tuple[tuple[Point, Point], ...]:
        return tuple(zip(self.vertices, self.vertices[1:] + self.vertices[:1]))

    def contains(self, position: Position) -> bool:
        """Return whether a position is on this floor and strictly inside the outline."""
        if abs(position.z - self.floor) > FLOOR_TOLERANCE:
            return False

        return self.contains_xy(position)

    def contains_xy(self, position: Position) -> bool:
        """Return whether a position is strictly inside the two-dimensional outline."""

        inside = False
        point = (position.x, position.y)

        for a, b in self.edges():
            side = _cross(a, b, point)

            if side == 0 and _between(a, b, point):
                return False

            if (a[1] > point[1]) != (b[1] > point[1]) and (side > 0) == (b[1] > a[1]):
                inside = not inside

        return inside

    def exclusion_reason(self, position: Position) -> str | None:
        if not self.contains_xy(position):
            return f"character crossed the drawn boundary at X {position.x}, Y {position.y}"

        if abs(position.z - self.floor) > FLOOR_TOLERANCE:
            return f"character left the drawn floor: current Z {position.z}, area Z {self.floor}"

        return None

    def allows(self, origin: Position, destination: Position) -> bool:
        if not self.contains(origin) or not self.contains(destination):
            return False

        return self.allows_xy(origin, destination)

    def allows_xy(self, origin: Position, destination: Position) -> bool:
        if not self.contains_xy(origin) or not self.contains_xy(destination):
            return False

        a = (origin.x, origin.y)
        b = (destination.x, destination.y)

        return not any(_intersects(a, b, c, d) for c, d in self.edges())
