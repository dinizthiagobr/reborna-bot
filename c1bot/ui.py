"""Desktop controls for the C1 farming bot."""

import json
import os
import tkinter as tk
import winsound
from collections import Counter
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from queue import Empty
from time import monotonic
from tkinter import simpledialog, ttk

from .farm import (DEFAULT_AGGRO_RADIUS, DEFAULT_MONSTER_Z_TOLERANCE, DEFAULT_RETREAT_DISTANCE,
                   DEFAULT_SOCIAL_RADIUS, FarmProfile, FarmReport)
from .paths import (MAX_LEG_DISTANCE, SAMPLE_DISTANCE, SavedRoute, load_routes, save_path, simplify_path,
                    waypoint_distance)
from .scripting import load_scripts
from .ui_inventory import InventoryList
from .ui_logs import SessionLogs
from .ui_map import AreaMap
from .ui_runner import (RunActivity, RunCalibrationProgress, RunClientEvent, RunFinished, RunMovementCalibration,
                        RunPanic, RunPanicResumed, RunReady, RunSnapshot, RunWaiting, RunWorker)
from .ui_skills import SkillList
from .ui_targets import TargetList
from .world import Position, SkillConditions

BACKGROUND = "#10151d"
PANEL = "#181f2a"
INPUT = "#111821"
BORDER = "#303b4c"
TEXT = "#f2f5f9"
MUTED = "#a5b3c6"
ACCENT = "#69e3b9"
ACCENT_HOVER = "#97efd2"
MP_BLUE = "#72bdff"
NO_SCRIPT = "No automation"
ERROR = "#ffaaa3"
FARM_SETTINGS_PATH = Path(__file__).resolve().parents[1] / ".l2c1" / "bot-farm-settings.json"
DASHBOARD_LOG_DIRECTORY = FARM_SETTINGS_PATH.parent / "logs"
DEFAULT_FARM_RADIUS = 500
DEFAULT_RECENTER_WHILE_IDLE = True
DEFAULT_REST_BELOW = 55
DEFAULT_REST_MP_BELOW = 40
DEFAULT_PANIC_BELOW = 15
MAX_REST_PERCENT = 89
MAX_PANIC_PERCENT = 99


def _read_farm_settings(path: Path) -> dict:
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return settings if isinstance(settings, dict) else {}


def _load_farm_settings(path: Path = FARM_SETTINGS_PATH) -> tuple[bool, int, int, int, int, bool]:
    settings = _read_farm_settings(path)
    maintain_distance = settings.get("maintain_distance") is True
    recenter_while_idle = settings.get("recenter_while_idle")
    if type(recenter_while_idle) is not bool:
        recenter_while_idle = DEFAULT_RECENTER_WHILE_IDLE

    retreat_distance = settings.get("retreat_distance")
    if type(retreat_distance) is not int or not 1 <= retreat_distance <= 2_147_483_647:
        retreat_distance = DEFAULT_RETREAT_DISTANCE

    monster_z_tolerance = settings.get("monster_z_tolerance")
    if type(monster_z_tolerance) is not int or not 0 <= monster_z_tolerance <= 2_147_483_647:
        monster_z_tolerance = DEFAULT_MONSTER_Z_TOLERANCE

    aggro_range = settings.get("aggro_range")
    if type(aggro_range) is not int or not 1 <= aggro_range <= 2_147_483_647:
        aggro_range = DEFAULT_AGGRO_RADIUS

    radius = settings.get("radius")
    if type(radius) is not int or not 1 <= radius <= 2_147_483_647:
        radius = DEFAULT_FARM_RADIUS

    return maintain_distance, retreat_distance, monster_z_tolerance, aggro_range, radius, recenter_while_idle


def _load_social_settings(path: Path = FARM_SETTINGS_PATH) -> tuple[int, int]:
    settings = _read_farm_settings(path)
    radius = settings.get("social_radius")
    count = settings.get("social_count")
    if type(radius) is not int or not 1 <= radius <= 2_147_483_647:
        radius = DEFAULT_SOCIAL_RADIUS

    if type(count) is not int or not 0 <= count <= 2_147_483_647:
        count = 0

    return radius, count


def _load_rest_settings(path: Path = FARM_SETTINGS_PATH) -> tuple[int, int]:
    settings = _read_farm_settings(path)
    hp = settings.get("rest_below")
    mp = settings.get("rest_mp_below")
    if type(hp) is not int or not 1 <= hp <= MAX_REST_PERCENT:
        hp = DEFAULT_REST_BELOW

    if type(mp) is not int or not 0 <= mp <= MAX_REST_PERCENT:
        mp = DEFAULT_REST_MP_BELOW

    return hp, mp


def _load_panic_settings(path: Path = FARM_SETTINGS_PATH) -> tuple[bool, int]:
    settings = _read_farm_settings(path)
    enabled = settings.get("panic_enabled") is True
    hp = settings.get("panic_below")
    if type(hp) is not int or not 1 <= hp <= MAX_PANIC_PERCENT:
        hp = DEFAULT_PANIC_BELOW

    return enabled, hp


def _load_skill_priorities(path: Path = FARM_SETTINGS_PATH, *, buff: bool = False) -> dict[str, tuple[int, ...]]:
    priorities = _read_farm_settings(path).get("buff_skill_priorities" if buff else "combat_skill_priorities")
    if not isinstance(priorities, dict):
        return {}

    return {
        character: tuple(dict.fromkeys(skill_id for skill_id in ids if type(skill_id) is int and skill_id > 0))
        for character, ids in priorities.items() if isinstance(ids, list)
    }


def _load_skill_conditions(path: Path = FARM_SETTINGS_PATH, *, buff: bool = False) -> dict[str, dict[int, SkillConditions]]:
    saved = _read_farm_settings(path).get("buff_skill_conditions" if buff else "combat_skill_conditions")
    if not isinstance(saved, dict):
        return {}

    def percent(value) -> int | None:
        return value if type(value) is int and 0 <= value <= 100 else None

    conditions = {}
    for character, rules in saved.items():
        if not isinstance(rules, dict):
            continue

        character_rules = {}
        for key, row in rules.items():
            if not key.isascii() or not key.isdecimal() or len(key) > 10 or not isinstance(row, dict):
                continue

            skill_id = int(key)
            enemy_hp = None if buff else percent(row.get("enemy_hp_above"))
            rule = SkillConditions(enemy_hp, percent(row.get("player_mp_above")))
            if skill_id > 0 and (rule.enemy_hp_above is not None or rule.player_mp_above is not None):
                character_rules[skill_id] = rule

        conditions[character] = character_rules

    return conditions


def _save_farm_settings(maintain_distance: bool, retreat_distance: int,
                        path: Path = FARM_SETTINGS_PATH, *, monster_z_tolerance: int, radius: int,
                        aggro_range: int | None = None,
                        recenter_while_idle: bool | None = None,
                        social_settings: tuple[int, int] | None = None,
                        rest_settings: tuple[int, int] | None = None,
                        panic_settings: tuple[bool, int] | None = None,
                        skill_priorities: dict[str, tuple[int, ...]] | None = None,
                        skill_conditions: dict[str, dict[int, SkillConditions]] | None = None,
                        buff_priorities: dict[str, tuple[int, ...]] | None = None,
                        buff_conditions: dict[str, dict[int, SkillConditions]] | None = None) -> None:
    def encode_rules(rules: dict[str, dict[int, SkillConditions]]) -> dict:
        return {
            character: {skill_id: asdict(rule) for skill_id, rule in settings.items()}
            for character, settings in rules.items()
        }

    if skill_conditions is None:
        skill_conditions = _load_skill_conditions(path)

    if buff_conditions is None:
        buff_conditions = _load_skill_conditions(path, buff=True)

    if recenter_while_idle is None:
        recenter_while_idle = _load_farm_settings(path)[5]

    if aggro_range is None:
        aggro_range = _load_farm_settings(path)[3]

    social_radius, social_count = _load_social_settings(path) if social_settings is None else social_settings
    rest_below, rest_mp_below = _load_rest_settings(path) if rest_settings is None else rest_settings
    panic_enabled, panic_below = _load_panic_settings(path) if panic_settings is None else panic_settings
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(f".{os.getpid()}.tmp")
    pending.write_text(json.dumps({
        "maintain_distance": maintain_distance,
        "recenter_while_idle": recenter_while_idle,
        "retreat_distance": retreat_distance,
        "monster_z_tolerance": monster_z_tolerance,
        "aggro_range": aggro_range,
        "radius": radius,
        "social_radius": social_radius,
        "social_count": social_count,
        "rest_below": rest_below,
        "rest_mp_below": rest_mp_below,
        "panic_enabled": panic_enabled,
        "panic_below": panic_below,
        "combat_skill_priorities": _load_skill_priorities(path) if skill_priorities is None else skill_priorities,
        "combat_skill_conditions": encode_rules(skill_conditions),
        "buff_skill_priorities": _load_skill_priorities(path, buff=True) if buff_priorities is None else buff_priorities,
        "buff_skill_conditions": encode_rules(buff_conditions),
    }), encoding="utf-8")
    pending.replace(path)


def _positive(value: str, label: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0

    if not 1 <= number <= 2_147_483_647:
        raise ValueError(f"{label} must be a positive whole number up to 2,147,483,647.")

    return number


def _nonnegative(value: str, label: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = -1

    if not 0 <= number <= 2_147_483_647:
        raise ValueError(f"{label} must be a whole number from 0 to 2,147,483,647.")

    return number


def _rest_percent(value: str, resource: str, *, minimum: int) -> int:
    message = f"{resource} rest threshold must be a whole percentage between {minimum} and {MAX_REST_PERCENT}."

    try:
        percent = int(value)
    except ValueError as error:
        raise ValueError(message) from error

    if not minimum <= percent <= MAX_REST_PERCENT:
        raise ValueError(message)

    return percent


def _panic_percent(value: str) -> int:
    message = f"Panic HP threshold must be a whole percentage between 1 and {MAX_PANIC_PERCENT}."

    try:
        percent = int(value)
    except ValueError as error:
        raise ValueError(message) from error

    if not 1 <= percent <= MAX_PANIC_PERCENT:
        raise ValueError(message)

    return percent


class FarmWindow:
    def __init__(self, root: tk.Tk) -> None:
        (maintain_distance, retreat_distance, monster_z_tolerance, aggro_range, radius,
         recenter_while_idle) = _load_farm_settings()
        self.root = root
        self.worker = None
        self.session_logs: SessionLogs | None = None
        self.closing = False
        self.locating = False
        self.ready_to_farm = False
        self.last_human_check_alert_at = float("-inf")
        self.last_client_action_alert_at = float("-inf")
        self.saved_routes = load_routes()
        self.saved_paths = {name: route.points for name, route in self.saved_routes.items()}
        self.path_name = tk.StringVar(value=next(iter(self.saved_paths), "No saved paths"))
        self.saved_scripts = load_scripts()
        self.script_name = tk.StringVar(value=NO_SCRIPT)
        self.reverse_path = tk.BooleanVar(value=False)
        self.recording: list[Position] | None = None
        self.recording_name = ""
        self.recording_started: datetime | None = None
        self.manual_path_name: str | None = None
        self.manual_path_points: tuple[Position, ...] = ()
        self.manual_path_original_points: tuple[Position, ...] = ()
        self.manual_path_calibration_index = 0
        self.replaying = False
        self.refresh_targets = False
        self.report = None
        self.inputs = {}
        self.maintain_distance = tk.BooleanVar(value=maintain_distance)
        self.recenter_while_idle = tk.BooleanVar(value=recenter_while_idle)
        self.retreat_distance_setting = retreat_distance
        self.monster_z_tolerance_setting = monster_z_tolerance
        self.aggro_range_setting = aggro_range
        self.radius_setting = radius
        self.social_radius_setting, self.social_count_setting = _load_social_settings()
        self.rest_below_setting, self.rest_mp_below_setting = _load_rest_settings()
        panic_enabled, self.panic_below_setting = _load_panic_settings()
        self.panic_enabled = tk.BooleanVar(value=panic_enabled)
        self.skill_priorities = _load_skill_priorities()
        self.skill_conditions = _load_skill_conditions()
        self.buff_priorities = _load_skill_priorities(buff=True)
        self.buff_conditions = _load_skill_conditions(buff=True)
        self.notice = tk.StringVar()
        self.status = tk.StringVar(value="Idle")
        self.level = tk.StringVar()
        self.health = tk.StringVar()
        self.mana = tk.StringVar()
        self.experience_rate = tk.StringVar()
        self.attacker_status = tk.StringVar()

        root.title("Lineage II Farm Bot")
        root.geometry("1072x790")
        root.minsize(900, 740)
        root.configure(background=BACKGROUND)
        root.protocol("WM_DELETE_WINDOW", self._close)

        self._styles()
        self._layout()
        self._reset_vitals()
        self._area_changed()
        self.locate_button.focus_set()

    def _styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=BACKGROUND)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Title.TLabel", background=BACKGROUND, font=("Segoe UI", 26, "bold"))
        style.configure("Subtitle.TLabel", background=BACKGROUND, foreground=MUTED)
        style.configure("Section.TLabel", font=("Segoe UI", 12, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("Notice.TLabel", foreground=ERROR)
        style.configure("State.TLabel", background=PANEL, foreground=MUTED, padding=(12, 5),
                        font=("Segoe UI Semibold", 10))
        style.configure("Active.State.TLabel", foreground=ACCENT)
        style.configure("Error.State.TLabel", foreground=ERROR)
        style.configure("TEntry", fieldbackground=INPUT, foreground=TEXT, insertcolor=TEXT,
                        bordercolor=BORDER, lightcolor=INPUT, darkcolor=INPUT, padding=(8, 2))
        style.map("TEntry", bordercolor=[("focus", ACCENT)], foreground=[("disabled", MUTED)],
                  fieldbackground=[("disabled", PANEL)])
        style.configure("TCheckbutton", background=PANEL, foreground=TEXT, indicatorbackground=INPUT,
                        indicatorforeground=BACKGROUND, font=("Segoe UI", 10), padding=(0, 2))
        style.map("TCheckbutton", background=[("active", PANEL)], foreground=[("disabled", MUTED)],
                  indicatorbackground=[("selected", ACCENT)])
        style.configure("TButton", background=PANEL, foreground=TEXT, bordercolor=BORDER,
                        lightcolor=PANEL, darkcolor=PANEL, font=("Segoe UI Semibold", 10), padding=(10, 6))
        style.map("TButton", background=[("active", BORDER)], foreground=[("disabled", MUTED)])
        style.configure("Locate.TButton", padding=(9, 3))
        style.configure("MapToolbar.TButton", font=("Segoe UI Semibold", 9), padding=(5, 4), width=0)
        style.configure("Start.TButton", background=ACCENT, foreground=BACKGROUND, bordercolor=ACCENT,
                        lightcolor=ACCENT, darkcolor=ACCENT)
        style.map("Start.TButton", background=[("disabled", BORDER), ("active", ACCENT_HOVER)],
                  foreground=[("disabled", MUTED)], bordercolor=[("disabled", BORDER)],
                  lightcolor=[("disabled", BORDER)], darkcolor=[("disabled", BORDER)])
        style.configure("HP.Horizontal.TProgressbar", background=ACCENT, troughcolor=INPUT,
                        bordercolor=INPUT, lightcolor=ACCENT, darkcolor=ACCENT, thickness=8)
        style.configure("MP.Horizontal.TProgressbar", background=MP_BLUE, troughcolor=INPUT,
                        bordercolor=INPUT, lightcolor=MP_BLUE, darkcolor=MP_BLUE, thickness=8)
        style.layout("Activity.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"sticky": "nswe"}),
            ]}),
        ])
        style.configure("Activity.Vertical.TScrollbar", background=BORDER, troughcolor=INPUT, bordercolor=INPUT,
                        lightcolor=BORDER, darkcolor=BORDER, width=8)
        style.map("Activity.Vertical.TScrollbar", background=[("active", MUTED), ("!disabled", BORDER)])
        style.configure("TNotebook", background=BACKGROUND, borderwidth=0,
                        bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER)
        style.configure("TNotebook.Tab", background=INPUT, foreground=MUTED, bordercolor=BACKGROUND,
                        lightcolor=BACKGROUND, darkcolor=BACKGROUND, font=("Segoe UI Semibold", 10), padding=(13, 5))
        style.map("TNotebook.Tab", background=[("selected", PANEL), ("active", BORDER)],
                  foreground=[("selected", ACCENT)])
        style.configure("Targets.Treeview", background=INPUT, fieldbackground=INPUT, foreground=TEXT,
                        borderwidth=0, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                        rowheight=24, font=("Segoe UI", 10))
        style.map("Targets.Treeview", background=[("selected", BORDER)], foreground=[("selected", TEXT)])
        style.configure("Targets.Treeview.Heading", background=PANEL, foreground=MUTED,
                        font=("Segoe UI Semibold", 10), lightcolor=PANEL, darkcolor=PANEL, bordercolor=BORDER)
        style.map("Targets.Treeview.Heading", background=[("active", BORDER)])
        style.configure("Targets.Empty.TLabel", background=INPUT, foreground=MUTED, font=("Segoe UI", 9))

    def _layout(self) -> None:
        page = ttk.Frame(self.root, padding=(24, 16, 24, 24))
        page.pack(fill="both", expand=True)

        header = ttk.Frame(page)
        header.pack(fill="x", pady=(0, 18))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="Lineage II Farm Bot", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="C1", style="Subtitle.TLabel").grid(
            row=1, column=0, sticky="w")
        self.badge = ttk.Label(header, textvariable=self.status, style="State.TLabel", anchor="center", width=11)
        self.badge.grid(row=0, column=1, rowspan=2, sticky="e")

        content = ttk.Frame(page)
        content.pack(fill="both", expand=True)
        content.columnconfigure(1, weight=1)
        content.rowconfigure(0, weight=1)

        form = ttk.Frame(content, style="Panel.TFrame", padding=(16, 12))
        form.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        self._settings(form)

        dashboard = ttk.Frame(content)
        dashboard.grid(row=0, column=1, sticky="nsew")
        self._dashboard(dashboard)

    def _settings(self, form: ttk.Frame) -> None:
        form.columnconfigure((0, 1), weight=1, uniform="settings", minsize=150)
        form.rowconfigure(1, weight=1)
        self.locate_button = ttk.Button(form, text="Locate character", style="Locate.TButton",
                                        command=lambda: self._start(locate_only=True))
        self.locate_button.grid(row=0, column=0, columnspan=2, sticky="e", pady=(0, 7))

        self.targets = TargetList(form, self._targets_changed)
        self.targets.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(0, 10))

        ttk.Label(form, text="Farm settings", style="Section.TLabel").grid(row=2, column=0, sticky="w", pady=(0, 6))
        self._field(form, 3, 0, "radius", "Radius (game units)", str(self.radius_setting), span=2)
        self.inputs["radius"].bind("<FocusOut>", self._persist_farm_settings)
        self.inputs["radius"].bind("<Return>", self._persist_farm_settings)
        self._field(form, 4, 0, "rest", "Rest below (% HP)", str(self.rest_below_setting))
        self._field(form, 4, 1, "mp_rest", "Rest below (% MP)", str(self.rest_mp_below_setting))
        for key in ("rest", "mp_rest"):
            self.inputs[key].bind("<FocusOut>", self._persist_farm_settings)
            self.inputs[key].bind("<Return>", self._persist_farm_settings)

        self._field(form, 5, 0, "monster_z_tolerance", "Monster Z tolerance",
                    str(self.monster_z_tolerance_setting), span=2)
        self.inputs["monster_z_tolerance"].bind("<FocusOut>", self._persist_farm_settings)
        self.inputs["monster_z_tolerance"].bind("<Return>", self._persist_farm_settings)
        self._field(form, 6, 0, "aggro_range", "Aggro range (game units)",
                    str(self.aggro_range_setting), span=2)
        self.inputs["aggro_range"].bind("<FocusOut>", self._persist_farm_settings)
        self.inputs["aggro_range"].bind("<Return>", self._persist_farm_settings)
        self.distance_button = ttk.Checkbutton(form, text="Maintain distance", variable=self.maintain_distance,
                                               command=self._distance_changed)
        self.distance_button.grid(row=7, column=0, sticky="sw", pady=(0, 5))
        self._field(form, 7, 1, "retreat_distance", "Retreat at (game units)",
                    str(self.retreat_distance_setting))
        self.inputs["retreat_distance"].bind("<FocusOut>", self._persist_farm_settings)
        self.inputs["retreat_distance"].bind("<Return>", self._persist_farm_settings)
        self._update_retreat_distance()

        self._field(form, 8, 0, "social_radius", "Social radius (units)", str(self.social_radius_setting))
        self._field(form, 8, 1, "social_count", "Social count (0 = off)", str(self.social_count_setting))
        for key in ("social_radius", "social_count"):
            self.inputs[key].bind("<FocusOut>", self._persist_farm_settings)
            self.inputs[key].bind("<Return>", self._persist_farm_settings)

        self.recenter_button = ttk.Checkbutton(form, text="Recenter while idle", variable=self.recenter_while_idle,
                                               command=self._persist_farm_settings)
        self.recenter_button.grid(row=9, column=0, columnspan=2, sticky="w", pady=(0, 5))

        self.panic_button = ttk.Checkbutton(form, text="Panic flee", variable=self.panic_enabled,
                                            command=self._panic_changed)
        self.panic_button.grid(row=10, column=0, sticky="sw", pady=(0, 5))
        self._field(form, 10, 1, "panic_below", "Panic below (% HP)", str(self.panic_below_setting))
        self.inputs["panic_below"].bind("<FocusOut>", self._persist_farm_settings)
        self.inputs["panic_below"].bind("<Return>", self._persist_farm_settings)
        self._update_panic_threshold()

        self.start_button = ttk.Button(form, text="Start farming", style="Start.TButton", command=self._start)
        self.start_button.grid(row=11, column=0, sticky="ew", padx=(0, 6), pady=(6, 0))
        self.stop_button = ttk.Button(form, text="Stop", command=self._stop, state="disabled")
        self.stop_button.grid(row=11, column=1, sticky="ew", padx=(6, 0), pady=(6, 0))

    def _field(self, form: ttk.Frame, row: int, column: int, key: str, label: str, default: str = "", *,
               span: int = 1) -> None:
        field = ttk.Frame(form, style="Panel.TFrame")
        field.grid(row=row, column=column, columnspan=span, sticky="ew", pady=(0, 5),
                   padx=(0, 0) if span == 2 else ((0, 6) if column == 0 else (6, 0)))
        ttk.Label(field, text=label, style="Muted.TLabel").pack(anchor="w", pady=(0, 2))
        entry = ttk.Entry(field, width=12, font=("Segoe UI", 10))
        entry.insert(0, default)
        entry.pack(fill="x")
        self.inputs[key] = entry

    def _dashboard(self, dashboard: ttk.Frame) -> None:
        vitals = ttk.Frame(dashboard, style="Panel.TFrame", padding=(14, 11))
        vitals.pack(fill="x", pady=(0, 12))
        vitals.columnconfigure((1, 2), weight=1, uniform="vitals")
        ttk.Label(vitals, textvariable=self.level, style="Section.TLabel").grid(row=0, column=0, rowspan=2,
                                                                                sticky="w", padx=(0, 20))
        ttk.Label(vitals, textvariable=self.health, style="Muted.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(vitals, textvariable=self.mana, style="Muted.TLabel").grid(row=0, column=2, sticky="w", padx=(12, 0))
        self.hp_bar = ttk.Progressbar(vitals, style="HP.Horizontal.TProgressbar")
        self.hp_bar.grid(row=1, column=1, sticky="ew", pady=(8, 0))
        self.mp_bar = ttk.Progressbar(vitals, style="MP.Horizontal.TProgressbar")
        self.mp_bar.grid(row=1, column=2, sticky="ew", padx=(12, 0), pady=(8, 0))
        ttk.Label(vitals, textvariable=self.experience_rate, style="Muted.TLabel").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(8, 0),
        )
        self.attacker_label = ttk.Label(vitals, textvariable=self.attacker_status, wraplength=420)
        self.attacker_label.grid(row=3, column=0, columnspan=3, sticky="w", pady=(5, 0))

        self.tabs = ttk.Notebook(dashboard)
        self.tabs.pack(fill="both", expand=True)
        self.notice_label = ttk.Label(dashboard, textvariable=self.notice, style="Notice.TLabel",
                                      padding=(10, 6), wraplength=440)
        self.notice.trace_add("write", self._show_notice)
        self.area_map = AreaMap(self.tabs, self._area_changed)
        self.tabs.add(self.area_map, text="Area map")
        self.route_map = AreaMap(self.tabs, route_only=True, path_changed=self._manual_path_changed)
        self.tabs.add(self.route_map, text="Routes")
        self._path_controls()
        self.skills = SkillList(self.tabs, self._skills_changed, self._skill_conditions_changed)
        self.tabs.add(self.skills, text="Combat skills")
        self.buffs = SkillList(self.tabs, lambda name, priority: self._skills_changed(name, priority, buff=True),
                               lambda name, rules: self._skill_conditions_changed(name, rules, buff=True), buff=True)
        self.tabs.add(self.buffs, text="Buff Skills")
        self.inventory_tab = InventoryList(self.tabs)
        self.tabs.add(self.inventory_tab, text="Inventory")
        self._script_controls()

        activity = ttk.Frame(self.tabs, style="Panel.TFrame", padding=14)
        self.tabs.add(activity, text="Activity")
        activity.columnconfigure(0, weight=1)
        activity.rowconfigure(1, weight=1)
        ttk.Label(activity, text="Run activity", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 10))
        self.copy_button = ttk.Button(activity, text="Copy report", command=self._copy_report, state="disabled")
        self.copy_button.grid(row=0, column=0, columnspan=2, sticky="e", pady=(0, 10))
        self.log = tk.Text(activity, width=1, height=1, wrap="word", background=INPUT, foreground=TEXT,
                           selectbackground=BORDER, selectforeground=TEXT, font=("Consolas", 10),
                           borderwidth=0, highlightthickness=0, padx=10, pady=9, state="disabled")
        self.log.grid(row=1, column=0, sticky="nsew")
        self.log_scroll = ttk.Scrollbar(activity, orient="vertical", command=self.log.yview,
                                        style="Activity.Vertical.TScrollbar")
        self.log_scroll.grid(row=1, column=1, sticky="ns")
        self.log.configure(yscrollcommand=self._scroll_log)
        self.log.tag_configure("time", foreground=MUTED)
        self.log.tag_configure("result", foreground=ACCENT)
        self.log.tag_configure("error", foreground=ERROR)

        logs = ttk.Frame(self.tabs, style="Panel.TFrame", padding=14)
        self.tabs.add(logs, text="Logs")
        logs.columnconfigure(0, weight=1)
        logs.rowconfigure(1, weight=1)
        ttk.Label(logs, text="Received events", style="Section.TLabel").grid(row=0, column=0, sticky="w",
                                                                              pady=(0, 10))
        self.event_log = tk.Text(logs, width=1, height=1, wrap="none", background=INPUT, foreground=TEXT,
                                 selectbackground=BORDER, selectforeground=TEXT, font=("Consolas", 10),
                                 borderwidth=0, highlightthickness=0, padx=10, pady=9, state="disabled")
        self.event_log.grid(row=1, column=0, sticky="nsew")
        self.event_log_scroll = ttk.Scrollbar(logs, orient="vertical", command=self.event_log.yview,
                                               style="Activity.Vertical.TScrollbar")
        self.event_log_scroll.grid(row=1, column=1, sticky="ns")
        self.event_log.configure(yscrollcommand=self.event_log_scroll.set)

    def _script_controls(self) -> None:
        scripts = ttk.Frame(self.tabs, style="Panel.TFrame", padding=14)
        self.tabs.add(scripts, text="Scripts")
        scripts.columnconfigure(0, weight=1)
        ttk.Label(scripts, text="Automation scripts", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 4),
        )
        ttk.Label(
            scripts,
            text="Choose a trusted local script to run alongside the next farming session.",
            style="Muted.TLabel",
            wraplength=420,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 14))
        self.script_choice = ttk.Combobox(scripts, textvariable=self.script_name, state="readonly")
        self.script_choice.grid(row=2, column=0, sticky="ew")
        self.refresh_scripts_button = ttk.Button(
            scripts,
            text="Refresh",
            command=self._refresh_scripts,
            style="MapToolbar.TButton",
        )
        self.refresh_scripts_button.grid(row=2, column=1, sticky="e", padx=(6, 0))
        self._refresh_scripts()

    def _show_notice(self, *_args: str) -> None:
        if self.notice.get():
            self.notice_label.pack(before=self.tabs, fill="x", pady=(0, 8))
        else:
            self.notice_label.pack_forget()

    def _scroll_log(self, first: str, last: str) -> None:
        self.log_scroll.set(first, last)

        if float(first) == 0 and float(last) == 1:
            self.log_scroll.grid_remove()
        else:
            self.log_scroll.grid()

    def _read_profile(self) -> FarmProfile:
        if self.area_map.corners:
            raise ValueError("Close the drawn area or clear it before starting.")

        maintain_distance = self.maintain_distance.get()
        targets = self.targets.selected

        if not targets:
            raise ValueError("Check at least one NPC under Targets.")

        boundary = self.area_map.boundary
        radius = _positive(self.inputs["radius"].get(), "Radius") if boundary is None else 0
        rest_threshold = _rest_percent(self.inputs["rest"].get(), "HP", minimum=1) / 100
        mp_rest_threshold = _rest_percent(self.inputs["mp_rest"].get(), "MP", minimum=0) / 100
        monster_z_tolerance = _nonnegative(self.inputs["monster_z_tolerance"].get(), "Monster Z tolerance")
        aggro_range = _positive(self.inputs["aggro_range"].get(), "Aggro range")
        panic_hp_threshold = self._read_panic_threshold()

        social_count = _nonnegative(self.inputs["social_count"].get(), "Social count")
        social_radius = self.social_radius_setting
        if social_count:
            social_radius = _positive(self.inputs["social_radius"].get(), "Social radius")

        retreat_distance = DEFAULT_RETREAT_DISTANCE

        if maintain_distance:
            retreat_distance = _positive(self.inputs["retreat_distance"].get(), "Retreat distance")

        self.skills.commit_conditions()
        self.buffs.commit_conditions()
        self._persist_farm_settings()

        return FarmProfile(
            target_ids=targets,
            radius=radius,
            duration=None,
            kill_limit=None,
            rest_threshold=rest_threshold,
            boundary=boundary,
            maintain_distance=maintain_distance,
            retreat_distance=retreat_distance,
            mp_rest_threshold=mp_rest_threshold,
            monster_z_tolerance=monster_z_tolerance,
            aggro_range=aggro_range,
            social_radius=social_radius,
            social_count=social_count,
            recenter_while_idle=self.recenter_while_idle.get(),
            panic_hp_threshold=panic_hp_threshold,
            skill_priority=self.skills.priority,
            skill_conditions=dict(self.skills.conditions),
            buff_priority=self.buffs.priority,
            buff_conditions=dict(self.buffs.conditions),
        )

    def _set_status(self, status: str, style: str = "State.TLabel") -> None:
        self.status.set(status)
        self.badge.configure(style=style)

    def _read_panic_threshold(self) -> float | None:
        enabled = getattr(self, "panic_enabled", None)
        entry = self.inputs.get("panic_below")
        if enabled is None or entry is None or not enabled.get():
            return None

        return _panic_percent(entry.get()) / 100

    def _set_controls(self, running: bool) -> None:
        editing_route = self.manual_path_name is not None
        editing_profile = not editing_route and (not running or (self.ready_to_farm and self.recording is None))
        self.start_button.configure(state="normal" if editing_profile else "disabled")
        stop_text = "Cancel edit" if editing_route else (
            "Detach" if ((self.ready_to_farm or self.status.get() == "Panic") and self.recording is None) else "Stop"
        )
        self.stop_button.configure(state="normal" if running else "disabled", text=stop_text)
        self.distance_button.configure(state="normal" if editing_profile else "disabled")
        self.recenter_button.configure(state="normal" if editing_profile else "disabled")
        self.panic_button.configure(state="normal" if editing_profile else "disabled")
        self.script_choice.configure(state="readonly" if editing_profile else "disabled")
        self.refresh_scripts_button.configure(state="normal" if editing_profile else "disabled")
        self.locate_button.configure(state="disabled" if running else "normal")

        for entry in self.inputs.values():
            entry.configure(state="normal" if editing_profile else "disabled")

        self.area_map.set_locked(not editing_profile)
        self.skills.set_editable(editing_profile)
        self.buffs.set_editable(editing_profile)
        self._area_changed()
        self._update_retreat_distance()
        self._update_panic_threshold()
        self._update_path_controls()

    def _refresh_scripts(self) -> None:
        selected = self.script_name.get()
        self.saved_scripts = load_scripts()
        values = (NO_SCRIPT, *self.saved_scripts)
        self.script_choice.configure(values=values)

        if selected not in values:
            self.script_name.set(NO_SCRIPT)

    def _selected_script(self) -> Path | None:
        if self.script_name.get() == NO_SCRIPT:
            return None

        return self.saved_scripts.get(self.script_name.get())

    def _path_controls(self) -> None:
        bar = self.route_map.toolbar
        self.record_path_button = ttk.Button(bar, text="Record path", command=self._toggle_path_recording,
                                             style="MapToolbar.TButton")
        self.record_path_button.pack(side="left", padx=(5, 0))
        self.new_path_button = ttk.Button(bar, text="Draw route", command=self._start_manual_path,
                                          style="MapToolbar.TButton")
        self.new_path_button.pack(side="left", padx=(5, 0))
        self.edit_path_button = ttk.Button(bar, text="Edit", command=self._edit_manual_path,
                                           style="MapToolbar.TButton")
        self.edit_path_button.pack(side="left", padx=(5, 0))
        self.path_choice = ttk.Combobox(bar, textvariable=self.path_name, width=14)
        self.path_choice.pack(side="left", padx=5, fill="x", expand=True)
        self.path_choice.bind("<<ComboboxSelected>>", self._show_selected_path)
        self.reverse_path_button = ttk.Checkbutton(bar, text="Reverse", variable=self.reverse_path,
                                                   command=self._show_selected_path)
        self.reverse_path_button.pack(side="left", padx=(0, 5))
        self.replay_path_button = ttk.Button(bar, text="Replay path", command=self._toggle_path_replay,
                                             style="MapToolbar.TButton")
        self.replay_path_button.pack(side="right")

        self.path_editor_bar = ttk.Frame(self.route_map, style="Panel.TFrame")
        self.save_drawn_path_button = ttk.Button(
            self.path_editor_bar,
            text="Save route",
            command=self._save_manual_path,
            style="MapToolbar.TButton",
        )
        self.save_drawn_path_button.pack(side="left")
        self.cancel_drawn_path_button = ttk.Button(
            self.path_editor_bar,
            text="Cancel",
            command=self._cancel_manual_path,
            style="MapToolbar.TButton",
        )
        self.cancel_drawn_path_button.pack(side="left", padx=5)
        self.undo_drawn_path_button = ttk.Button(
            self.path_editor_bar,
            text="Undo",
            command=self.route_map.undo_path_point,
            style="MapToolbar.TButton",
        )
        self.undo_drawn_path_button.pack(side="left")
        self.clear_drawn_path_button = ttk.Button(
            self.path_editor_bar,
            text="Clear",
            command=self.route_map.clear_path_points,
            style="MapToolbar.TButton",
        )
        self.clear_drawn_path_button.pack(side="left", padx=5)
        self.replace_waypoint_button = ttk.Button(
            self.path_editor_bar,
            text="Replace with character position",
            command=self._replace_manual_waypoint,
            style="MapToolbar.TButton",
        )
        self.replace_waypoint_button.pack(side="right")
        self._show_selected_path()

    def _update_path_controls(self) -> None:
        recording = self.recording is not None
        manual_editing = self.manual_path_name is not None
        browsing = not (recording or manual_editing or self.replaying)
        has_path = self.path_name.get() in self.saved_paths
        route = self.saved_routes.get(self.path_name.get())
        needs_calibration = bool(route and route.manually_created and not route.calibrated)
        can_start = self.ready_to_farm and self.route_map.position is not None and not self.closing
        can_modify = not self.closing and (self.worker is None or self.ready_to_farm)
        self.record_path_button.configure(text="Stop recording" if recording else "Record path",
                                          state="normal" if recording or (can_start and browsing) else "disabled")
        self.new_path_button.configure(state="normal" if can_modify and browsing else "disabled")
        can_edit = can_modify and browsing and bool(route and route.manually_created)
        self.edit_path_button.configure(state="normal" if can_edit else "disabled")
        self.path_choice.configure(values=tuple(self.saved_paths),
                                   state="readonly" if self.saved_paths and browsing else "disabled")
        can_reverse = has_path and browsing and not needs_calibration
        self.reverse_path_button.configure(state="normal" if can_reverse else "disabled")
        can_replay = can_start and browsing and has_path
        replay_enabled = can_replay or (self.replaying and self.status.get() in {"Replaying", "Calibrating"})
        replay_text = "Calibrate route" if needs_calibration else "Replay path"
        self.replay_path_button.configure(text="Stop replay" if self.replaying else replay_text,
                                          state="normal" if replay_enabled else "disabled")

        if manual_editing:
            if not self.path_editor_bar.winfo_manager():
                self.path_editor_bar.pack(before=self.route_map.canvas, fill="x", pady=(0, 8))
        else:
            self.path_editor_bar.pack_forget()

        selected = self.route_map.selected_waypoint is not None
        has_points = bool(self.manual_path_points)
        self.save_drawn_path_button.configure(state="normal" if len(self.manual_path_points) >= 2 else "disabled")
        self.undo_drawn_path_button.configure(state="normal" if has_points else "disabled")
        self.clear_drawn_path_button.configure(state="normal" if has_points else "disabled")
        can_replace = selected and self.ready_to_farm and self.route_map.position is not None
        self.replace_waypoint_button.configure(state="normal" if can_replace else "disabled")

    def _manual_path_changed(self, points: tuple[Position, ...], _selected: int | None) -> None:
        self.manual_path_points = points
        self._update_path_controls()

    def _start_manual_path(self) -> None:
        if self.manual_path_name is not None or self.recording is not None or self.replaying:
            return

        names = {name.casefold() for name in self.saved_paths}
        number = 1
        while f"route {number}" in names:
            number += 1

        name = simpledialog.askstring("Draw route", "Route name", initialvalue=f"Route {number}", parent=self.root)
        if not name or not name.strip() or self.closing:
            return

        name = name.strip()
        if name.casefold() in names:
            self.notice.set("A route with that name already exists.")

            return

        self._begin_manual_path_edit(name, ())

    def _edit_manual_path(self, name: str | None = None, selected: int | None = None) -> None:
        route_name = name or self.path_name.get()
        route = self.saved_routes.get(route_name)
        if route is None or not route.manually_created:
            return

        self._begin_manual_path_edit(
            route_name,
            route.points,
            selected,
            calibration_index=route.calibration_index,
        )

    def _begin_manual_path_edit(self, name: str, points: tuple[Position, ...],
                                selected: int | None = None, *, calibration_index: int = 0) -> None:
        self.manual_path_name = name
        self.manual_path_points = points
        self.manual_path_original_points = points
        self.manual_path_calibration_index = calibration_index
        self.path_name.set(name)
        self.reverse_path.set(False)
        self.route_map.begin_path_edit(points)
        if selected is not None:
            self.route_map.select_path_waypoint(selected)

        self._set_status("Editing route", "Active.State.TLabel")
        self.notice.set("Click the map to add waypoints, or drag an existing waypoint.")
        self._set_controls(self.worker is not None)

    def _save_manual_path(self) -> None:
        name = self.manual_path_name
        points = self.manual_path_points
        if name is None or len(points) < 2:
            return

        calibration_index = min(self.manual_path_calibration_index, len(points))
        if points[:calibration_index] != self.manual_path_original_points[:calibration_index]:
            calibration_index = 0

        route = SavedRoute(
            points,
            manually_created=True,
            calibrated=False,
            calibration_index=calibration_index,
        )
        self.saved_routes[name] = route
        self.saved_paths[name] = points
        self.path_name.set(name)
        self.reverse_path.set(False)

        try:
            save_path(
                name,
                points,
                manually_created=True,
                calibrated=False,
                calibration_index=calibration_index,
            )
        except OSError as error:
            message = f"Kept {name} for this session. Could not save it to disk. {error}"
        else:
            message = f"Saved {name} with {len(points)} waypoints. First replay will calibrate Z."

        self._end_manual_path_edit()
        self._append_log(message)
        self.notice.set(message)

    def _cancel_manual_path(self) -> None:
        if self.manual_path_name is None:
            return

        self._end_manual_path_edit()
        self.notice.set("Route edits discarded.")

    def _end_manual_path_edit(self) -> None:
        self.manual_path_name = None
        self.manual_path_points = ()
        self.manual_path_original_points = ()
        self.manual_path_calibration_index = 0
        self.route_map.end_path_edit()
        self._show_selected_path()
        self._set_status("Ready" if self.ready_to_farm else "Idle", "Active.State.TLabel")
        self._set_controls(self.worker is not None)

    def _replace_manual_waypoint(self) -> None:
        position = self.route_map.position
        if not self.ready_to_farm or position is None or not self.route_map.replace_selected_path_point(position):
            self.notice.set("Select a waypoint and locate the character before replacing it.")

            return

        self.notice.set("Replaced the selected waypoint with the current character position.")

    def _selected_path(self) -> tuple[Position, ...]:
        points = self.saved_paths.get(self.path_name.get(), ())

        return points[::-1] if self.reverse_path.get() else points

    def _show_selected_path(self, _event: tk.Event | None = None) -> None:
        route = self.saved_routes.get(self.path_name.get())
        if route is not None and route.manually_created and not route.calibrated:
            self.reverse_path.set(False)

        self.route_map.set_path(self._selected_path())
        self._update_path_controls()

    def _toggle_path_recording(self) -> None:
        if self.recording is not None:
            self._finish_path_recording()

            return

        if self.manual_path_name is not None or not self.ready_to_farm or self.route_map.position is None:
            return

        names = {name.casefold() for name in self.saved_paths}
        number = 1
        while f"path {number}" in names:
            number += 1

        name = simpledialog.askstring("Record path", "Path name", initialvalue=f"Path {number}", parent=self.root)
        if not name or not name.strip() or not self.ready_to_farm or self.closing:
            return

        name = name.strip()
        if name.casefold() in names:
            self.notice.set("A path with that name already exists.")

            return

        self.recording_name = name
        self.recording = [self.route_map.position]
        self.recording_started = datetime.now(UTC)
        self.route_map.set_path(self.recording)
        self._set_status("Recording", "Active.State.TLabel")
        self.notice.set("Walk in C1, then choose Stop recording.")
        self._append_log(f"Recording path {name}.")
        self._set_controls(True)

    def _finish_path_recording(self, reason: str = "") -> None:
        points = simplify_path(self.recording or ())
        name = self.recording_name
        self.recording = None
        self.recording_started = None

        if len(points) >= 2:
            self.saved_routes[name] = SavedRoute(points)
            self.saved_paths[name] = points
            self.path_name.set(name)
            self.reverse_path.set(False)

            try:
                save_path(name, points)
            except OSError as error:
                message = f"Kept {name} for this session. Could not save it to disk. {error}"
            else:
                message = f"Saved {name} with {len(points)} waypoints."
        else:
            message = "Walk a short distance before saving a path."

        if self.ready_to_farm:
            self._set_status("Ready", "Active.State.TLabel")

        if reason:
            message = f"{reason} {message}"

        self._append_log(message)
        self.notice.set(message)
        self._show_selected_path()
        self._set_controls(self.worker is not None)

    def _record_path_position(self, event: RunClientEvent) -> None:
        samples = self.recording
        if samples is None or self.recording_started is None or event.timestamp < self.recording_started:
            return

        if event.name == "die":
            self._finish_path_recording("Recording stopped when the character died.")

            return

        if event.name != "position":
            return

        raw = event.payload["position"]
        point = Position(round(raw["x"]), round(raw["y"]), round(raw["z"]))
        distance = waypoint_distance(samples[-1], point)
        if distance > MAX_LEG_DISTANCE:
            self._finish_path_recording("Recording stopped at a position jump.")
        elif distance >= SAMPLE_DISTANCE:
            samples.append(point)

    def _toggle_path_replay(self) -> None:
        if self.replaying:
            self._stop()

            return

        name = self.path_name.get()
        route = self.saved_routes.get(name)
        points = self._selected_path()
        if (not self.ready_to_farm or self.recording is not None or self.manual_path_name is not None
                or route is None or not points):
            return

        calibrate = route.manually_created and not route.calibrated
        if calibrate:
            self.reverse_path.set(False)
            points = route.points

        try:
            z_tolerance = _nonnegative(self.inputs["monster_z_tolerance"].get(), "Monster Z tolerance")
            panic_hp_threshold = self._read_panic_threshold()
        except ValueError as error:
            message = str(error)
            self.notice.set(message[0].upper() + message[1:])

            return

        self.ready_to_farm = False
        self.replaying = True
        self.notice.set("")
        self._set_status("Calibrating" if calibrate else "Replaying", "Active.State.TLabel")
        self._set_controls(True)
        replay_name = name if calibrate or not self.reverse_path.get() else f"{name} (reverse)"
        if calibrate and route.calibration_index:
            self.worker.begin_replay(
                replay_name,
                points,
                z_tolerance,
                calibrate=True,
                calibration_index=route.calibration_index,
                panic_hp_threshold=panic_hp_threshold,
            )
        elif panic_hp_threshold is None:
            self.worker.begin_replay(replay_name, points, z_tolerance, calibrate=calibrate)
        else:
            self.worker.begin_replay(
                replay_name,
                points,
                z_tolerance,
                calibrate=calibrate,
                panic_hp_threshold=panic_hp_threshold,
            )

    def _update_retreat_distance(self) -> None:
        enabled = self.maintain_distance.get() and not self.distance_button.instate(("disabled",))
        self.inputs["retreat_distance"].configure(state="normal" if enabled else "disabled")

    def _distance_changed(self) -> None:
        self._update_retreat_distance()
        self._persist_farm_settings()

    def _update_panic_threshold(self) -> None:
        enabled = self.panic_enabled.get() and not self.panic_button.instate(("disabled",))
        self.inputs["panic_below"].configure(state="normal" if enabled else "disabled")

    def _panic_changed(self) -> None:
        self._update_panic_threshold()
        self._persist_farm_settings()

    def _persist_farm_settings(self, _event: tk.Event | None = None) -> None:
        try:
            retreat_distance = int(self.inputs["retreat_distance"].get())
        except ValueError:
            retreat_distance = self.retreat_distance_setting

        if 1 <= retreat_distance <= 2_147_483_647:
            self.retreat_distance_setting = retreat_distance

        try:
            monster_z_tolerance = int(self.inputs["monster_z_tolerance"].get())
        except ValueError:
            monster_z_tolerance = self.monster_z_tolerance_setting

        if 0 <= monster_z_tolerance <= 2_147_483_647:
            self.monster_z_tolerance_setting = monster_z_tolerance

        try:
            aggro_range = int(self.inputs["aggro_range"].get())
        except ValueError:
            aggro_range = self.aggro_range_setting

        if 1 <= aggro_range <= 2_147_483_647:
            self.aggro_range_setting = aggro_range

        try:
            radius = int(self.inputs["radius"].get())
        except ValueError:
            radius = self.radius_setting

        if 1 <= radius <= 2_147_483_647:
            self.radius_setting = radius

        with suppress(ValueError):
            self.rest_below_setting = _rest_percent(self.inputs["rest"].get(), "HP", minimum=1)

        with suppress(ValueError):
            self.rest_mp_below_setting = _rest_percent(self.inputs["mp_rest"].get(), "MP", minimum=0)

        with suppress(ValueError):
            self.social_radius_setting = _positive(self.inputs["social_radius"].get(), "Social radius")

        with suppress(ValueError):
            self.social_count_setting = _nonnegative(self.inputs["social_count"].get(), "Social count")

        with suppress(ValueError):
            self.panic_below_setting = _panic_percent(self.inputs["panic_below"].get())

        try:
            _save_farm_settings(
                self.maintain_distance.get(),
                self.retreat_distance_setting,
                monster_z_tolerance=self.monster_z_tolerance_setting,
                aggro_range=self.aggro_range_setting,
                radius=self.radius_setting,
                recenter_while_idle=self.recenter_while_idle.get(),
                social_settings=(self.social_radius_setting, self.social_count_setting),
                rest_settings=(self.rest_below_setting, self.rest_mp_below_setting),
                panic_settings=(self.panic_enabled.get(), self.panic_below_setting),
                skill_priorities=self.skill_priorities,
                skill_conditions=self.skill_conditions,
                buff_priorities=self.buff_priorities,
                buff_conditions=self.buff_conditions,
            )
        except OSError:
            pass

    def _targets_changed(self, selected: frozenset[int]) -> None:
        if self.worker is not None and not self.locating and not self.ready_to_farm:
            self.worker.set_targets(selected)

    def _skills_changed(self, character: str, priority: tuple[int, ...], *, buff: bool = False) -> None:
        priorities = self.buff_priorities if buff else self.skill_priorities
        priorities[character.casefold()] = priority
        self._persist_farm_settings()

    def _skill_conditions_changed(self, character: str, conditions: dict[int, SkillConditions], *, buff: bool = False) -> None:
        rules = self.buff_conditions if buff else self.skill_conditions
        rules[character.casefold()] = dict(conditions)
        self._persist_farm_settings()

    def _area_changed(self) -> None:
        disabled = (self.worker is not None and not self.ready_to_farm) or self.area_map.boundary is not None

        self.inputs["radius"].configure(state="disabled" if disabled else "normal")

    def _reset_vitals(self) -> None:
        self._show_snapshot(RunSnapshot(level=0, hp=0, max_hp=0, mp=0, max_mp=0))

    def _show_attackers(self, attackers: tuple[tuple[str, Position], ...]) -> None:
        counts = Counter(name for name, _ in attackers)
        names = ", ".join(name if count == 1 else f"{name} ×{count}" for name, count in counts.items())
        status = f"Recent attackers ({len(attackers)}): {names}" if attackers else "Recent attackers: none"
        self.attacker_status.set(status)
        self.attacker_label.configure(style="Notice.TLabel" if attackers else "Muted.TLabel")

    def _show_snapshot(self, snapshot: RunSnapshot) -> None:
        self.level.set(f"Level {snapshot.level}" if snapshot.level else "Level —")
        self.health.set(f"HP {snapshot.hp:,} / {snapshot.max_hp:,}" if snapshot.max_hp else "HP —")
        self.mana.set(f"MP {snapshot.mp:,} / {snapshot.max_mp:,}" if snapshot.max_mp else "MP —")
        if snapshot.experience is None or snapshot.experience_per_hour is None:
            self.experience_rate.set("EXP — · —/hour")
        else:
            self.experience_rate.set(
                f"EXP {snapshot.experience:,} · {snapshot.experience_per_hour:,.0f}/hour",
            )

        self.hp_bar.configure(maximum=max(1, snapshot.max_hp), value=snapshot.hp)
        self.mp_bar.configure(maximum=max(1, snapshot.max_mp), value=snapshot.mp)
        self._show_attackers(snapshot.attackers)
        self.inventory_tab.observe(snapshot.character_name, snapshot.inventory, snapshot.inventory_names)

        if snapshot.position is not None:
            character_key = snapshot.character_name.casefold()
            self.skills.observe(snapshot.character_name, snapshot.combat_skills,
                                self.skill_priorities.get(character_key, ()), self.skill_conditions.get(character_key))
            self.buffs.observe(snapshot.character_name, snapshot.combat_skills,
                                self.buff_priorities.get(character_key, ()), self.buff_conditions.get(character_key))
            attackers = tuple(position for _, position in snapshot.attackers)
            for map_view in (self.area_map, self.route_map):
                map_view.update_world(snapshot.position, snapshot.mobs, snapshot.monster_z_tolerance,
                                      attackers=attackers)

            self.targets.observe(
                snapshot.npc_counts,
                snapshot.npc_names,
                snapshot.npc_levels,
                snapshot.npc_ids,
                behaviors=snapshot.npc_behaviors,
                reset=self.refresh_targets,
            )
            self.refresh_targets = False

    def _close_session_logs(self) -> None:
        logs = self.session_logs
        self.session_logs = None

        if logs is not None:
            with suppress(OSError):
                logs.close()

    def _write_session_log(self, stream: str, line: str) -> None:
        if self.session_logs is None:
            return

        try:
            self.session_logs.write(stream, line)
        except OSError as error:
            self._close_session_logs()
            self._append_log(f"Could not write dashboard logs ({error}).", "error")

    def _append_log(self, message: str, tag: str = "", *, timestamp: datetime | None = None) -> None:
        timestamp = timestamp or datetime.now(UTC)
        follow = self.log.yview()[1] >= 0.999
        self.log.configure(state="normal")
        self.log.insert("end", timestamp.astimezone().strftime("%H:%M:%S  "), "time")
        self.log.insert("end", f"{message}\n", tag)

        if int(self.log.index("end-1c").split(".")[0]) > 1000:
            self.log.delete("1.0", "2.0")

        self.log.configure(state="disabled")

        if follow:
            self.log.see("end")

        self._write_session_log("activity", f"{timestamp.isoformat(timespec='milliseconds')}  {message}")

    def _append_event(self, event: RunClientEvent) -> None:
        self._record_path_position(event)
        follow = self.event_log.yview()[1] >= 0.999
        self.event_log.configure(state="normal")
        self.event_log.insert("end", f"[{event.name}]\n")

        if int(self.event_log.index("end-1c").split(".")[0]) > 1000:
            self.event_log.delete("1.0", "2.0")

        self.event_log.configure(state="disabled")

        if follow:
            self.event_log.see("end")

        if self.session_logs is not None:
            self._write_session_log("events", json.dumps({
                "timestamp": event.timestamp.isoformat(timespec="milliseconds"),
                "event": event.name,
                "payload": event.payload,
            }, separators=(",", ":")))

    def _alert_human_check(self, event: RunClientEvent) -> None:
        now = monotonic()
        if now - self.last_human_check_alert_at < 10:
            return

        self.last_human_check_alert_at = now
        kinds = {
            "captcha-challenge": "CAPTCHA challenge",
            "dialog-box": "Dialog box",
            "html-dialog": "HTML dialog",
        }
        kind = kinds[event.name]
        message = f"{kind} detected. Finishing defensive combat, then disconnecting."
        self._set_status("Human check", "Error.State.TLabel")
        self.notice.set(message)
        self._append_log(message, "error", timestamp=event.timestamp)

        for delay in (0, 2_000, 4_000):
            self.root.after(delay, lambda: winsound.MessageBeep(winsound.MB_ICONEXCLAMATION))

    def _alert_client_action_stall(self, event: RunClientEvent) -> None:
        now = monotonic()
        if now - self.last_client_action_alert_at < 10:
            return

        self.last_client_action_alert_at = now
        self.ready_to_farm = False
        message = "Client stopped accepting actions. Bring the Lineage window to the foreground, then start again."
        self._set_status("Client stalled", "Error.State.TLabel")
        self.notice.set(message)
        self._append_log(message, "error", timestamp=event.timestamp)

        for delay in (0, 2_000, 4_000):
            self.root.after(delay, lambda: winsound.MessageBeep(winsound.MB_ICONEXCLAMATION))

    def _alert_panic(self, event: RunPanic) -> None:
        self.ready_to_farm = False
        self.replaying = False
        message = (
            f"PANIC: HP is {event.hp:,}/{event.max_hp:,}, below {event.threshold_percent}%. "
            "Fleeing while requesting an emergency return to character selection."
        )
        self._set_status("Panic", "Error.State.TLabel")
        self.notice.set(message)
        self._append_log(message, "error")
        self._set_controls(True)

        for delay in (0, 2_000, 4_000):
            self.root.after(delay, lambda: winsound.MessageBeep(winsound.MB_ICONHAND))

    def _clear_events(self) -> None:
        self.event_log.configure(state="normal")
        self.event_log.delete("1.0", "end")
        self.event_log.configure(state="disabled")

    def _start(self, *, locate_only: bool = False) -> None:
        try:
            profile = None if locate_only else self._read_profile()
        except ValueError as error:
            message = str(error)
            self.notice.set(message[0].upper() + message[1:])

            return

        self.notice.set("")
        self.locating = locate_only
        script_path = None if locate_only else self._selected_script()

        if not locate_only:
            self.report = None
            self.copy_button.configure(state="disabled", text="Copy report")
            self.log.configure(state="normal")
            self.log.delete("1.0", "end")
            self.log.configure(state="disabled")
            self._reset_vitals()

        if self.ready_to_farm and profile is not None:
            self.ready_to_farm = False
            self.worker.begin_farming(profile, script_path)
            self._set_status("Farming", "Active.State.TLabel")
            self._set_controls(True)

            return

        self.refresh_targets = True
        self._clear_events()
        self._set_status("Locating" if locate_only else "Connecting", "Active.State.TLabel")

        try:
            self.session_logs = SessionLogs(DASHBOARD_LOG_DIRECTORY)
        except OSError as error:
            self._append_log(f"Could not open dashboard logs ({error}).", "error")
        else:
            self._append_log(f"Saving Activity and Logs to {self.session_logs.directory}")

        self._append_log("Attaching to C1…")

        try:
            self.worker = RunWorker(profile, script_path)
        except RuntimeError as error:
            self._finish(RunFinished(error=str(error)))

            return

        self._set_controls(True)
        self.root.after(100, self._poll)

    def _poll(self) -> None:
        while True:
            try:
                event = self.worker.events.get_nowait()
            except Empty:
                break

            if isinstance(event, RunFinished):
                self._finish(event)

                return

            if isinstance(event, RunWaiting):
                if not self.closing and self.status.get() not in {"Stopping", "Detaching"}:
                    self._set_status("Enter world", "Active.State.TLabel")
                    self.notice.set("Enter the world in C1.")

                continue

            if isinstance(event, RunCalibrationProgress):
                route = SavedRoute(
                    event.points,
                    manually_created=True,
                    calibrated=False,
                    calibration_index=event.next_waypoint,
                )
                self.saved_routes[event.route] = route
                self.saved_paths[event.route] = route.points

                try:
                    save_path(
                        event.route,
                        route.points,
                        manually_created=True,
                        calibrated=False,
                        calibration_index=route.calibration_index,
                    )
                except OSError as error:
                    self._append_log(f"Could not checkpoint route calibration. {error}", "error")

                continue

            if isinstance(event, RunReady):
                if self.closing or self.status.get() == "Detaching":
                    continue

                self.ready_to_farm = True
                self.locating = False
                self.replaying = False
                self.notice.set("")

                if event.replay_result is not None:
                    route_name = event.replay_route
                    if event.calibrated_points is not None and route_name is not None:
                        route = SavedRoute(event.calibrated_points, manually_created=True, calibrated=True)
                        self.saved_routes[route_name] = route
                        self.saved_paths[route_name] = route.points
                        self.path_name.set(route_name)
                        self.reverse_path.set(False)

                        try:
                            save_path(route_name, route.points, manually_created=True, calibrated=True)
                        except OSError as error:
                            message = (
                                f"Route calibrated for this session, but could not save it to disk. {error}"
                            )
                        else:
                            message = f"Route calibration finished · {event.replay_result}"

                        self._set_status("Ready", "Active.State.TLabel")
                        self._append_log(message)
                        self.notice.set(message)
                        self._show_selected_path()
                    elif event.failed_waypoint is not None and route_name is not None:
                        message = (
                            f"Route calibration stopped · {event.replay_result}. "
                            "Replace the selected waypoint with the current character position, then save."
                        )
                        self._append_log(message, "error")
                        self._edit_manual_path(route_name, event.failed_waypoint)
                        self.notice.set(message)
                    else:
                        message = f"Path replay finished · {event.replay_result}"
                        self._set_status("Ready", "Active.State.TLabel")
                        self._append_log(message)
                        self.notice.set(message)
                elif event.report is None:
                    self._set_status("Ready", "Active.State.TLabel")
                    self.area_map.show_location()
                    self.route_map.show_location()
                else:
                    self._show_report(event.report)

                self._set_controls(True)

                continue

            if isinstance(event, RunClientEvent):
                if event.name in {"captcha-challenge", "dialog-box", "html-dialog"}:
                    self._alert_human_check(event)
                elif event.name == "client-action-stalled":
                    self._alert_client_action_stall(event)

                self._append_event(event)

                continue

            if isinstance(event, RunPanic):
                self._alert_panic(event)

                continue

            if isinstance(event, RunPanicResumed):
                self.notice.set("")
                self._set_status("Farming", "Active.State.TLabel")
                self._set_controls(True)

                continue

            if isinstance(event, RunMovementCalibration):
                if event.ready:
                    self.notice.set("")
                    self._set_status("Locating" if self.locating else "Farming", "Active.State.TLabel")
                    self._append_log("Movement calibrated.", "result")
                else:
                    self._set_status("Calibrate", "Error.State.TLabel")
                    self.notice.set(
                        "Movement is not calibrated. Click nearby ground once in Lineage II. "
                        "Farming will not start until calibration is confirmed."
                    )
                    self._append_log("Movement calibration required; farming is paused.", "error")

                continue

            if isinstance(event, RunSnapshot):
                if self.status.get() in {"Enter world", "Connecting"} and not self.locating:
                    self._set_status("Farming", "Active.State.TLabel")
                    self.notice.set("")

                self._show_snapshot(event)
            elif isinstance(event, RunActivity):
                self._append_log(event.message, timestamp=event.timestamp)

        self.root.after(100, self._poll)

    def _stop(self) -> None:
        status = self.status.get()

        if self.worker is None or status in {"Stopping", "Detaching"}:
            return

        if self.recording is not None:
            self._finish_path_recording()

            return

        if self.manual_path_name is not None:
            self._cancel_manual_path()

            return

        detaching = self.ready_to_farm or status not in {"Farming", "Replaying", "Calibrating"}
        self.ready_to_farm = False
        self._set_controls(True)
        self._set_status("Detaching" if detaching else "Stopping", "Active.State.TLabel")
        self.notice.set("")
        self.stop_button.configure(state="disabled")

        if detaching:
            self.worker.detach()
        else:
            self._append_log("Stop requested.")
            self.worker.stop_operation()

    def _finish(self, event: RunFinished) -> None:
        self.worker = None
        locating = self.locating
        detaching = self.status.get() == "Detaching"
        self.locating = False
        self.ready_to_farm = False
        self.replaying = False
        if self.recording is not None:
            self._finish_path_recording()

        if self.manual_path_name is not None:
            self._end_manual_path_edit()

        self.skills.observe("", None, ())
        self.buffs.observe("", None, ())
        self.inventory_tab.observe("", (), ())

        if self.closing:
            if event.error:
                self._append_log(event.error, "error")

            self._append_log("Dashboard closed.")
        else:
            self._show_attackers(())
            self.area_map.clear_attackers()
            self.route_map.clear_attackers()
            self._set_controls(False)

            if event.error:
                self._set_status("Error", "Error.State.TLabel")
                self._append_log(event.error, "error")
                self.notice.set(event.error)
            elif detaching:
                self._set_status("Idle")
                self._append_log("Detached from the game window.", "result")
            elif locating:
                self._set_status("Stopped")
                self._append_log("Character lookup stopped.", "result")
            elif event.report is None:
                self._set_status("Stopped")
                self._append_log("Stopped before farming began.", "result")
            else:
                self._show_report(event.report)

        self._close_session_logs()

        if self.closing:
            self.root.destroy()

    def _show_report(self, report: FarmReport) -> None:
        self.report = report
        reason = report.stop_reason

        if reason in {"kill limit", "time limit"} or reason.startswith("script completed"):
            self._set_status("Complete", "Active.State.TLabel")
        elif reason == "stopped by operator":
            self._set_status("Stopped")
        else:
            self._set_status("Ended", "Error.State.TLabel")
            self.notice.set(reason[0].upper() + reason[1:] + ".")

        tag = "error" if self.status.get() == "Ended" else "result"
        self._append_log(f"Run finished · {reason}", tag)
        self.copy_button.configure(state="normal")

    def _copy_report(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(json.dumps(self.report.summary(), indent=2))
        self.copy_button.configure(text="Copied")

    def _close(self) -> None:
        self._persist_farm_settings()
        if self.recording is not None:
            self._finish_path_recording()

        if self.manual_path_name is not None:
            self._end_manual_path_edit()

        if self.worker is None:
            self.root.destroy()

            return

        self.closing = True
        self.worker.detach()


def main() -> None:
    root = tk.Tk()
    FarmWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
