"""Save the dashboard's Activity and Logs for one client attachment."""

from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


class SessionLogs:
    def __init__(self, root: Path) -> None:
        timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ")
        self.directory = root / f"{timestamp}-{uuid4().hex[:12]}"
        # Inherit the workspace ACL so logs from an elevated dashboard are readable afterward.
        self.directory.mkdir(parents=True)

        with ExitStack() as files:
            self._streams = {
                "activity": files.enter_context((self.directory / "activity.log").open(
                    "x", encoding="utf-8", errors="backslashreplace", buffering=1,
                )),
                "events": files.enter_context((self.directory / "events.jsonl").open(
                    "x", encoding="utf-8", buffering=1,
                )),
            }
            self._files = files.pop_all()

    def write(self, stream: str, line: str) -> None:
        self._streams[stream].write(f"{line}\n")

    def close(self) -> None:
        self._files.close()
