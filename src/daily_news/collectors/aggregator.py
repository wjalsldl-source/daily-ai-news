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


def load_recent_published_urls(data_dir: Path, days: int = 3) -> set[str]:
    """Load canonical URLs already included in recent daily digests to prevent repeats."""
    daily_dir = data_dir / "daily"
    if not daily_dir.exists():
        return set()

    files = sorted(daily_dir.glob("*.json"), reverse=True)[:days]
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


def _is_within_lookback(item: RawItem, cutoff_utc: datetime) -> bool:
    # GitHub newly created trending repos and HF Daily Papers span multi-day curation windows
    if "github" in item.tags or "huggingface" in item.tags:
        return True
    try:
        dt = datetime.fromisoformat(item.published_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc) >= cutoff_utc
    except Exception:
        return True


async def collect_all_items(
    settings: Settings,
    exclude_recent_days: int = 3,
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
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.lookback_hours)
    recent_urls = (
        load_recent_published_urls(settings.data_dir, days=exclude_recent_days)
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
        if not _is_within_lookback(item, cutoff):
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
