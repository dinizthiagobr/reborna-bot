"""Editable selection of NPC types discovered near the character."""

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable

from .world import MonsterBehavior

FLAG_LABELS = {True: "Yes", False: "No", None: "—"}


@dataclass(frozen=True, slots=True)
class NpcDetails:
    name: str
    level: str
    aggro: str = "—"
    social: str = "—"


def display_details(npc_id: int, names: dict[int, str], levels: dict[int, int],
                    behavior: MonsterBehavior | None = None) -> NpcDetails:
    name = names.get(npc_id, f"NPC #{npc_id}")
    level = str(levels[npc_id]) if npc_id in levels else ""

    if behavior is None:
        return NpcDetails(name, level)

    return NpcDetails(name, level, FLAG_LABELS[behavior.aggro], FLAG_LABELS[behavior.social])


class TargetList(ttk.Frame):
    def __init__(self, parent: ttk.Frame, changed: Callable[[frozenset[int]], None]) -> None:
        super().__init__(parent, style="Panel.TFrame")
        self.selected: frozenset[int] = frozenset()
        self.changed = changed
        self.counts: dict[int, int] = {}
        self.names: dict[int, str] = {}
        self.levels: dict[int, int] = {}
        self.behaviors: dict[int, MonsterBehavior] = {}
        self.seen: set[int] = set()
        self.located = False
        self.pressed_row = ""
        self.summary = tk.StringVar()

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        heading = ttk.Frame(self, style="Panel.TFrame")
        heading.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 5))
        ttk.Label(heading, text="Targets", style="Section.TLabel").pack(side="left")
        ttk.Label(heading, textvariable=self.summary, style="Muted.TLabel").pack(side="right")

        self.tree = ttk.Treeview(self, style="Targets.Treeview", columns=("level", "nearby", "aggro", "social"),
                                 show="tree headings", selectmode="browse", height=2)
        self.tree.heading("#0", text="NPC", anchor="w")
        self.tree.heading("level", text="Level")
        self.tree.heading("nearby", text="Nearby")
        self.tree.heading("aggro", text="Aggro")
        self.tree.heading("social", text="Social")
        self.tree.column("#0", minwidth=125, width=154)
        self.tree.column("level", width=44, stretch=False, anchor="center")
        self.tree.column("nearby", width=56, stretch=False, anchor="center")
        self.tree.column("aggro", width=49, stretch=False, anchor="center")
        self.tree.column("social", width=49, stretch=False, anchor="center")
        self.tree.grid(row=1, column=0, sticky="nsew")
        self.tree.bind("<ButtonPress-1>", self._remember_row)
        self.tree.bind("<ButtonRelease-1>", self._click)
        self.tree.bind("<space>", self._press_space)

        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview,
                                       style="Activity.Vertical.TScrollbar")
        self.scrollbar.grid(row=1, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=self._scroll)
        self.empty = ttk.Label(self.tree, style="Targets.Empty.TLabel")
        self._refresh()

    def _scroll(self, first: str, last: str) -> None:
        self.scrollbar.set(first, last)

        if float(first) == 0 and float(last) == 1:
            self.scrollbar.grid_remove()
        else:
            self.scrollbar.grid()

    def observe(self, counts: tuple[tuple[int, int], ...], names: tuple[tuple[int, str], ...] = (),
                levels: tuple[tuple[int, int], ...] = (), npc_ids: tuple[int, ...] = (),
                *, behaviors: tuple[tuple[int, MonsterBehavior], ...] = (), reset: bool = False) -> None:
        observed = dict(counts)
        observed_names = dict(names)
        observed_levels = dict(levels)
        observed_behaviors = dict(behaviors)
        discovered = set(npc_ids)

        names_unchanged = all(self.names.get(npc_id) == name for npc_id, name in observed_names.items())
        levels_unchanged = all(
            self.levels.get(npc_id) == level for npc_id, level in observed_levels.items()
        )
        behaviors_unchanged = all(self.behaviors.get(npc_id) == behavior for npc_id, behavior in observed_behaviors.items())
        ids_unchanged = discovered <= self.seen
        if (self.located and not reset and observed == self.counts and names_unchanged
                and levels_unchanged and behaviors_unchanged and ids_unchanged):
            return

        if reset:
            self.seen.clear()
            self.names.clear()
            self.levels.clear()
            self.behaviors.clear()

        self.located = True
        self.counts = observed
        self.names.update(observed_names)
        self.levels.update(observed_levels)
        self.behaviors.update(observed_behaviors)
        self.seen.update(discovered)
        self._refresh()

    def _refresh(self) -> None:
        rows = {str(npc_id): display_details(npc_id, self.names, self.levels, self.behaviors.get(npc_id))
                for npc_id in self.seen | self.selected}

        for item in self.tree.get_children():
            if item not in rows:
                self.tree.delete(item)

        for index, item in enumerate(sorted(rows, key=lambda key: (rows[key].name.casefold(), int(key)))):
            npc_id = int(item)
            details = rows[item]
            check = "☑" if npc_id in self.selected else "☐"
            label = f"{check}  {details.name}"
            values = (details.level or "—", self.counts.get(npc_id, 0), details.aggro, details.social)

            if self.tree.exists(item):
                self.tree.item(item, text=label, values=values)
                self.tree.move(item, "", index)
            else:
                self.tree.insert("", index, iid=item, text=label, values=values)

        self.summary.set(f"{len(self.selected)} checked" if rows else "")

        if rows:
            self.empty.place_forget()
        else:
            label = "No attackable NPCs nearby" if self.located else "Locate your character to see nearby NPCs"
            self.empty.configure(text=label)
            self.empty.place(relx=0.5, rely=0.66, anchor="center")

    def _toggle(self, item: str) -> None:
        self.selected = self.selected ^ {int(item)}
        self.changed(self.selected)
        self._refresh()

    def _remember_row(self, event: tk.Event) -> None:
        self.pressed_row = (self.tree.identify_row(event.y)
                            if self.tree.identify_region(event.x, event.y) in {"tree", "cell"} else "")

    def _click(self, event: tk.Event) -> None:
        item = self.tree.identify_row(event.y)

        if item and item == self.pressed_row:
            self._toggle(item)

        self.pressed_row = ""

    def _press_space(self, event: tk.Event) -> str:
        item = self.tree.focus()

        if item:
            self._toggle(item)

        return "break"
