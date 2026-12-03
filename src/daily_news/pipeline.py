from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from daily_news.collectors.aggregator import (
    collect_all_items,
    load_recent_published_items,
)
from daily_news.config import Settings
from daily_news.delivery.pushplus import push_daily_to_pushplus, push_weekly_to_pushplus
from daily_news.delivery.rss_feed import build_podcast_rss
from daily_news.delivery.storage import (
    load_all_daily_digests,
    load_all_weekly_digests,
    next_issue_number,
    save_daily_digest,
    save_weekly_digest,
    upload_site_to_r2,
)
from daily_news.delivery.wecom import push_daily_to_wecom, push_weekly_to_wecom
from daily_news.media.podcast import synthesize_podcast_mp3
from daily_news.media.poster import (
    render_daily_poster,
    render_podcast_cover,
    render_site_index,
    render_weekly_poster,
)
from daily_news.processing.curator import curate_demo_fallback, curate_with_gemini
from daily_news.processing.dedup import cluster_events
from daily_news.processing.weekly import generate_weekly_digest

logger = logging.getLogger(__name__)


async def _ensure_podcast_cover(settings: Settings) -> Path:
    cover_path = settings.site_dir / "podcast" / "cover.png"
    if not cover_path.exists():
        await render_podcast_cover(cover_path, settings)
    return cover_path


def _rebuild_site_and_feed(settings: Settings) -> tuple[Path, Path]:
    all_daily = load_all_daily_digests(settings)
    all_weekly = load_all_weekly_digests(settings)
    feed_path = build_podcast_rss(
        all_daily,
        all_weekly,
        settings.site_dir / "podcast" / "feed.xml",
        settings,
    )
    index_path = render_site_index(
        all_daily,
        all_weekly,
        settings.site_dir / "index.html",
        settings,
    )
    return feed_path, index_path


async def run_daily_pipeline(
    settings: Settings,
    *,
    date_str: str | None = None,
    demo: bool = False,
    skip_audio: bool = False,
    skip_poster: bool = False,
    skip_push: bool = False,
) -> dict[str, Any]:
    target_date = date_str or settings.now().strftime("%Y-%m-%d")
    issue_num = next_issue_number(settings, target_date)
    episode_dir = settings.site_dir / "episodes" / target_date
    episode_dir.mkdir(parents=True, exist_ok=True)

    # 1. Collect raw news from bilingual RSS + HN + HF Papers + GitHub
    raw_items, collect_stats = await collect_all_items(
        settings, exclude_date=target_date
    )
    if not raw_items:
        raise RuntimeError(
            "未能采集到任何资讯，请检查网络连接（国内环境可在 .env 配置 HTTP_PROXY）。"
        )

    # Archive raw snapshot for debugging/auditing
    raw_snapshot = settings.data_dir / "raw" / f"{target_date}.json"
    raw_snapshot.write_text(
        json.dumps([r.to_dict() for r in raw_items], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 2. Local event-level deduplication & clustering
    clusters = cluster_events(raw_items)
    logger.info(
        "Collected %d items -> %d event clusters.",
        len(raw_items),
        len(clusters),
    )

    # 3. Curate & generate podcast script (Gemini API or Demo fallback)
    use_demo = demo or not settings.has_gemini
    if use_demo:
        if not demo and not settings.has_gemini:
            logger.warning(
                "GEMINI_API_KEY 未配置，自动进入本地演示模式（实时采集 + 真实播客/长图渲染）。"
            )
        digest = curate_demo_fallback(
            clusters=clusters,
            settings=settings,
            date_str=target_date,
            issue_number=issue_num,
            raw_count=len(raw_items),
        )
    else:
        recent_published = load_recent_published_items(
            settings.data_dir, days=3, exclude_date=target_date
        )
        digest = await curate_with_gemini(
            clusters=clusters,
            settings=settings,
            date_str=target_date,
            issue_number=issue_num,
            raw_count=len(raw_items),
            recent_published=recent_published,
        )

    digest.stats["collection"] = collect_stats

    # 4. Synthesize dual-host MP3 podcast via Edge-TTS
    audio_path: Path | None = None
    if not skip_audio:
        audio_path = episode_dir / "podcast.mp3"
        duration_sec, size_bytes = await synthesize_podcast_mp3(
            digest.podcast_script,
            audio_path,
            settings,
        )
        digest.assets["audio_rel"] = f"episodes/{target_date}/podcast.mp3"
        digest.assets["audio_duration_sec"] = duration_sec
        digest.assets["audio_bytes"] = size_bytes

    # 5. Render retina daily poster PNG & ensure 1400x1400 podcast cover
    poster_path: Path | None = None
    if not skip_poster:
        poster_path = episode_dir / "poster.png"
        await render_daily_poster(digest, poster_path, settings)
        digest.assets["poster_rel"] = f"episodes/{target_date}/poster.png"
        await _ensure_podcast_cover(settings)

    # 6. Persist archive & rebuild Podcast RSS + static preview portal
    archive_path = save_daily_digest(digest, settings)
    feed_path, index_path = _rebuild_site_and_feed(settings)

    # 7. Optional Cloudflare R2 sync
    r2_uploaded = upload_site_to_r2(settings)

    # 8. Optional PushPlus & Enterprise WeChat push
    push_result: dict[str, Any] = {"pushed": False, "skipped": skip_push, "channels": []}
    if not skip_push:
        pp_res = await push_daily_to_pushplus(digest, settings)
        if pp_res.get("pushed"):
            push_result["channels"].append(pp_res)
            push_result["pushed"] = True
        wecom_res = await push_daily_to_wecom(digest, poster_path, settings)
        if wecom_res.get("pushed"):
            push_result["channels"].extend(wecom_res.get("channels") or [])
            push_result["pushed"] = True

    return {
        "date": target_date,
        "issue_number": issue_num,
        "mode": digest.stats.get("mode"),
        "headline": digest.headline,
        "raw_count": len(raw_items),
        "cluster_count": len(clusters),
        "selected_count": len(digest.items),
        "archive_path": str(archive_path),
        "audio_path": str(audio_path) if audio_path else None,
        "audio_duration_sec": digest.assets.get("audio_duration_sec"),
        "poster_path": str(poster_path) if poster_path else None,
        "feed_path": str(feed_path),
        "index_path": str(index_path),
        "r2_uploaded": r2_uploaded,
        "push": push_result,
    }


async def run_weekly_pipeline(
    settings: Settings,
    *,
    days: int = 7,
    demo: bool = False,
    skip_audio: bool = False,
    skip_poster: bool = False,
    skip_push: bool = False,
) -> dict[str, Any]:
    weekly = await generate_weekly_digest(settings, days=days, demo=demo)
    week_dir = settings.site_dir / "weekly" / weekly.week_id
    week_dir.mkdir(parents=True, exist_ok=True)

    audio_path: Path | None = None
    if not skip_audio and weekly.podcast_script.turns:
        audio_path = week_dir / "podcast.mp3"
        duration_sec, size_bytes = await synthesize_podcast_mp3(
            weekly.podcast_script,
            audio_path,
            settings,
        )
        weekly.assets["audio_rel"] = f"weekly/{weekly.week_id}/podcast.mp3"
        weekly.assets["audio_duration_sec"] = duration_sec
        weekly.assets["audio_bytes"] = size_bytes

    poster_path: Path | None = None
    if not skip_poster:
        poster_path = week_dir / "poster.png"
        await render_weekly_poster(weekly, poster_path, settings)
        weekly.assets["poster_rel"] = f"weekly/{weekly.week_id}/poster.png"
        await _ensure_podcast_cover(settings)

    archive_path = save_weekly_digest(weekly, settings)
    feed_path, index_path = _rebuild_site_and_feed(settings)
    r2_uploaded = upload_site_to_r2(settings)

    push_result: dict[str, Any] = {"pushed": False, "skipped": skip_push, "channels": []}
    if not skip_push:
        pp_res = await push_weekly_to_pushplus(weekly, settings)
        if pp_res.get("pushed"):
            push_result["channels"].append(pp_res)
            push_result["pushed"] = True
        wecom_res = await push_weekly_to_wecom(weekly, poster_path, settings)
        if wecom_res.get("pushed"):
            push_result["channels"].extend(wecom_res.get("channels") or [])
            push_result["pushed"] = True

    return {
        "week_id": weekly.week_id,
        "date_range": weekly.date_range,
        "headline": weekly.headline,
        "archive_path": str(archive_path),
        "audio_path": str(audio_path) if audio_path else None,
        "poster_path": str(poster_path) if poster_path else None,
        "feed_path": str(feed_path),
        "index_path": str(index_path),
        "r2_uploaded": r2_uploaded,
        "push": push_result,
    }
