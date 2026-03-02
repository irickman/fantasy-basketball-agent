"""ESPN/Disney One ID authentication for cookie refresh.

For production: implement full Disney One ID headless login flow.
See: https://github.com/cwendt94/espn-api/issues (cookie refresh discussions)
     https://registerdisney.go.com (API key / auth endpoints)

Current stub: reads ESPN_S2 and ESPN_SWID from config (env) and writes to
/data/espn_auth.json so the file structure works. Full OAuth/Disney flow
requires:
  - Step 1: GET API key from registerdisney.go.com
  - Step 2: POST credentials to Disney auth endpoint
  - Step 3: Extract espn_s2 and SWID from response cookies
  - Step 4: Write to /data/espn_auth.json
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)


def _get_data_dir() -> Path:
    """Use /data if it exists (e.g. Docker), else project data/."""
    if Path("/data").exists():
        return Path("/data")
    return Path(__file__).resolve().parent.parent / "data"


DATA_DIR = _get_data_dir()
ESPN_AUTH_FILE = DATA_DIR / "espn_auth.json"


def refresh_espn_cookies(username: str, password: str) -> Dict[str, str]:
    """Refresh ESPN cookies via Disney One ID login.

    Returns: {"espn_s2": "...", "swid": "..."}
    Saves result to /data/espn_auth.json for EspnClient to pick up.

    Production TODO: Implement full Disney One ID headless flow.
    - Research espn-api and espn-fantasy-api cookie refresh patterns
    - Disney login: registerdisney.go.com API key, then credential POST
    - Extract espn_s2 and SWID from response
    """
    # Stub: For now we cannot perform headless Disney login without
    # reverse-engineering the exact endpoints and handling 2FA/captcha.
    # Document what's needed for production.
    raise RuntimeError(
        "ESPN cookie refresh (Disney One ID) is not yet implemented. "
        "For now, manually capture espn_s2 and SWID from browser DevTools "
        "(Application > Cookies > fantasy.espn.com) and set ESPN_S2/ESPN_SWID "
        "env vars, or write them to /data/espn_auth.json. "
        "Production: implement Disney auth flow per espn_auth.py docstring."
    )


def save_espn_auth(espn_s2: str, swid: str) -> None:
    """Write auth cookies to /data/espn_auth.json. Called by refresh or manual flow."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"espn_s2": espn_s2, "swid": swid}
    ESPN_AUTH_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    logger.info("Saved ESPN auth to %s", ESPN_AUTH_FILE)


def load_espn_auth_from_config(
    espn_s2: Optional[str],
    espn_swid: Optional[str],
) -> Optional[Dict[str, str]]:
    """If config has cookies but file doesn't, write config to file and return.
    Used to bootstrap from env vars into file-based auth.
    """
    if not espn_s2 or not espn_swid:
        return None
    swid = espn_swid if espn_swid.startswith("{") else f"{{{espn_swid}}}"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"espn_s2": espn_s2, "swid": swid}
    ESPN_AUTH_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload
