from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from daily_news.collectors.github_trend import fetch_github_trending
from daily_news.collectors.hackernews import fetch_hackernews
from daily_news.collectors.hf_papers import fetch_hf_papers
from daily_news.collectors.rss import fetch_rss_sources
from daily_news.config import Settings
from daily_news.models import RawItem
from daily_news.processing.dedup import canonicalize_url

logger = logging.getLogger(__name__)


def load_recent_published_urls(
    data_dir: Path,
    days: int = 10,
    exclude_date: str | None = None,
) -> set[str]:
    """Load canonical URLs already included in recent daily digests to prevent repeats."""
    daily_dir = data_dir / "daily"
    if not daily_dir.exists():
        return set()

    files = [
        fp
        for fp in sorted(daily_dir.glob("*.json"), reverse=True)
        if not (exclude_date and fp.stem == exclude_date)
    ][:days]
    seen: set[str] = set()
    for fp in files:
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        for item in payload.get("items", []):
            url = item.get("primary_url", "")
            if url:
                seen.add(canonicalize_url(url))
            for extra in item.get("extra_sources", []):
                eurl = extra.get("url", "")
                if eurl:
                    seen.add(canonicalize_url(eurl))
    return seen


def load_recent_published_items(
    data_dir: Path,
    days: int = 3,
    exclude_date: str | None = None,
) -> list[dict[str, str]]:
    """Load compact summaries of recently published digest items for cross-day semantic dedup."""
    daily_dir = data_dir / "daily"
    if not daily_dir.exists():
        return []

    files = [
        fp
        for fp in sorted(daily_dir.glob("*.json"), reverse=True)
        if not (exclude_date and fp.stem == exclude_date)
    ][:days]
    recent: list[dict[str, str]] = []
    for fp in files:
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        digest_date = str(payload.get("date") or fp.stem)
        for item in payload.get("items", []):
            recent.append(
                {
                    "date": digest_date,
                    "title_zh": str(item.get("title_zh") or ""),
                    "original_title": str(item.get("original_title") or ""),
                    "source_name": str(item.get("source_name") or ""),
                }
            )
    return recent


def _is_within_lookback(
    item: RawItem,
    cutoff_utc: datetime,
    now_utc: datetime | None = None,
) -> bool:
    # GitHub newly created trending repos and HF Daily Papers span multi-day curation windows
    if "github" in item.tags or "huggingface" in item.tags:
        return True
    effective_cutoff = cutoff_utc
    custom_hours = item.extra.get("lookback_hours") if isinstance(item.extra, dict) else None
    if custom_hours:
        try:
            hrs = int(custom_hours)
            if hrs > 0:
                effective_cutoff = (now_utc or datetime.now(timezone.utc)) - timedelta(hours=hrs)
        except Exception:
            pass
    try:
        dt = datetime.fromisoformat(item.published_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc) >= effective_cutoff
    except Exception:
        return True


async def collect_all_items(
    settings: Settings,
    exclude_recent_days: int = 10,
    exclude_date: str | None = None,
) -> tuple[list[RawItem], dict[str, Any]]:
    rss_cfg = settings.sources_config.get("rss_sources") or []
    api_cfg = settings.sources_config.get("api_collectors") or {}

    (
        (rss_items, rss_stats),
        (hn_items, hn_stats),
        (hf_items, hf_stats),
        (gh_items, gh_stats),
    ) = await asyncio.gather(
        fetch_rss_sources(rss_cfg, proxy=settings.http_proxy),
        fetch_hackernews(api_cfg.get("hackernews") or {}, proxy=settings.http_proxy),
        fetch_hf_papers(
            api_cfg.get("huggingface_papers") or {}, proxy=settings.http_proxy
        ),
        fetch_github_trending(
            api_cfg.get("github_trending") or {},
            github_token=settings.github_token,
            proxy=settings.http_proxy,
        ),
    )

    combined = [*rss_items, *hn_items, *hf_items, *gh_items]
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=settings.lookback_hours)
    recent_urls = (
        load_recent_published_urls(
            settings.data_dir, days=exclude_recent_days, exclude_date=exclude_date
        )
        if exclude_recent_days > 0
        else set()
    )

    filtered: list[RawItem] = []
    skipped_old = 0
    skipped_seen = 0
    for item in combined:
        if item.canonical_url and item.canonical_url in recent_urls:
            skipped_seen += 1
            continue
        if not _is_within_lookback(item, cutoff, now_utc=now_utc):
            skipped_old += 1
            continue
        filtered.append(item)

    # If strict lookback filtered too aggressively (e.g., quiet weekend), relax lookback
    if len(filtered) < 12 and combined:
        logger.info(
            "Only %d items within %dh window; relaxing lookback window.",
            len(filtered),
            settings.lookback_hours,
        )
        filtered = [
            it
            for it in combined
            if not (it.canonical_url and it.canonical_url in recent_urls)
        ]

    telemetry = {
        "rss": rss_stats,
        "hackernews": hn_stats,
        "huggingface_papers": hf_stats,
        "github_trending": gh_stats,
        "total_fetched": len(combined),
        "skipped_old": skipped_old,
        "skipped_recently_published": skipped_seen,
        "after_filter": len(filtered),
    }
    return filtered, telemetry
