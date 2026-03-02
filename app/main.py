from __future__ import annotations

import asyncio
import logging
from typing import Callable
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .config import Config, get_cached_config
from .logging import setup_logging
from .telegram_router import (
    router as telegram_router,
    run_fantasy_agent_checkpoint,
    _send_telegram_message,
    _allowed_chat_ids,
)

setup_logging()
logger = logging.getLogger(__name__)
app = FastAPI(title="Fantasy Basketball Agent")
app.include_router(telegram_router)
scheduler: BackgroundScheduler | None = None


def _make_checkpoint_job(checkpoint_name: str) -> Callable[[], None]:
    def job() -> None:
        logger.info("[SCHEDULER] Starting %s", checkpoint_name)
        try:
            asyncio.run(run_fantasy_agent_checkpoint(get_cached_config(), checkpoint_name))
            logger.info("[SCHEDULER] Completed %s", checkpoint_name)
        except Exception:
            logger.exception("[SCHEDULER] %s failed", checkpoint_name)
            try:
                config = get_cached_config()
                for chat_id in _allowed_chat_ids(config.telegram_allowed_chat_id):
                    _send_telegram_message(
                        config.telegram_bot_token,
                        chat_id,
                        f"[Scheduler] {checkpoint_name} failed — check logs",
                    )
            except Exception:
                logger.exception("[SCHEDULER] Failed to send error notification for %s", checkpoint_name)
    return job


@app.on_event("startup")
def startup_check() -> None:
    global scheduler
    config = get_cached_config()
    if scheduler is None:
        scheduler = BackgroundScheduler(timezone=ZoneInfo(config.timezone))
        scheduler.add_job(
            _make_checkpoint_job("MORNING_LINEUP"),
            trigger=CronTrigger(hour=9, minute=0, timezone=ZoneInfo(config.timezone)),
            id="morning_lineup",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        scheduler.add_job(
            _make_checkpoint_job("MATCHUP_FINAL"),
            trigger=CronTrigger(day_of_week="mon", hour=7, minute=45, timezone=ZoneInfo(config.timezone)),
            id="matchup_final",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        scheduler.add_job(
            _make_checkpoint_job("WEEKLY_MATCHUP_PLANNING"),
            trigger=CronTrigger(day_of_week="mon", hour=9, minute=0, timezone=ZoneInfo(config.timezone)),
            id="weekly_matchup_planning",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        scheduler.add_job(
            _make_checkpoint_job("MATCHUP_PROGRESS"),
            trigger=CronTrigger(hour=23, minute=0, timezone=ZoneInfo(config.timezone)),
            id="matchup_progress",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        scheduler.add_job(
            _make_checkpoint_job("DAILY_FA_SCAN"),
            trigger=CronTrigger(hour=10, minute=0, timezone=ZoneInfo(config.timezone)),
            id="daily_fa_scan",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        scheduler.add_job(
            _make_checkpoint_job("WAIVER_SCOUT"),
            trigger=CronTrigger(day_of_week="tue", hour=9, minute=0, timezone=ZoneInfo(config.timezone)),
            id="waiver_scout",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        scheduler.start()


@app.on_event("shutdown")
def shutdown_scheduler() -> None:
    global scheduler
    if scheduler is not None:
        scheduler.shutdown(wait=False)
        scheduler = None


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@app.get("/healthz/scheduler")
async def healthz_scheduler() -> JSONResponse:
    running = scheduler is not None and scheduler.running
    jobs = []
    if scheduler is not None:
        for job in scheduler.get_jobs():
            next_run = job.next_run_time.isoformat() if job.next_run_time else None
            trigger_type = type(job.trigger).__name__.replace("Trigger", "").lower()
            jobs.append({"id": job.id, "next_run_time": next_run, "trigger": trigger_type})
    return JSONResponse({"scheduler_running": running, "jobs": jobs})


@app.get("/")
async def root() -> dict:
    return {"message": "Fantasy Basketball Agent running"}
