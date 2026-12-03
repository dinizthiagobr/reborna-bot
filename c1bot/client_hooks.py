"""Attach the C1 native agent to its verified client build."""

import asyncio
import hashlib
import os
import subprocess
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from .client_agent import ENGINE_SHA256, NWINDOW_SHA256, WINDRV_SHA256, build_agent_source

DEFAULT_CLIENT_DIRECTORY = Path(__file__).resolve().parents[1] / "Legacy" / "system"
CLIENT_DIRECTORY_ENVIRONMENT = "C1BOT_CLIENT_DIRECTORY"
WINDOW_LOOKUP = r"""
Get-Process | Where-Object {
    $_.MainWindowHandle -ne 0 -and $_.Path -eq $env:C1BOT_HOOK_CLIENT
} | ForEach-Object {
    [Console]::WriteLine($_.Id.ToString() + ',' + $_.MainWindowHandle.ToInt64().ToString())
}
"""


def client_directory() -> Path:
    return Path(os.environ.get(CLIENT_DIRECTORY_ENVIRONMENT, DEFAULT_CLIENT_DIRECTORY))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def _client_process(executable: Path) -> tuple[int, int]:
    if sys.platform != "win32":
        raise OSError("The C1 bot requires Windows.")

    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WINDOW_LOOKUP],
            env={**os.environ, "C1BOT_HOOK_CLIENT": str(executable)},
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError("Could not look up the C1 game window.") from error

    processes = []
    for line in result.stdout.splitlines():
        fields = line.split(",")
        if len(fields) == 2 and all(field.isascii() and field.isdecimal() for field in fields):
            processes.append((int(fields[0]), int(fields[1])))

    if len(processes) != 1:
        raise OSError("Open one window for the verified C1 client.")

    return processes[0]


def _client_pid(executable: Path) -> int:
    return _client_process(executable)[0]


@asynccontextmanager
async def native_agent(*, on_message, on_detached):
    try:
        from frida import aio as frida
    except ImportError as error:
        raise OSError("Install Frida in the bot's Python environment to attach to the C1 client.") from error

    directory = client_directory()
    executable = directory / "L2.bin"
    engine = directory / "Engine.dll"
    nwindow = directory / "NWindow.dll"
    win_drv = directory / "WinDrv.dll"

    if not executable.is_file():
        raise OSError(f"The C1 client executable was not found at {executable}.")

    if not engine.is_file() or _sha256(engine) != ENGINE_SHA256:
        raise OSError("Engine.dll does not match the verified C1 client build.")

    if not nwindow.is_file() or _sha256(nwindow) != NWINDOW_SHA256:
        raise OSError("NWindow.dll does not match the verified C1 client build.")

    if not win_drv.is_file() or _sha256(win_drv) != WINDRV_SHA256:
        raise OSError("WinDrv.dll does not match the verified C1 client build.")

    try:
        pid, game_window = await asyncio.to_thread(_client_process, executable)
        session = await frida.attach(pid)
    except (frida.ProcessNotFoundError, frida.PermissionDeniedError, frida.TransportError) as error:
        raise OSError(f"Could not attach to the C1 client. {error}") from error

    errors: list[str] = []

    def receive(message: dict, data: bytes | None) -> None:
        payload = message.get("payload", {})

        if message.get("type") == "error":
            errors.append(message.get("description") or "The C1 agent reported an error.")
        elif payload.get("type") == "agent-error":
            errors.append(payload.get("message") or "The C1 agent reported an error.")

        on_message(message, data)

    try:
        session.on("detached", on_detached)
        script = await session.create_script(build_agent_source(game_window))
        script.on("message", receive)
        await script.load()

        if not {"perform", "cancelCommand"}.issubset(await script.list_exports()):
            raise OSError(errors[0] if errors else "The C1 native agent did not load.")

        yield script.exports
    except (frida.RPCException, frida.InvalidOperationError, frida.TransportError) as error:
        raise OSError(errors[0] if errors else str(error)) from error
    finally:
        with suppress(frida.InvalidOperationError, frida.ProcessNotFoundError, frida.TransportError):
            await session.detach()
