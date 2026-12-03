"""An editable map of observed Chronicle 1 world coordinates."""

import json
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk
from typing import Callable, Sequence

from .boundary import FarmBoundary
from .farm import DEFAULT_MONSTER_Z_TOLERANCE
from .world import Position
from .world_map import load_world_map, render_world_map

AREA_PATH = Path(__file__).resolve().parents[1] / ".l2c1" / "bot-area.json"
MAP_BACKGROUND = "#111821"
GRID = "#25313e"
MAP_LABEL = "#a5b3c6"
PLAYER = "#72bdff"
PLAYER_OUTSIDE = "#ffaaa3"
HOSTILE = "#efa994"
ATTACKER = "#ff6f75"
OUTLINE = "#69e3b9"
ROUTE = "#f5c979"
LOCAL_SCALE = 0.25
MIN_SCALE = 0.00025
MAX_SCALE = 2.0
ZOOM_STEP = 1.4
CORNER_HIT_RADIUS = 8
WAYPOINT_HIT_RADIUS = 8


@dataclass(slots=True)
class _CornerDrag:
    index: int
    offset_x: float
    offset_y: float
    point: tuple[int, int]


@dataclass(slots=True)
class _WaypointDrag:
    index: int
    offset_x: float
    offset_y: float
    point: Position


class AreaMap(ttk.Frame):
    def __init__(self, parent: ttk.Frame, changed: Callable[[], None] = lambda: None, *,
                 route_only: bool = False,
                 path_changed: Callable[[tuple[Position, ...], int | None], None] = lambda _points, _index: None) -> None:
        super().__init__(parent, style="Panel.TFrame", padding=12)
        self.changed = changed
        self.path_changed = path_changed
        self.route_only = route_only
        self.boundary: FarmBoundary | None = None
        self.corners: list[tuple[int, int]] = []
        self.corner_drag: _CornerDrag | None = None
        self.drawing_floor = 0
        self.position: Position | None = None
        self.mobs: tuple[Position, ...] = ()
        self.attackers: tuple[Position, ...] = ()
        self.path: Sequence[Position] = ()
        self.path_editing = False
        self.path_drag: _WaypointDrag | None = None
        self.selected_waypoint: int | None = None
        self.monster_z_tolerance = DEFAULT_MONSTER_Z_TOLERANCE
        self.center: tuple[float, float] | None = None
        self.scale = LOCAL_SCALE
        self.locked = False
        self.message = tk.StringVar()
        self.world_map = load_world_map()
        self.show_world_map = self.world_map is not None
        self.world_viewport = None
        self.world_image = None

        toolbar = self.toolbar = ttk.Frame(self, style="Panel.TFrame")
        toolbar.pack(fill="x", pady=(0, 8))
        self.center_button = ttk.Button(toolbar, text="Center view", command=self.center_view, style="MapToolbar.TButton")
        self.center_button.pack(side="left")
        if not route_only:
            self.add_character_point_button = ttk.Button(toolbar, text="Add point at character", command=self._add_corner,
                                                         style="MapToolbar.TButton")
            self.add_character_point_button.pack(side="left", padx=(5, 0))
            self.clear_button = ttk.Button(toolbar, text="Clear", command=self._clear, style="MapToolbar.TButton")
            self.clear_button.pack(side="right")
            self.undo_button = ttk.Button(toolbar, text="Undo", command=self._undo, style="MapToolbar.TButton")
            self.undo_button.pack(side="right", padx=5)
            self.close_button = ttk.Button(toolbar, text="Close area", command=self._close_area, style="MapToolbar.TButton")
            self.close_button.pack(side="right")

        self.canvas = tk.Canvas(self, background=MAP_BACKGROUND, width=1, height=1, highlightthickness=0,
                                cursor="arrow" if route_only else "crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._draw)
        self.canvas.bind("<Map>", self._draw)
        if not route_only:
            self.canvas.bind("<ButtonPress-1>", self._press_map)
            self.canvas.bind("<B1-Motion>", self._drag_corner)
            self.canvas.bind("<ButtonRelease-1>", self._release_corner)
        else:
            self.canvas.bind("<ButtonPress-1>", self._press_path)
            self.canvas.bind("<B1-Motion>", self._drag_path)
            self.canvas.bind("<ButtonRelease-1>", self._release_path)

        self.canvas.bind("<ButtonPress-3>", self._begin_pan)
        self.canvas.bind("<B3-Motion>", self._pan)
        self._pan_from = (0, 0)
        zoom_controls = ttk.Frame(self.canvas, style="Panel.TFrame")
        zoom_controls.place(relx=0, rely=1, x=8, y=-8, anchor="sw")
        self.zoom_out_button = ttk.Button(zoom_controls, text="−", width=3, command=lambda: self._zoom(1 / ZOOM_STEP))
        self.zoom_out_button.pack(side="left")
        self.zoom_in_button = ttk.Button(zoom_controls, text="+", width=3, command=lambda: self._zoom(ZOOM_STEP))
        self.zoom_in_button.pack(side="left", padx=2)
        world_button_text = "Local view" if self.show_world_map else "World view"
        self.world_button = ttk.Button(zoom_controls, text=world_button_text, command=self._toggle_world_view)
        self.world_button.pack(side="left")

        self.wheel_binding = self.winfo_toplevel().bind("<MouseWheel>", self._wheel_zoom, add="+")

        caption = ttk.Frame(self, style="Panel.TFrame")
        caption.pack(fill="x", pady=(7, 0))
        self.coordinates = tk.StringVar(value="")
        ttk.Label(caption, textvariable=self.coordinates, style="Muted.TLabel").pack(side="right", padx=(8, 0))
        ttk.Label(caption, textvariable=self.message, style="Muted.TLabel", wraplength=315).pack(side="left")
        if not route_only:
            self._load()

        self._buttons()

    def destroy(self) -> None:
        self.winfo_toplevel().unbind("<MouseWheel>", self.wheel_binding)
        super().destroy()

    def _load(self) -> None:
        try:
            data = json.loads(AREA_PATH.read_text(encoding="utf-8"))
            vertices = tuple(tuple(point) for point in data["vertices"])
            floor = data["floor"]

            if type(floor) is not int or any(len(point) != 2 or any(type(n) is not int for n in point)
                                            for point in vertices):
                raise ValueError("Invalid saved coordinates")

            self.boundary = FarmBoundary(vertices, floor)
            self.center_view()
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError):
            self.message.set("Could not load the saved area. Locate your character to draw a new one.")

    def _save(self, boundary: FarmBoundary | None) -> bool:
        try:
            if boundary is None:
                AREA_PATH.unlink(missing_ok=True)
            else:
                AREA_PATH.parent.mkdir(parents=True, exist_ok=True)
                pending = AREA_PATH.with_suffix(".tmp")
                pending.write_text(json.dumps({"vertices": boundary.vertices, "floor": boundary.floor}),
                                   encoding="utf-8")
                pending.replace(AREA_PATH)
        except OSError:
            self.message.set("Could not update the saved area on disk.")

            return False

        return True

    def _buttons(self) -> None:
        self.center_button.configure(state="normal" if self.center is not None else "disabled")
        if not self.route_only:
            editing = not self.locked
            can_add_point = editing and self.position is not None and self.boundary is None
            self.add_character_point_button.configure(state="normal" if can_add_point else "disabled")
            self.clear_button.configure(state="normal" if (self.boundary or self.corners) and editing else "disabled")
            self.undo_button.configure(state="normal" if self.corners and editing else "disabled")
            self.close_button.configure(state="normal" if len(self.corners) >= 3 and editing else "disabled")

            if not self.message.get():
                self._hint()

        available = self.world_map is not None
        self.world_button.configure(text="Local view" if self.show_world_map else "World view",
                                    state="normal" if available else "disabled")
        self._zoom_buttons()

    def _hint(self) -> None:
        if self.boundary:
            message = f"Saved area · {len(self.boundary.vertices)} corners"
            if not self.locked:
                message += ". Drag a corner to move it."

            if self.position and (reason := self.boundary.exclusion_reason(self.position)):
                message = reason[0].upper() + reason[1:] + "."
        elif self.corners:
            message = "Place or drag corners, then Close area."
        elif self.position:
            message = "Click the map or use Add point at character, then Close area."
        else:
            message = "Locate your character to draw an area."

        self.message.set(message)

    def set_locked(self, locked: bool) -> None:
        if self.locked != locked:
            self.locked = locked
            if locked and self.corner_drag is not None:
                self._cancel_corner_drag()
                self._draw()

            self._hint()

        self._buttons()

    def update_world(self, position: Position, mobs: tuple[Position, ...], monster_z_tolerance: int,
                     *, attackers: tuple[Position, ...] = ()) -> None:
        first_location = self.position is None
        self.position = position
        self.mobs = mobs
        self.attackers = attackers
        self.monster_z_tolerance = monster_z_tolerance
        self.coordinates.set(f"X {position.x:,}   Y {position.y:,}   Z {position.z:,}")

        if self.center is None:
            self.center = (position.x, position.y)

        if not self.route_only and (first_location or self.locked):
            self._hint()

        self._buttons()
        if self.canvas.winfo_viewable():
            self._draw()

    def clear_attackers(self) -> None:
        if self.attackers:
            self.attackers = ()
            self._draw()

    def set_path(self, points: Sequence[Position]) -> None:
        self.path = points
        self.selected_waypoint = None
        if self.center is None and points:
            self.center = (points[0].x, points[0].y)

        self._buttons()
        self._draw()

    def begin_path_edit(self, points: Sequence[Position]) -> None:
        self.path = list(points)
        self.path_editing = True
        self.path_drag = None
        self.selected_waypoint = len(points) - 1 if points else None
        self.canvas.configure(cursor="crosshair")
        self.message.set("Click to add waypoints. Drag a waypoint to move it.")
        self._draw()

    def end_path_edit(self) -> None:
        self.path_editing = False
        self.path_drag = None
        self.selected_waypoint = None
        self.canvas.configure(cursor="arrow")
        self.message.set("")
        self._draw()

    def select_path_waypoint(self, index: int | None) -> None:
        self.selected_waypoint = index if index is not None and 0 <= index < len(self.path) else None
        self._draw()

    def undo_path_point(self) -> None:
        if not self.path_editing or not self.path:
            return

        points = list(self.path)
        points.pop()
        self.path = points
        self.selected_waypoint = len(points) - 1 if points else None
        self._notify_path_changed()

    def clear_path_points(self) -> None:
        if not self.path_editing:
            return

        self.path = []
        self.selected_waypoint = None
        self._notify_path_changed()

    def replace_selected_path_point(self, point: Position) -> bool:
        index = self.selected_waypoint
        if not self.path_editing or index is None:
            return False

        points = list(self.path)
        points[index] = point
        self.path = points
        self._notify_path_changed()

        return True

    def _notify_path_changed(self) -> None:
        self.path_changed(tuple(self.path), self.selected_waypoint)
        self._draw()

    def _press_path(self, event: tk.Event) -> None:
        if not self.path_editing or self.center is None:
            return

        nearest = None
        nearest_distance = WAYPOINT_HIT_RADIUS ** 2
        for index, point in enumerate(self.path):
            x, y = self._screen(point.x, point.y)
            distance = (event.x - x) ** 2 + (event.y - y) ** 2
            if distance <= nearest_distance:
                nearest = index
                nearest_distance = distance

        if nearest is None:
            x, y = self._world(event.x, event.y)
            z = self.path[-1].z if self.path else (self.position.z if self.position else 0)
            point = Position(round(x), round(y), z)
            if any(existing.x == point.x and existing.y == point.y for existing in self.path):
                self.message.set("Each waypoint must have distinct X/Y coordinates.")

                return

            self.path = [*self.path, point]
            self.selected_waypoint = len(self.path) - 1
            self._notify_path_changed()

            return

        point = self.path[nearest]
        x, y = self._world(event.x, event.y)
        self.selected_waypoint = nearest
        self.path_drag = _WaypointDrag(nearest, x - point.x, y - point.y, point)
        self.canvas.configure(cursor="fleur")
        self._draw()

    def _drag_path(self, event: tk.Event) -> None:
        drag = self.path_drag
        if drag is None:
            return

        x, y = self._world(event.x, event.y)
        drag.point = Position(round(x - drag.offset_x), round(y - drag.offset_y), drag.point.z)
        self._draw()

    def _release_path(self, event: tk.Event) -> None:
        drag = self.path_drag
        if drag is None:
            return

        x, y = self._world(event.x, event.y)
        point = Position(round(x - drag.offset_x), round(y - drag.offset_y), drag.point.z)
        self.path_drag = None
        self.canvas.configure(cursor="crosshair")
        if any(index != drag.index and existing.x == point.x and existing.y == point.y
               for index, existing in enumerate(self.path)):
            self.message.set("Each waypoint must have distinct X/Y coordinates.")
            self._draw()

            return

        points = list(self.path)
        points[drag.index] = point
        self.path = points
        self._notify_path_changed()

    def show_location(self) -> None:
        if self.position is None:
            return

        self.scale = max(self.scale, LOCAL_SCALE)
        self.center_view()

    def center_view(self) -> None:
        if self.position:
            self.center = (self.position.x, self.position.y)
        elif self.boundary:
            xs, ys = zip(*self.boundary.vertices)
            self.center = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
        elif self.path:
            self.center = (self.path[0].x, self.path[0].y)

        self._buttons()
        self._draw()

    def _toggle_world_view(self) -> None:
        if self.world_map is None:
            return

        self.show_world_map = not self.show_world_map
        if self.center is None:
            left, top, right, bottom = self.world_map.bounds
            width = max(1, self.canvas.winfo_width() - 24)
            height = max(1, self.canvas.winfo_height() - 24)
            self.center = ((left + right) / 2, (top + bottom) / 2)
            self.scale = max(MIN_SCALE, min(width / (right - left), height / (bottom - top), MAX_SCALE))

        self._buttons()
        self._draw()

    def _screen(self, x: float, y: float) -> tuple[float, float]:
        cx, cy = self.center

        return ((x - cx) * self.scale + self.canvas.winfo_width() / 2,
                (y - cy) * self.scale + self.canvas.winfo_height() / 2)

    def _world(self, x: float, y: float) -> tuple[float, float]:
        cx, cy = self.center

        return (cx + (x - self.canvas.winfo_width() / 2) / self.scale,
                cy + (y - self.canvas.winfo_height() / 2) / self.scale)

    def _press_map(self, event: tk.Event) -> None:
        if self.locked or self.center is None:
            return

        vertices = self.boundary.vertices if self.boundary else self.corners
        nearest = None
        nearest_distance = CORNER_HIT_RADIUS ** 2
        for index, point in enumerate(vertices):
            x, y = self._screen(*point)
            distance = (event.x - x) ** 2 + (event.y - y) ** 2
            if distance <= nearest_distance:
                nearest = index
                nearest_distance = distance

        if nearest is None:
            self._add_corner(event)

            return

        point = vertices[nearest]
        x, y = self._world(event.x, event.y)
        self.corner_drag = _CornerDrag(nearest, x - point[0], y - point[1], point)
        self.canvas.configure(cursor="fleur")
        self._draw()

    def _drag_corner(self, event: tk.Event) -> None:
        drag = self.corner_drag
        if drag is None:
            return

        x, y = self._world(event.x, event.y)
        drag.point = (round(x - drag.offset_x), round(y - drag.offset_y))
        self._draw()

    def _release_corner(self, event: tk.Event) -> None:
        drag = self.corner_drag
        if drag is None:
            return

        x, y = self._world(event.x, event.y)
        point = (round(x - drag.offset_x), round(y - drag.offset_y))
        self._cancel_corner_drag()

        vertices = self.boundary.vertices if self.boundary else self.corners
        if point == vertices[drag.index]:
            self._draw()

            return

        if point in vertices:
            self.message.set("Each corner must have a distinct position.")
            self._draw()

            return

        if self.boundary is not None:
            updated = list(self.boundary.vertices)
            updated[drag.index] = point
            self._set_boundary(tuple(updated), self.boundary.floor)

            return

        self.corners[drag.index] = point
        self._hint()
        self._draw()

    def _cancel_corner_drag(self) -> None:
        if self.corner_drag is not None:
            self.corner_drag = None
            self.canvas.configure(cursor="crosshair")

    def _add_corner(self, event: tk.Event | None = None) -> None:
        if self.locked or self.position is None or self.boundary is not None:
            return

        if event is None:
            corner = (self.position.x, self.position.y)
        else:
            x, y = self._world(event.x, event.y)
            corner = (round(x), round(y))

        if len(self.corners) == 32 or corner in self.corners:
            self.message.set("Use up to 32 distinct corners.")

            return

        if not self.corners:
            self.drawing_floor = self.position.z

        self.corners.append(corner)
        self._hint()
        self._buttons()
        self._draw()

    def _undo(self) -> None:
        self._cancel_corner_drag()
        self.corners.pop()
        self._hint()
        self._buttons()
        self._draw()

    def _clear(self) -> None:
        self._cancel_corner_drag()
        had_boundary = self.boundary is not None
        if had_boundary and not self._save(None):
            self._draw()

            return

        self.boundary = None
        self.corners.clear()
        self._hint()

        if had_boundary:
            self.changed()

        self._buttons()
        self._draw()

    def _close_area(self) -> None:
        self._cancel_corner_drag()
        self._set_boundary(tuple(self.corners), self.drawing_floor)

    def _set_boundary(self, vertices: tuple[tuple[int, int], ...], floor: int) -> None:
        try:
            boundary = FarmBoundary(vertices, floor)
        except ValueError as error:
            self.message.set(str(error))
            self._draw()

            return

        if not self._save(boundary):
            self._draw()

            return

        self.boundary = boundary
        self.corners.clear()
        self._hint()
        self.changed()
        self._buttons()
        self._draw()

    def _zoom_buttons(self) -> None:
        self.zoom_out_button.configure(state="normal" if self.center is not None and self.scale > MIN_SCALE else "disabled")
        self.zoom_in_button.configure(state="normal" if self.center is not None and self.scale < MAX_SCALE else "disabled")

    def _wheel_zoom(self, event: tk.Event) -> str | None:
        x = event.x_root - self.canvas.winfo_rootx()
        y = event.y_root - self.canvas.winfo_rooty()

        if not self.canvas.winfo_viewable() or not (0 <= x < self.canvas.winfo_width()
                                                  and 0 <= y < self.canvas.winfo_height()):
            return None

        self._zoom(ZOOM_STEP ** (event.delta / 120), (x, y))

        return "break"

    def _zoom(self, factor: float, anchor: tuple[int, int] | None = None) -> None:
        if self.center is None:
            return

        scale = min(MAX_SCALE, max(MIN_SCALE, self.scale * factor))

        if scale == self.scale:
            return

        if anchor is not None:
            x, y = self._world(*anchor)
            cx, cy = self.center
            ratio = self.scale / scale
            self.center = (x + (cx - x) * ratio, y + (cy - y) * ratio)

        self.scale = scale
        self._zoom_buttons()
        self._draw()

    def _begin_pan(self, event: tk.Event) -> None:
        self._pan_from = (event.x, event.y)

    def _pan(self, event: tk.Event) -> None:
        if self.center is None:
            return

        px, py = self._pan_from
        cx, cy = self.center
        self.center = (cx - (event.x - px) / self.scale, cy - (event.y - py) / self.scale)
        self._pan_from = (event.x, event.y)
        self._draw()

    def _draw_world_background(self, left: float, top: float, width: int, height: int) -> None:
        viewport = (left, top, self.scale, width, height)

        if viewport != self.world_viewport:
            data = render_world_map(self.world_map, left, top, 1 / self.scale, width, height)
            self.world_image = tk.PhotoImage(master=self.canvas, data=data, format="PPM")
            self.world_viewport = viewport

        self.canvas.create_image(0, 0, anchor="nw", image=self.world_image)

    def _draw(self, event: tk.Event | None = None) -> None:
        canvas = self.canvas
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()

        if self.center is None:
            canvas.create_text(width / 2, height / 2, text="No character location", fill=MAP_LABEL,
                               font=("Segoe UI", 11))

            return

        min_x, min_y = self._world(0, 0)
        if self.show_world_map:
            self._draw_world_background(min_x, min_y, width, height)
        else:
            max_x, max_y = self._world(width, height)
            grid_steps = (25, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000)
            step = min(grid_steps, key=lambda n: abs(n * self.scale - 76))

            for x in range(int(min_x // step) * step, int(max_x) + 1, step):
                screen_x, _ = self._screen(x, 0)
                canvas.create_line(screen_x, 0, screen_x, height, fill=GRID)

            for y in range(int(min_y // step) * step, int(max_y) + 1, step):
                _, screen_y = self._screen(0, y)
                canvas.create_line(0, screen_y, width, screen_y, fill=GRID)

        vertices = self.boundary.vertices if self.boundary else self.corners
        points = [self._screen(x, y) for x, y in vertices]
        drag = self.corner_drag
        if drag is not None:
            points[drag.index] = self._screen(*drag.point)

        if self.boundary:
            canvas.create_polygon(points, outline=OUTLINE, width=2, fill="#173630", stipple="gray50")
        elif len(points) >= 2:
            canvas.create_line(points, fill=OUTLINE, width=2, dash=(4, 3))

        for x, y in points:
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, outline="", fill=OUTLINE)

        path = list(self.path)
        path_drag = self.path_drag
        if path_drag is not None:
            path[path_drag.index] = path_drag.point

        if len(path) >= 2:
            route = [self._screen(point.x, point.y) for point in path]
            canvas.create_line(route, fill=ROUTE, width=2, arrow="last")

        if path:
            route = [self._screen(point.x, point.y) for point in path]
            for index, (x, y) in enumerate(route):
                selected = self.path_editing and index == self.selected_waypoint
                radius = 7 if selected else 4
                canvas.create_oval(
                    x - radius,
                    y - radius,
                    x + radius,
                    y + radius,
                    outline=OUTLINE if selected else "",
                    width=2 if selected else 1,
                    fill=ROUTE,
                )
                if self.path_editing:
                    canvas.create_text(x, y - 11, text=str(index + 1), fill=ROUTE, font=("Segoe UI", 8, "bold"))

        player_color = PLAYER
        player_label = "Character"

        if self.position:
            if self.boundary and self.boundary.exclusion_reason(self.position):
                player_color = PLAYER_OUTSIDE
                player_label = "Character outside"

            for mob in self.mobs:
                if abs(mob.z - self.position.z) <= self.monster_z_tolerance:
                    x, y = self._screen(mob.x, mob.y)
                    canvas.create_oval(x - 3, y - 3, x + 3, y + 3, outline="", fill=HOSTILE)

            for attacker in self.attackers:
                x, y = self._screen(attacker.x, attacker.y)
                canvas.create_oval(x - 6, y - 6, x + 6, y + 6, outline=ATTACKER, width=2)

            x, y = self._screen(self.position.x, self.position.y)
            canvas.create_oval(x - 6, y - 6, x + 6, y + 6, outline=MAP_BACKGROUND, width=2, fill=player_color)

        if drag is not None:
            x, y = points[drag.index]
            canvas.create_oval(x - 7, y - 7, x + 7, y + 7, outline=OUTLINE, width=2)

        legend_background = canvas.create_rectangle(8, 8, 8, 33, fill=MAP_BACKGROUND, outline="")
        label_x = 16
        for text, color in ((f"● {player_label}", player_color), ("● Hostile NPC", HOSTILE),
                            ("◎ Recent attacker", ATTACKER)):
            label = canvas.create_text(label_x, 21, anchor="w", text=text, fill=color, font=("Segoe UI", 9))
            label_x = canvas.bbox(label)[2] + 10

        canvas.coords(legend_background, 8, 8, label_x - 2, 33)
        if not self.show_world_map:
            canvas.create_rectangle(width - 112, height - 34, width - 8, height - 8, fill=MAP_BACKGROUND, outline="")
            canvas.create_text(width - 16, height - 21, anchor="e", text=f"Grid {step:,} units", fill=MAP_LABEL,
                               font=("Segoe UI", 9))
