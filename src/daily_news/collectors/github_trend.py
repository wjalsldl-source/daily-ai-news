from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from daily_news.models import RawItem
from daily_news.processing.dedup import canonicalize_url, stable_item_id

logger = logging.getLogger(__name__)

_GH_SEARCH_URL = "https://api.github.com/search/repositories"


async def fetch_github_trending(
    cfg: dict[str, Any],
    github_token: str = "",
    proxy: str = "",
) -> tuple[list[RawItem], dict[str, Any]]:
    if not cfg or not cfg.get("enabled", True):
        return [], {"enabled": False, "items": 0}

    max_items = int(cfg.get("max_items", 12))
    lookback_days = int(cfg.get("lookback_days", 7))
    min_stars = int(cfg.get("min_stars", 150))
    weight = float(cfg.get("weight", 1.7))

    since_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime(
        "%Y-%m-%d"
    )
    query = f"created:>{since_date} stars:>={min_stars}"

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "DailyAINewsBot/0.1",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(18.0, connect=10.0),
        "headers": headers,
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(
                _GH_SEARCH_URL,
                params={
                    "q": query,
                    "sort": "stars",
                    "order": "desc",
                    "per_page": min(30, max_items * 2),
                },
            )
            resp.raise_for_status()
            repos = (resp.json() or {}).get("items") or []
    except Exception as exc:
        logger.warning("GitHub Trending collector failed: %s", exc)
        return [], {"enabled": True, "items": 0, "error": str(exc)}

    items: list[RawItem] = []
    for repo in repos:
        if repo.get("fork") or repo.get("archived"):
            continue
        full_name = str(repo.get("full_name") or "").strip()
        html_url = str(repo.get("html_url") or "").strip()
        desc = str(repo.get("description") or "").strip()
        if not full_name or not html_url:
            continue

        stars = int(repo.get("stargazers_count") or 0)
        lang = str(repo.get("language") or "Multi")
        topics = [str(t) for t in (repo.get("topics") or [])[:5]]
        pushed_at = str(
            repo.get("pushed_at")
            or repo.get("created_at")
            or datetime.now(timezone.utc).isoformat()
        )
        try:
            pub_dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            pushed_at = pub_dt.astimezone(timezone.utc).isoformat()
        except Exception:
            pushed_at = datetime.now(timezone.utc).isoformat()

        title = f"[GitHub] {full_name}: {desc[:90]}" if desc else f"[GitHub] {full_name}"
        summary = (
            f"新晋热门开源项目（★{stars:,} | 语言：{lang}）。"
            f"简介：{desc or '暂无简介'}"
        )
        if topics:
            summary += f" 标签：{', '.join(topics)}"

        items.append(
            RawItem(
                id=stable_item_id(html_url, title),
                title=title,
                url=html_url,
                canonical_url=canonicalize_url(html_url),
                source="GitHub Trending",
                lang="en",
                section_hint="open_source",
                published_at=pushed_at,
                summary=summary[:450],
                score=float(stars),
                weight=weight,
                tags=["github", "open_source", *topics[:3]],
                extra={"stars": stars, "language": lang, "repo": full_name},
            )
        )
        if len(items) >= max_items:
            break

    return items, {"enabled": True, "items": len(items)}
