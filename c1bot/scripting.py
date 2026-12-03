"""Small trusted-Python automation surface for sequencing bot operations."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from types import MappingProxyType
from typing import Awaitable, Callable

from .world import World

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIRECTORY = ROOT / ".l2c1" / "scripts"
SCRIPT_POLL_INTERVAL = 0.1


class ScriptError(Exception):
    """A user script cannot be loaded or invoked."""


class ScriptStopped(Exception):
    """The active operation made continuing the script unsafe or unnecessary."""


class InventoryView:
    def __init__(self, world: World) -> None:
        self._world = world

    def count(self, item_id: int) -> int:
        return self._world.count_item(item_id)


class ScriptBot:
    def __init__(self, world: World, *, wait: Callable[[float], Awaitable[None]],
                 stop_farming: Callable[[], Awaitable[None]],
                 run_route: Callable[[str], Awaitable[str]], log: Callable[[str], None]) -> None:
        self.inventory = InventoryView(world)
        self._wait = wait
        self._stop_farming = stop_farming
        self._run_route = run_route
        self._log = log

    async def wait_until(self, condition: Callable[[], bool]) -> None:
        await self._wait(0)

        while not condition():
            await self._wait(SCRIPT_POLL_INTERVAL)

    async def stop_farming(self) -> None:
        await self._stop_farming()

    async def wait_seconds(self, seconds: float) -> None:
        if not isinstance(seconds, (int, float)) or seconds < 0:
            raise ValueError("wait_seconds requires a nonnegative number.")

        await self._wait(0)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while loop.time() < deadline:
            await self._wait(min(SCRIPT_POLL_INTERVAL, deadline - loop.time()))

    async def run_route(self, name: str) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("run_route requires a saved route name.")

        return await self._run_route(name.strip())

    def log(self, message: object) -> None:
        self._log(str(message))


def load_scripts(directory: Path = SCRIPTS_DIRECTORY) -> MappingProxyType[str, Path]:
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return MappingProxyType({})

    scripts = {
        path.stem: path
        for path in sorted(directory.glob("*.py"), key=lambda candidate: candidate.name.casefold())
        if path.is_file() and not path.name.startswith("_")
    }

    return MappingProxyType(scripts)


async def run_script(path: Path, bot: ScriptBot) -> None:
    try:
        source = path.read_text(encoding="utf-8")
        code = compile(source, str(path), "exec")
        namespace = {
            "__builtins__": __builtins__,
            "__file__": str(path),
            "__name__": "__c1bot_script__",
        }
        exec(code, namespace)
    except (OSError, SyntaxError) as error:
        raise ScriptError(f"Could not load {path.name}: {error}") from error

    main = namespace.get("main")
    if not callable(main):
        raise ScriptError(f"{path.name} must define async def main(bot).")

    result = main(bot)
    if not inspect.isawaitable(result):
        raise ScriptError(f"{path.name} main(bot) must be async.")

    await result
