"""Select and order the attached character's skills."""

import tkinter as tk
from tkinter import ttk
from typing import Callable

from .world import CombatSkill, SkillConditions

CONDITIONS_HELP = "Leave a field blank to allow any value."


def _threshold(value: str, label: str) -> int | None:
    if not value.strip():
        return None

    try:
        percent = int(value)
    except ValueError:
        percent = -1

    if not 0 <= percent <= 100:
        raise ValueError(f"{label} must be a whole percentage from 0 to 100.")

    return percent


class SkillList(ttk.Frame):
    def __init__(self, parent, on_change: Callable[[str, tuple[int, ...]], None],
                 on_conditions_change: Callable[[str, dict[int, SkillConditions]], None], *, buff: bool = False) -> None:
        super().__init__(parent, style="Panel.TFrame", padding=14)
        self.on_change = on_change
        self.on_conditions_change = on_conditions_change
        self.buff = buff
        self.character = ""
        self.skills: tuple[CombatSkill, ...] | None = None
        self.priority: tuple[int, ...] = ()
        self.conditions: dict[int, SkillConditions] = {}
        self.condition_skill: int | None = None
        self.editable = True
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        ttk.Label(self, text="Buff Skills" if buff else "Combat skills", style="Section.TLabel").grid(
            row=0, column=0, sticky="w")
        self.status = ttk.Label(self, style="Muted.TLabel", wraplength=400)
        self.status.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 10))

        columns = ("name", "level", "mp", "range", "priority", "conditions")
        visible = tuple(column for column in columns if column != "range" or not buff)
        self.table = ttk.Treeview(self, columns=columns, show="headings", selectmode="browse",
                                  displaycolumns=visible, style="Targets.Treeview", height=6)
        for column, title, width in zip(columns, ("Skill", "Level", "MP", "Range", "Priority", "Conditions"),
                                        (130, 45, 40, 50, 60, 138)):
            self.table.heading(column, text=title)
            self.table.column(column, width=width, minwidth=width if column != "name" else 100,
                              stretch=column == "name", anchor="w" if column in ("name", "conditions") else "center")

        self.table.grid(row=2, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.table.yview)
        scrollbar.grid(row=2, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.bind("<<TreeviewSelect>>", self._selection_changed)
        self.table.bind("<space>", self._toggle)

        controls = ttk.Frame(self, style="Panel.TFrame")
        controls.grid(row=3, column=0, sticky="w", pady=(10, 0))
        self.toggle = ttk.Button(controls, text="Use skill", command=self._toggle)
        self.up = ttk.Button(controls, text="Move up", command=lambda: self._move(-1))
        self.down = ttk.Button(controls, text="Move down", command=lambda: self._move(1))
        for button in (self.toggle, self.up, self.down):
            button.pack(side="left", padx=(0, 6))

        editor = ttk.Frame(self, style="Panel.TFrame")
        editor.grid(row=4, column=0, columnspan=2, sticky="w", pady=(12, 0))
        self.enemy_hp = tk.StringVar(self)
        self.player_mp = tk.StringVar(self)
        self.condition_inputs = []
        fields = (("My MP above (%)", self.player_mp),)
        if not buff:
            fields = (("Enemy HP above (%)", self.enemy_hp), *fields)

        for column, (label, value) in enumerate(fields):
            ttk.Label(editor, text=label, style="Muted.TLabel").grid(row=0, column=column, sticky="w", padx=(0, 12))
            entry = ttk.Entry(editor, width=8, textvariable=value)
            entry.grid(row=1, column=column, sticky="w", padx=(0, 12))
            entry.bind("<Return>", self._save_conditions)
            self.condition_inputs.append(entry)

        self.save_conditions = ttk.Button(editor, text="Save conditions", command=self._save_conditions)
        self.save_conditions.grid(row=1, column=len(fields), sticky="w")
        self.condition_status = ttk.Label(editor, text=CONDITIONS_HELP, style="Muted.TLabel")
        self.condition_status.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        self._render()

    def observe(self, character: str, skills: tuple[CombatSkill, ...] | None, saved: tuple[int, ...],
                conditions: dict[int, SkillConditions] | None = None) -> None:
        if (character, skills) == (self.character, self.skills):
            return

        self.character = character
        self.skills = skills
        self.conditions = dict(conditions or {})
        self.condition_skill = None
        available = {skill.skill_id for skill in skills or ()}
        self.priority = tuple(skill_id for skill_id in saved if skill_id in available)
        self._render()

    def set_editable(self, editable: bool) -> None:
        self.editable = editable
        self._update_buttons()

    def _selected(self) -> int | None:
        selected = self.table.selection()

        return int(selected[0]) if selected else None

    def _render(self) -> None:
        selected = self.table.selection()
        self.table.delete(*self.table.get_children())
        ranks = {skill_id: index for index, skill_id in enumerate(self.priority, 1)}
        skills = sorted(self.skills or (), key=lambda skill: (ranks.get(skill.skill_id, float("inf")),
                                                             skill.name.casefold(), skill.skill_id))
        for skill in skills:
            mp_cost = skill.mp_cost if skill.mp_cost is not None else "—"
            cast_range = skill.cast_range if skill.cast_range is not None else "—"
            rule = self.conditions.get(skill.skill_id, SkillConditions())
            conditions = " · ".join(f"{label} > {percent}%" for label, percent in
                                    (("HP", rule.enemy_hp_above), ("MP", rule.player_mp_above)) if percent is not None)
            self.table.insert("", "end", iid=str(skill.skill_id), values=(
                skill.name, skill.level, mp_cost, cast_range, ranks.get(skill.skill_id, "—"), conditions or "—",
            ))

        if selected and self.table.exists(selected[0]):
            self.table.selection_set(selected[0])
            self.table.focus(selected[0])
            self.table.see(selected[0])

        if not self.character:
            message = "Locate a character to see their learned skills."
        elif self.skills is None:
            message = "Waiting for the character’s skill list."
        elif not skills:
            message = "This character has no enabled active skills."
        elif self.buff:
            message = "Selected skills are cast on your character when combat has ended and no monsters are attacking."
        elif self.priority:
            message = "Skills are tried in priority order. Basic attacks fill in when none are ready."
        else:
            message = "Select a skill and choose Use skill to add it to the priority list."

        self.status.configure(text=message)
        self._selection_changed()

    def _selection_changed(self, _event=None) -> None:
        selected = self._selected()
        if selected != self.condition_skill:
            self.condition_skill = selected
            rule = self.conditions.get(selected, SkillConditions())
            self.enemy_hp.set("" if rule.enemy_hp_above is None else str(rule.enemy_hp_above))
            self.player_mp.set("" if rule.player_mp_above is None else str(rule.player_mp_above))
            self.condition_status.configure(text=CONDITIONS_HELP, style="Muted.TLabel")

        self._update_buttons()

    def _update_buttons(self) -> None:
        selected = self._selected()
        index = self.priority.index(selected) if selected in self.priority else -1
        self.toggle.configure(text="Remove skill" if index >= 0 else "Use skill",
                              state="normal" if self.editable and selected is not None else "disabled")
        self.up.configure(state="normal" if self.editable and index > 0 else "disabled")
        self.down.configure(state="normal" if self.editable and 0 <= index < len(self.priority) - 1 else "disabled")

        editor_state = "normal" if self.editable and selected is not None else "disabled"
        for entry in self.condition_inputs:
            entry.configure(state=editor_state)

        self.save_conditions.configure(state=editor_state)

    def commit_conditions(self) -> None:
        skill_id = self.condition_skill
        if not self.editable or skill_id is None:
            return

        enemy_hp = None if self.buff else _threshold(self.enemy_hp.get(), "Enemy HP")
        rule = SkillConditions(enemy_hp, _threshold(self.player_mp.get(), "My MP"))
        empty = SkillConditions()
        if rule != self.conditions.get(skill_id, empty):
            if rule == empty:
                self.conditions.pop(skill_id, None)
            else:
                self.conditions[skill_id] = rule

            self.on_conditions_change(self.character, self.conditions)
            self._render()

        self.condition_status.configure(text=CONDITIONS_HELP, style="Muted.TLabel")

    def _save_conditions(self, _event=None) -> None:
        try:
            self.commit_conditions()
        except ValueError as error:
            self.condition_status.configure(text=str(error), style="Notice.TLabel")

    def _toggle(self, _event=None) -> None:
        selected = self._selected()
        if not self.editable or selected is None:
            return

        if selected in self.priority:
            self.priority = tuple(skill_id for skill_id in self.priority if skill_id != selected)
        else:
            self.priority += (selected,)

        self.on_change(self.character, self.priority)
        self._render()

    def _move(self, direction: int) -> None:
        selected = self._selected()
        if not self.editable or selected not in self.priority:
            return

        priority = list(self.priority)
        origin = priority.index(selected)
        destination = origin + direction
        if not 0 <= destination < len(priority):
            return

        priority[origin], priority[destination] = priority[destination], priority[origin]
        self.priority = tuple(priority)
        self.on_change(self.character, self.priority)
        self._render()
