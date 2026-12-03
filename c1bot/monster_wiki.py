"""Cached C1 monster metadata for the C1 backend."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .world import MonsterBehavior

MONSTER_URL = "https://lineage2wiki.org/c1/monster/{npc_id}/"
CACHE_PATH = Path(__file__).resolve().parents[1] / ".l2c1" / "monsters.json"
CACHE_VERSION = 1
ITEM_PATH = re.compile(r"^/c1/item/(\d+)(?:/|$)")
MONSTER_STAT_LABELS = {"Level:", "Aggro:", "Social:"}
BEHAVIOR_VALUE = re.compile(r"^(yes|no)\b(?:\s*\[\s*(?:follow\s+)?range\s+(\d+(?:,\d{3})*)\s*\])?", re.IGNORECASE)


class MonsterWikiError(RuntimeError):
    """Lineage2Wiki did not provide usable C1 monster metadata."""


@dataclass(frozen=True, slots=True)
class MonsterDrop:
    item_id: int
    name: str
    chance: str
    quantity: str
    kind: str


@dataclass(frozen=True, slots=True)
class MonsterDetails:
    npc_id: int
    name: str
    level: int
    url: str
    drops: tuple[MonsterDrop, ...] = ()
    behavior: MonsterBehavior | None = None


class _MonsterPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.name = ""
        self.stats: dict[str, str] = {}
        self.drops: list[MonsterDrop] = []
        self._div_depth = 0
        self._name_depth: int | None = None
        self._label_depth: int | None = None
        self._pending_stat: tuple[str, int] | None = None
        self._stat_value_depth: int | None = None
        self._stat_value_parts: list[str] = []
        self._section_depth: int | None = None
        self._section_kind = ""
        self._row_depth: int | None = None
        self._row_kind = ""
        self._row_item_id: int | None = None
        self._row_item_name = ""
        self._row_text: list[str] = []
        self._item_link_depth: int | None = None

    @staticmethod
    def _attributes(attributes: list[tuple[str, str | None]]) -> dict[str, str]:
        return {name: value or "" for name, value in attributes}

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        values = self._attributes(attributes)

        if tag == "div":
            self._div_depth += 1
            classes = set(values.get("class", "").split())
            visibility = values.get("v-show", "")

            if "isShowingTab('drops')" in visibility:
                self._section_depth = self._div_depth
                self._section_kind = "drop"
            elif "isShowingTab('spoils')" in visibility:
                self._section_depth = self._div_depth
                self._section_kind = "spoil"

            if "drops_row" in classes and self._section_kind:
                self._row_depth = self._div_depth
                self._row_kind = self._section_kind
                self._row_item_id = None
                self._row_item_name = ""
                self._row_text = []

            if self._label_depth is None and self._stat_value_depth is None and "txt_monster_3" in classes:
                self._label_depth = self._div_depth
                self._pending_stat = None
            elif self._pending_stat and self._pending_stat[1] == self._div_depth and "text_item2" in classes:
                self._stat_value_depth = self._div_depth
                self._stat_value_parts = []

        if tag == "h1" and "txt_title_m3" in values.get("class", "").split():
            self._name_depth = self._div_depth

        if tag == "a" and self._row_depth is not None:
            match = ITEM_PATH.match(values.get("href", ""))
            if match:
                self._row_item_id = int(match.group(1))
                self._item_link_depth = self._div_depth

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._item_link_depth is not None:
            self._item_link_depth = None

        if tag == "h1" and self._name_depth is not None:
            self._name_depth = None

        if tag != "div":
            return

        if self._row_depth == self._div_depth:
            self._finish_row()
            self._row_depth = None

        if self._label_depth == self._div_depth:
            self._label_depth = None

        if self._stat_value_depth == self._div_depth and self._pending_stat is not None:
            label, _ = self._pending_stat
            self.stats.setdefault(label, " ".join(self._stat_value_parts))
            self._stat_value_depth = None
            self._pending_stat = None

        if self._pending_stat and self._div_depth < self._pending_stat[1]:
            self._pending_stat = None

        if self._section_depth == self._div_depth:
            self._section_depth = None
            self._section_kind = ""

        self._div_depth -= 1

    def handle_data(self, data: str) -> None:
        value = " ".join(data.split())
        if not value:
            return

        if self._name_depth is not None and not self.name:
            self.name = value

        if self._label_depth is not None and value in MONSTER_STAT_LABELS:
            self._pending_stat = (value, self._label_depth)
        elif self._stat_value_depth is not None:
            self._stat_value_parts.append(value)

        if self._row_depth is not None:
            self._row_text.append(value)

            if self._item_link_depth is not None:
                self._row_item_name += (" " if self._row_item_name else "") + value

    def _finish_row(self) -> None:
        if self._row_item_id is None or not self._row_item_name:
            return

        try:
            chance_index = next(index for index, value in enumerate(self._row_text) if value.endswith("%"))
            chance = self._row_text[chance_index]
            quantity = self._row_text[chance_index + 1]
        except (StopIteration, IndexError):
            return

        self.drops.append(MonsterDrop(
            item_id=self._row_item_id,
            name=self._row_item_name,
            chance=chance,
            quantity=quantity,
            kind=self._row_kind,
        ))


def _behavior_stat(value: str) -> tuple[bool | None, int | None]:
    match = BEHAVIOR_VALUE.match(value)
    if match is None:
        return None, None

    flag, distance = match.groups()

    return flag.casefold() == "yes", int(distance.replace(",", "")) if distance is not None else None


def parse_monster_page(npc_id: int, url: str, content: str) -> MonsterDetails:
    parser = _MonsterPageParser()
    parser.feed(content)
    parser.close()

    level = parser.stats.get("Level:", "")
    if not parser.name or not level.isdecimal():
        raise MonsterWikiError(f"The C1 monster page for NPC #{npc_id} is missing its name or level.")

    aggro, aggro_range = _behavior_stat(parser.stats.get("Aggro:", ""))
    social, social_range = _behavior_stat(parser.stats.get("Social:", ""))
    behavior = MonsterBehavior(aggro=aggro, aggro_range=aggro_range, social=social, social_range=social_range)

    return MonsterDetails(npc_id, parser.name, int(level), url, tuple(parser.drops), behavior)


class MonsterWiki:
    def __init__(self, cache_path: Path = CACHE_PATH, timeout: float = 15) -> None:
        self.cache_path = cache_path
        self.timeout = timeout
        self._lock = Lock()
        self._monsters = self._load()

    def cached(self, npc_id: int) -> MonsterDetails | None:
        with self._lock:
            return self._monsters.get(npc_id)

    def get(self, npc_id: int) -> MonsterDetails:
        details = self.cached(npc_id)
        if details is not None and details.behavior is not None:
            return details

        details = self._fetch(npc_id)

        with self._lock:
            existing = self._monsters.get(npc_id)
            if existing is not None and existing.behavior is not None:
                return existing

            self._monsters[npc_id] = details
            self._save()

            return details

    def _fetch(self, npc_id: int) -> MonsterDetails:
        request = Request(
            MONSTER_URL.format(npc_id=npc_id),
            headers={"User-Agent": "L2-Pog/1.0 (+cached C1 monster metadata)"},
        )

        try:
            with urlopen(request, timeout=self.timeout) as response:
                content = response.read().decode(response.headers.get_content_charset() or "utf-8")
                url = response.geturl()
        except HTTPError as error:
            raise MonsterWikiError(f"C1 monster metadata for NPC #{npc_id} returned HTTP {error.code}.") from error
        except (OSError, UnicodeError, URLError) as error:
            raise MonsterWikiError(f"Could not load C1 monster metadata for NPC #{npc_id}: {error}") from error

        return parse_monster_page(npc_id, url, content)

    def _load(self) -> dict[int, MonsterDetails]:
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

        if not isinstance(payload, dict) or payload.get("version") != CACHE_VERSION:
            return {}

        monsters = payload.get("monsters")
        if not isinstance(monsters, dict):
            return {}

        loaded: dict[int, MonsterDetails] = {}
        for key, value in monsters.items():
            if not isinstance(value, dict):
                continue

            try:
                drops = tuple(MonsterDrop(**drop) for drop in value.get("drops", []))
                behavior = value.get("behavior")
                details = MonsterDetails(
                    npc_id=int(key),
                    name=value["name"],
                    level=int(value["level"]),
                    url=value["url"],
                    drops=drops,
                    behavior=MonsterBehavior(**behavior) if isinstance(behavior, dict) else None,
                )
            except (KeyError, TypeError, ValueError):
                continue

            loaded[details.npc_id] = details

        return loaded

    def _save(self) -> None:
        payload = {
            "version": CACHE_VERSION,
            "monsters": {
                str(npc_id): asdict(details)
                for npc_id, details in sorted(self._monsters.items())
            },
        }
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        pending = self.cache_path.with_suffix(f".{id(self)}.tmp")
        pending.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        pending.replace(self.cache_path)
