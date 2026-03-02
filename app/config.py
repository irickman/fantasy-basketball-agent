import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional


def _load_dotenv(dotenv_path: Path) -> None:
    if not dotenv_path.exists():
        return
    for line in dotenv_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Config:
    # Telegram
    telegram_bot_token: str
    telegram_allowed_chat_id: str
    telegram_webhook_secret: Optional[str]

    # LLM
    anthropic_api_key: Optional[str]
    claude_model: str

    # ESPN Fantasy Basketball
    espn_league_id: Optional[str]
    espn_team_id: Optional[str]
    espn_s2: Optional[str]
    espn_swid: Optional[str]
    espn_year: int
    espn_username: Optional[str]
    espn_password: Optional[str]

    timezone: str
    session_token_limit: int

    @classmethod
    def load(cls) -> "Config":
        _load_dotenv(Path(".env"))

        def env(name: str, required: bool = True, default: Optional[str] = None) -> Optional[str]:
            value = os.getenv(name, default)
            if required and (value is None or value == ""):
                raise RuntimeError(f"Missing required environment variable {name}")
            return value

        return cls(
            telegram_bot_token=env("TELEGRAM_BOT_TOKEN"),
            telegram_allowed_chat_id=env("TELEGRAM_ALLOWED_CHAT_ID"),
            telegram_webhook_secret=env("TELEGRAM_WEBHOOK_SECRET", required=False),
            anthropic_api_key=env("ANTHROPIC_API_KEY", required=False),
            claude_model=env(
                "CLAUDE_MODEL",
                required=False,
                default="claude-sonnet-4-6",
            )
            or "claude-sonnet-4-6",
            espn_league_id=env("ESPN_LEAGUE_ID", required=False),
            espn_team_id=env("ESPN_TEAM_ID", required=False),
            espn_s2=env("ESPN_S2", required=False),
            espn_swid=env("ESPN_SWID", required=False),
            espn_year=int(env("ESPN_YEAR", required=False, default="2026") or "2026"),
            espn_username=env("ESPN_USERNAME", required=False),
            espn_password=env("ESPN_PASSWORD", required=False),
            timezone=env("TZ", required=False, default="America/Los_Angeles") or "America/Los_Angeles",
            session_token_limit=int(env("SESSION_TOKEN_LIMIT", required=False, default="80000") or "80000"),
        )


@lru_cache(maxsize=1)
def get_cached_config() -> Config:
    return Config.load()
