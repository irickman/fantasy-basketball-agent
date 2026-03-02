from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List


class SessionStore:
    def __init__(self, base_path: str = "/data/sessions"):
        self.base_path = Path(base_path)
        self.base_path.mkdir(parents=True, exist_ok=True)

    def load_session(self, chat_id: str) -> List[Dict[str, Any]]:
        path = self._session_path(chat_id)
        if not path.exists():
            return []

        messages: List[Dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                messages.append(parsed)
        return messages

    def append_messages(self, chat_id: str, messages: List[Dict[str, Any]]) -> None:
        if not messages:
            return

        path = self._session_path(chat_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for message in messages:
                handle.write(json.dumps(message, ensure_ascii=True) + "\n")

    def compact_session(self, chat_id: str, summary: str) -> None:
        existing = self.load_session(chat_id)
        recent_messages = existing[-4:] if len(existing) > 4 else existing
        compacted = [{"role": "user", "content": f"[Prior context summary]: {summary}"}] + recent_messages

        path = self._session_path(chat_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for message in compacted:
                handle.write(json.dumps(message, ensure_ascii=True) + "\n")

        self.set_input_tokens(chat_id, 0)

    def clear_session(self, chat_id: str) -> None:
        path = self._session_path(chat_id)
        if path.exists():
            path.unlink()

        meta = self._meta_path(chat_id)
        if meta.exists():
            meta.unlink()

    def is_stale(self, chat_id: str, hours: int = 24) -> bool:
        path = self._session_path(chat_id)
        if not path.exists():
            return False

        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        age = datetime.now(tz=timezone.utc) - modified
        return age > timedelta(hours=hours)

    def load_input_tokens(self, chat_id: str) -> int:
        meta = self._read_meta(chat_id)
        value = meta.get("input_tokens", 0)
        if isinstance(value, int):
            return value
        return 0

    def add_input_tokens(self, chat_id: str, delta: int) -> int:
        delta = int(delta or 0)
        new_total = max(0, self.load_input_tokens(chat_id) + delta)
        self.set_input_tokens(chat_id, new_total)
        return new_total

    def set_input_tokens(self, chat_id: str, value: int) -> None:
        meta = self._read_meta(chat_id)
        meta["input_tokens"] = max(0, int(value or 0))
        self._write_meta(chat_id, meta)

    def _session_path(self, chat_id: str) -> Path:
        safe_id = str(chat_id).strip().replace("/", "_")
        return self.base_path / f"{safe_id}.jsonl"

    def _meta_path(self, chat_id: str) -> Path:
        safe_id = str(chat_id).strip().replace("/", "_")
        return self.base_path / f"{safe_id}.meta.json"

    def _read_meta(self, chat_id: str) -> Dict[str, Any]:
        path = self._meta_path(chat_id)
        if not path.exists():
            return {}
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _write_meta(self, chat_id: str, payload: Dict[str, Any]) -> None:
        path = self._meta_path(chat_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
