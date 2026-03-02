from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

try:
    import anthropic
except Exception:  # pragma: no cover - handled at runtime/tests
    anthropic = None

from .models import AgentResult, ToolContext
from .tools import anthropic_tools, execute_tool

logger = logging.getLogger(__name__)

MAX_TOOL_TURNS = 6


class FantasyAgent:
    def __init__(self, api_key: str, model: str):
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is required.")
        if anthropic is None:
            raise RuntimeError("anthropic package is not installed.")
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model

    async def run(
        self,
        user_message: str,
        tool_context: ToolContext,
        session_history: Optional[List[Dict[str, Any]]] = None,
        system_addendum: Optional[str] = None,
        max_turns: int = MAX_TOOL_TURNS,
    ) -> AgentResult:
        history = list(session_history or [])
        new_messages: List[Dict[str, Any]] = [{"role": "user", "content": user_message}]
        messages: List[Dict[str, Any]] = history + list(new_messages)
        tool_calls: List[str] = []
        input_tokens_used = 0

        for _ in range(max_turns):
            response = await self._create_message(
                messages=messages,
                tool_context=tool_context,
                use_tools=True,
                system_addendum=system_addendum,
            )
            input_tokens_used += _response_input_tokens(response)

            response_blocks = _serialize_blocks(_response_content(response))
            assistant_message = {"role": "assistant", "content": response_blocks}
            messages.append(assistant_message)
            new_messages.append(assistant_message)

            tool_uses = _extract_tool_uses(response_blocks)
            if not tool_uses:
                text = _extract_text(response_blocks) or "I couldn't generate a response."
                return AgentResult(
                    text=text,
                    tool_calls_made=tool_calls,
                    new_messages=new_messages,
                    input_tokens=input_tokens_used,
                )

            tool_result_blocks = []
            for tool_use in tool_uses:
                name = str(tool_use.get("name") or "")
                tool_input = tool_use.get("input")
                tool_use_id = str(tool_use.get("id") or "")
                if not isinstance(tool_input, dict):
                    tool_input = {}

                tool_calls.append(name)
                result_text = await execute_tool(name=name, arguments=tool_input, tool_context=tool_context)
                tool_result_blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_use_id,
                        "content": result_text,
                    }
                )

            tool_result_message = {"role": "user", "content": tool_result_blocks}
            messages.append(tool_result_message)
            new_messages.append(tool_result_message)

        logger.warning("Agent reached max turns (%d) before final response", max_turns)
        return AgentResult(
            text="I reached my tool-turn limit before finishing. Please try again with a narrower request.",
            tool_calls_made=tool_calls,
            new_messages=new_messages,
            input_tokens=input_tokens_used,
        )

    async def summarize_messages(self, messages: List[Dict[str, Any]], max_tokens: int = 600) -> str:
        if not messages:
            return "No prior context."

        payload = json.dumps(messages, ensure_ascii=True)
        prompt = (
            "Summarize this fantasy basketball assistant conversation for future context. "
            "Keep concrete facts, unresolved tasks, constraints, user preferences, and dates. "
            "Use concise prose without bullet nesting.\n\n"
            f"Conversation JSON:\n{payload}"
        )

        response = await self._create_message(
            messages=[{"role": "user", "content": prompt}],
            tool_context=None,
            use_tools=False,
            max_tokens=max_tokens,
            system=(
                "You summarize fantasy basketball assistant sessions. "
                "Keep only durable and actionable context; avoid speculation."
            ),
        )
        text = _extract_text(_serialize_blocks(_response_content(response))).strip()
        return text or "No durable context."

    async def _create_message(
        self,
        messages: List[Dict[str, Any]],
        tool_context: Optional[ToolContext],
        use_tools: bool,
        max_tokens: int = 8192,
        system: Optional[str] = None,
        system_addendum: Optional[str] = None,
    ) -> Any:
        base_system = system or _build_system_prompt(tool_context)
        if system_addendum:
            base_system = f"{base_system}\n\n{system_addendum}"
        kwargs: Dict[str, Any] = {
            "model": self.model,
            "system": base_system,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if use_tools:
            kwargs["tools"] = anthropic_tools()

        return await asyncio.to_thread(self.client.messages.create, **kwargs)


def _build_system_prompt(tool_context: Optional[ToolContext]) -> str:
    if tool_context is None:
        return "You are a precise assistant."

    tz = tool_context.config.timezone
    now = datetime.now(ZoneInfo(tz))
    today = now.date().isoformat()
    now_label = now.strftime("%Y-%m-%d %H:%M:%S")

    return (
        "You are a fantasy basketball assistant available via Telegram.\n"
        "You manage ESPN Fantasy Basketball lineups, matchup strategy, waiver wire scouting, and league analysis.\n"
        "Core rules:\n"
        "- Use tools whenever a question requires live data from ESPN or persisted context.\n"
        "- Never fabricate roster details, scores, standings, or player stats.\n"
        "- Use `record_feedback_lesson` ONLY when the user explicitly asks you to change a recurring behavior "
        "(e.g., 'you should always...', 'next time...', 'remember to...'). Write the lesson in second person.\n"
        "- Current date and time are already in your context — do NOT call `get_current_time` unless a "
        "long-running conversation requires a fresh timestamp.\n"
        "- When the user provides espn_s2 and SWID cookie values (e.g. pasted from DevTools after logging into "
        "fantasy.espn.com), use the set_espn_cookies tool to save them.\n"
        "- For general knowledge you are confident about, answer directly.\n"
        f"Today: {today}\n"
        f"Current local time: {now_label}\n"
        f"Timezone: {tz}\n"
        "If you are uncertain, ask a brief clarification question."
    )


def _response_content(response: Any) -> List[Any]:
    content = getattr(response, "content", None)
    if isinstance(content, list):
        return content
    return []


def _response_input_tokens(response: Any) -> int:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0

    value = getattr(usage, "input_tokens", None)
    if isinstance(value, int):
        return value

    if isinstance(usage, dict):
        dict_value = usage.get("input_tokens")
        if isinstance(dict_value, int):
            return dict_value

    return 0


def _serialize_blocks(blocks: List[Any]) -> List[Dict[str, Any]]:
    serialized: List[Dict[str, Any]] = []
    for block in blocks:
        if isinstance(block, dict):
            serialized.append(block)
            continue

        block_type = getattr(block, "type", None)
        if block_type == "text":
            serialized.append({"type": "text", "text": getattr(block, "text", "")})
            continue

        if block_type == "tool_use":
            serialized.append(
                {
                    "type": "tool_use",
                    "id": getattr(block, "id", ""),
                    "name": getattr(block, "name", ""),
                    "input": getattr(block, "input", {}) or {},
                }
            )
            continue

        # Fallback for unexpected block types.
        serialized.append({"type": str(block_type or "text"), "text": str(block)})

    return serialized


def _extract_tool_uses(blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [block for block in blocks if block.get("type") == "tool_use"]


def _extract_text(blocks: List[Dict[str, Any]]) -> str:
    parts = []
    for block in blocks:
        if block.get("type") == "text":
            text = str(block.get("text") or "").strip()
            if text:
                parts.append(text)
    return "\n".join(parts).strip()
