from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from fastapi import Request

    from .config import Config
    from .espn_client import EspnClient
    from .session_store import SessionStore


@dataclass
class ToolContext:
    config: Config
    request: Request | None
    espn: Optional["EspnClient"] = None
    session_store: SessionStore | None = None
    chat_id: str | None = None


@dataclass
class AgentResult:
    text: str
    tool_calls_made: List[str] = field(default_factory=list)
    new_messages: List[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
