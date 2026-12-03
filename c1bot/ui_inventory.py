"""Read-only inventory view for the attached character."""

import tkinter as tk
from collections import Counter
from dataclasses import dataclass
from tkinter import ttk


@dataclass(frozen=True, slots=True)
class InventoryRow:
    item_id: int
    name: str
    count: int


def inventory_rows(items: tuple[tuple[int, int], ...],
                   names: tuple[tuple[int, str], ...] = ()) -> tuple[InventoryRow, ...]:
    counts: Counter[int] = Counter()
    names_by_id = dict(names)

    for item_id, count in items:
        if item_id > 0 and count > 0:
            counts[item_id] += count

    return tuple(
        InventoryRow(item_id, names_by_id.get(item_id) or f"Item #{item_id}", count)
        for item_id, count in sorted(counts.items())
    )


class InventoryList(ttk.Frame):
    def __init__(self, parent: ttk.Frame) -> None:
        super().__init__(parent, style="Panel.TFrame", padding=14)
        self.character = ""
        self.items: tuple[InventoryRow, ...] = ()
        self.summary = tk.StringVar()

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        heading = ttk.Frame(self, style="Panel.TFrame")
        heading.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ttk.Label(heading, text="Inventory", style="Section.TLabel").pack(side="left")
        ttk.Label(heading, textvariable=self.summary, style="Muted.TLabel").pack(side="right")

        self.tree = ttk.Treeview(
            self,
            style="Targets.Treeview",
            columns=("item", "item_id", "quantity"),
            show="headings",
            selectmode="browse",
            height=10,
        )
        self.tree.heading("item", text="Item", anchor="w")
        self.tree.heading("item_id", text="Item ID")
        self.tree.heading("quantity", text="Quantity")
        self.tree.column("item", minwidth=160, width=260, anchor="w")
        self.tree.column("item_id", width=90, stretch=False, anchor="center")
        self.tree.column("quantity", width=110, stretch=False, anchor="e")
        self.tree.grid(row=1, column=0, sticky="nsew")

        self.scrollbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self.tree.yview,
            style="Activity.Vertical.TScrollbar",
        )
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

    def observe(self, character: str, items: tuple[tuple[int, int], ...],
                names: tuple[tuple[int, str], ...] = ()) -> None:
        rows = inventory_rows(items, names)

        if character == self.character and rows == self.items:
            return

        self.character = character
        self.items = rows
        self._refresh()

    def _refresh(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)

        for row in self.items:
            self.tree.insert(
                "",
                "end",
                iid=str(row.item_id),
                values=(row.name, f"{row.item_id:,}", f"{row.count:,}"),
            )

        item_types = len(self.items)
        total = sum(row.count for row in self.items)
        type_label = "type" if item_types == 1 else "types"
        self.summary.set(f"{item_types:,} {type_label} · {total:,} total" if self.items else "")

        if self.items:
            self.empty.place_forget()
        else:
            label = "Inventory is empty" if self.character else "Locate your character to see inventory"
            self.empty.configure(text=label)
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
