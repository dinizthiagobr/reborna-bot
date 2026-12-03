"""Persistent C1 item-name cache backed by Lineage2Wiki."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ITEM_URL = "https://lineage2wiki.org/c1/item/{item_id}/"
CACHE_PATH = Path(__file__).resolve().parents[1] / ".l2c1" / "items.json"
CACHE_VERSION = 1
ITEM_TITLE = re.compile(r"^(.+?)\s+-\s+Lineage 2 C1 Items\b", re.IGNORECASE)


class ItemWikiError(RuntimeError):
    """Lineage2Wiki did not provide usable C1 item metadata."""


@dataclass(frozen=True, slots=True)
class ItemDetails:
    item_id: int
    name: str
    url: str


class _ItemPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open_graph_title = ""
        self.title_parts: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attributes}

        if tag == "meta" and values.get("property", "").casefold() == "og:title":
            self.open_graph_title = values.get("content", "")

        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


def parse_item_page(item_id: int, url: str, content: str) -> ItemDetails:
    parser = _ItemPageParser()
    parser.feed(content)
    parser.close()

    candidates = (parser.open_graph_title, " ".join(parser.title_parts))
    for candidate in candidates:
        match = ITEM_TITLE.match(" ".join(candidate.split()))
        if match is not None:
            return ItemDetails(item_id, match.group(1).strip(), url)

    raise ItemWikiError(f"The C1 item page for item #{item_id} is missing its name.")


class ItemWiki:
    def __init__(self, cache_path: Path = CACHE_PATH, timeout: float = 15) -> None:
        self.cache_path = cache_path
        self.timeout = timeout
        self._lock = Lock()
        self._items = self._load()

    def cached(self, item_id: int) -> ItemDetails | None:
        with self._lock:
            return self._items.get(item_id)

    def get(self, item_id: int) -> ItemDetails:
        details = self.cached(item_id)
        if details is not None:
            return details

        details = self._fetch(item_id)

        with self._lock:
            existing = self._items.get(item_id)
            if existing is not None:
                return existing

            self._items[item_id] = details
            self._save()

            return details

    def _fetch(self, item_id: int) -> ItemDetails:
        request = Request(
            ITEM_URL.format(item_id=item_id),
            headers={"User-Agent": "L2-Pog/1.0 (+cached C1 item metadata)"},
        )

        try:
            with urlopen(request, timeout=self.timeout) as response:
                content = response.read().decode(response.headers.get_content_charset() or "utf-8")
                url = response.geturl()
        except HTTPError as error:
            raise ItemWikiError(f"C1 item metadata for item #{item_id} returned HTTP {error.code}.") from error
        except (OSError, UnicodeError, URLError) as error:
            raise ItemWikiError(f"Could not load C1 item metadata for item #{item_id}: {error}") from error

        return parse_item_page(item_id, url, content)

    def _load(self) -> dict[int, ItemDetails]:
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

        if not isinstance(payload, dict) or payload.get("version") != CACHE_VERSION:
            return {}

        items = payload.get("items")
        if not isinstance(items, dict):
            return {}

        loaded: dict[int, ItemDetails] = {}
        for key, value in items.items():
            if not isinstance(value, dict):
                continue

            try:
                details = ItemDetails(item_id=int(key), name=value["name"], url=value["url"])
            except (KeyError, TypeError, ValueError):
                continue

            if details.name:
                loaded[details.item_id] = details

        return loaded

    def _save(self) -> None:
        payload = {
            "version": CACHE_VERSION,
            "items": {
                str(item_id): asdict(details)
                for item_id, details in sorted(self._items.items())
            },
        }
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        pending = self.cache_path.with_suffix(f".{id(self)}.tmp")
        pending.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        pending.replace(self.cache_path)
