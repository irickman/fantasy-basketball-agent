from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import List, Optional

import requests
from fastapi import APIRouter, Body, Depends, HTTPException, Request

from .agent import FantasyAgent
from .config import Config, get_cached_config
from .espn_client import DATA_DIR, EspnClient, ESPN_AUTH_FILE
from .models import ToolContext
from .session_store import SessionStore

logger = logging.getLogger(__name__)
router = APIRouter()


def get_config() -> Config:
    return get_cached_config()


def _is_allowed_chat(chat_id: int | str, allowed_chat_id_config: str) -> bool:
    allowed = {item.strip() for item in allowed_chat_id_config.split(",") if item.strip()}
    return str(chat_id) in allowed


def _allowed_chat_ids(allowed_chat_id_config: str) -> List[str]:
    return [item.strip() for item in allowed_chat_id_config.split(",") if item.strip()]


def _split_message(text: str, max_chars: int = 3900) -> List[str]:
    if len(text) <= max_chars:
        return [text]

    chunks: List[str] = []
    current = ""
    for line in text.splitlines(True):
        if len(current) + len(line) <= max_chars:
            current += line
        else:
            if current:
                chunks.append(current)
            if len(line) <= max_chars:
                current = line
            else:
                for i in range(0, len(line), max_chars):
                    chunks.append(line[i:i + max_chars])
                current = ""
    if current:
        chunks.append(current)
    return chunks


def _send_telegram_message(bot_token: str, chat_id: int | str, text: str) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for chunk in _split_message(text):
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": chunk, "parse_mode": "HTML"},
            timeout=30,
        )
        # Fallback: if HTML parsing fails (400), retry without parse_mode
        if resp.status_code == 400:
            resp = requests.post(
                url,
                json={"chat_id": chat_id, "text": chunk},
                timeout=30,
            )
        resp.raise_for_status()


def _load_agent_guidance() -> Optional[str]:
    """Load agent_guidance.md if it exists. Content is injected into the system prompt."""
    path = DATA_DIR / "agent_guidance.md"
    if not path.exists():
        return None
    try:
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return None
        return f"## Lessons from user feedback (follow these)\n\n{content}"
    except Exception:
        logger.exception("Failed to load agent_guidance.md")
        return None


def _build_tool_context(
    config: Config,
    request: Optional[Request],
    session_store: Optional[SessionStore],
    chat_id: Optional[str],
) -> ToolContext:
    espn: Optional[EspnClient] = None
    if config.espn_league_id and config.espn_team_id:
        has_auth = (config.espn_s2 and config.espn_swid) or ESPN_AUTH_FILE.exists()
        if has_auth:
            try:
                espn = EspnClient(
                    league_id=config.espn_league_id,
                    team_id=config.espn_team_id,
                    espn_s2=config.espn_s2,
                    swid=config.espn_swid,
                    year=config.espn_year,
                    username=config.espn_username,
                    password=config.espn_password,
                )
            except (ValueError, RuntimeError) as exc:
                logger.warning("ESPN client init skipped: %s", exc)

    return ToolContext(
        config=config,
        request=request,
        espn=espn,
        session_store=session_store,
        chat_id=chat_id,
    )


@router.post("/webhooks/telegram")
async def telegram_webhook(
    request: Request,
    payload: dict = Body(...),
    config: Config = Depends(get_config),
) -> dict:
    if config.telegram_webhook_secret:
        received = request.headers.get("x-telegram-bot-api-secret-token", "")
        if received != config.telegram_webhook_secret:
            raise HTTPException(status_code=403, detail="invalid webhook secret")

    message = payload.get("message") or payload.get("edited_message")
    if not message:
        return {"ok": True}

    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    body = (message.get("text") or "").strip()
    if chat_id is None or not body:
        return {"ok": True}

    if not _is_allowed_chat(chat_id, config.telegram_allowed_chat_id):
        logger.warning("Rejected Telegram message from unapproved chat_id=%s", chat_id)
        return {"ok": True}

    if not config.anthropic_api_key:
        _send_telegram_message(
            config.telegram_bot_token,
            chat_id,
            "Chat mode is not configured. Set ANTHROPIC_API_KEY and try again.",
        )
        return {"ok": True}

    # Return 200 immediately so Telegram/Fly don't timeout. Process in background.
    asyncio.create_task(
        _process_webhook_message(
            config=config,
            chat_id=chat_id,
            body=body,
        )
    )
    return {"ok": True}


async def _process_webhook_message(
    config: Config,
    chat_id: int | str,
    body: str,
) -> None:
    """Process incoming Telegram message in background. Sends reply when done."""
    chat_id_str = str(chat_id)
    session_store = SessionStore()
    text = "I hit an error while processing your request. Please try again."
    try:
        context = _build_tool_context(
            config=config,
            request=None,
            session_store=session_store,
            chat_id=chat_id_str,
        )
    except RuntimeError as exc:
        text = f"Setup issue: {exc}"
        try:
            _send_telegram_message(config.telegram_bot_token, chat_id, text)
        except Exception:
            logger.exception("Failed to send Telegram response message")
        return

    try:
        if session_store.is_stale(chat_id_str):
            session_store.clear_session(chat_id_str)
        history = session_store.load_session(chat_id_str)
        agent = FantasyAgent(api_key=config.anthropic_api_key, model=config.claude_model)
        total_input_tokens = session_store.load_input_tokens(chat_id_str)
        if history and total_input_tokens >= config.session_token_limit:
            prelude = history[:-4] if len(history) > 4 else history
            summary = await agent.summarize_messages(prelude)
            session_store.compact_session(chat_id_str, summary)
            history = session_store.load_session(chat_id_str)
        agent_guidance = _load_agent_guidance()
        try:
            result = await agent.run(
                user_message=body,
                tool_context=context,
                session_history=history,
                system_addendum=agent_guidance,
            )
        except Exception as api_err:
            err_msg = str(api_err).lower()
            if "400" in err_msg or "tool_result" in err_msg or "tool_use" in err_msg or "invalid_request" in err_msg:
                logger.warning("Corrupt session detected for chat_id=%s, clearing and retrying: %s", chat_id_str, api_err)
                session_store.clear_session(chat_id_str)
                result = await agent.run(
                    user_message=body,
                    tool_context=context,
                    session_history=None,
                    system_addendum=agent_guidance,
                )
            else:
                raise
        text = result.text
        session_store.append_messages(chat_id_str, result.new_messages)
        session_store.add_input_tokens(chat_id_str, result.input_tokens)
    except Exception:
        logger.exception("Failed to handle Telegram webhook")

    try:
        _send_telegram_message(config.telegram_bot_token, chat_id, text)
    except Exception:
        logger.exception("Failed to send Telegram response message")


CHECKPOINT_MAX_TURNS = {
    "MORNING_LINEUP": 18,
    "PREGAME_CHECK": 6,
}

CHECKPOINT_MODEL_MAP = {
    "MATCHUP_FINAL": "claude-opus-4-6",
    "WEEKLY_MATCHUP_PLANNING": "claude-opus-4-6",
}

CHECKPOINT_SKILL_MAP = {
    "MORNING_LINEUP": "lineup-optimization",
    "PREGAME_CHECK": "lineup-optimization",
    "WEEKLY_MATCHUP_PLANNING": "matchup-strategy",
    "MATCHUP_PROGRESS": "matchup-strategy",
    "MATCHUP_FINAL": "matchup-final",
    "WAIVER_SCOUT": "waiver-scouting",
    "DAILY_FA_SCAN": "waiver-scouting",
}


def _load_fantasy_skill_for_checkpoint(checkpoint: str) -> str:
    """Load SKILL.md content for the given checkpoint. Default to espn-reauth for unknown/auth issues."""
    skill_name = CHECKPOINT_SKILL_MAP.get(checkpoint, "espn-reauth")
    skills_dir = Path(__file__).resolve().parent / "skills" / skill_name / "SKILL.md"
    if skills_dir.exists():
        return skills_dir.read_text(encoding="utf-8")
    return ""


async def run_fantasy_agent_checkpoint(
    config: Config,
    checkpoint: str,
    context: str = "",
) -> None:
    """
    Generic entry point for all fantasy agent checkpoints.
    The agent decides what to do based on the checkpoint type and its skills.
    """
    if not config.anthropic_api_key:
        logger.warning("run_fantasy_agent_checkpoint skipped: ANTHROPIC_API_KEY not set")
        return

    try:
        tool_context = _build_tool_context(
            config=config,
            request=None,
            session_store=None,
            chat_id=None,
        )
    except RuntimeError as exc:
        logger.warning("run_fantasy_agent_checkpoint skipped due to setup: %s", exc)
        return

    skill = _load_fantasy_skill_for_checkpoint(checkpoint)
    model = CHECKPOINT_MODEL_MAP.get(checkpoint, config.claude_model)
    agent = FantasyAgent(api_key=config.anthropic_api_key, model=model)

    from .agent import MAX_TOOL_TURNS

    user_message = f"[{checkpoint}] {context}".strip()
    max_turns = CHECKPOINT_MAX_TURNS.get(checkpoint, MAX_TOOL_TURNS)
    await agent.run(
        user_message=user_message,
        tool_context=tool_context,
        session_history=None,
        system_addendum=skill,
        max_turns=max_turns,
    )
