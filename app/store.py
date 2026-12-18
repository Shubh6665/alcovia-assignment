import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo


class Store:
    """Read-only source data plus a replayable action log for mutable state."""

    DATA_FILES = (
        "students",
        "parents",
        "coaches",
        "roadmaps",
        "sessions",
        "progress_logs",
        "faqs",
    )

    def __init__(self, data_dir: Path, action_log_path: Optional[Path] = None) -> None:
        self.data_dir = data_dir
        self.action_log_path = action_log_path or data_dir.parent / "actions_log.jsonl"
        self.lock = threading.RLock()
        self.data: Dict[str, Any] = {
            name: self._read_json(data_dir / (name + ".json")) for name in self.DATA_FILES
        }
        self.meta = self._read_json(data_dir / "meta.json")
        self.now = datetime.fromisoformat(self.meta["now"])
        self.timezone = ZoneInfo(self.meta["timezone"])
        self.events = self._read_events()
        self.sessions = self._initial_sessions()
        self._replay_reschedules()

    @staticmethod
    def _read_json(path: Path) -> Any:
        with path.open("r", encoding="utf-8") as source:
            return json.load(source)

    def _read_events(self) -> List[Dict[str, Any]]:
        if not self.action_log_path.exists():
            return []
        events: List[Dict[str, Any]] = []
        with self.action_log_path.open("r", encoding="utf-8") as source:
            for line_number, line in enumerate(source, start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    raise RuntimeError(
                        "Invalid action log entry on line {}".format(line_number)
                    ) from error
                if isinstance(event, dict):
                    events.append(event)
        return events

    def _initial_sessions(self) -> Dict[str, Dict[str, Any]]:
        sessions: Dict[str, Dict[str, Any]] = {}
        for session in self.data["sessions"]:
            session_id = str(session["session_id"])
            sessions.setdefault(session_id, dict(session))
        return sessions

    def _replay_reschedules(self) -> None:
        for event in self.events:
            if event.get("action") != "reschedule_session":
                continue
            session_id = event.get("session_id")
            new_datetime = event.get("new_datetime")
            if not isinstance(session_id, str) or not isinstance(new_datetime, str):
                continue
            session = self.sessions.get(session_id)
            if session is not None:
                session["start"] = new_datetime

    def append_event(self, event: Dict[str, Any]) -> None:
        self.action_log_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with self.action_log_path.open("a", encoding="utf-8") as destination:
            destination.write(serialized + "\n")
            destination.flush()
        self.events.append(event)

    def reset(self) -> None:
        with self.lock:
            self.action_log_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path: Optional[str] = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(self.action_log_path.parent),
                    prefix=".actions_log.",
                    delete=False,
                ) as temporary:
                    temporary_path = temporary.name
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_path, str(self.action_log_path))
            finally:
                if temporary_path and os.path.exists(temporary_path):
                    os.unlink(temporary_path)
            self.events = []
            self.sessions = self._initial_sessions()
