from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from daily_news.models import RawItem
from daily_news.processing.dedup import canonicalize_url, stable_item_id

logger = logging.getLogger(__name__)

_HN_BASE = "https://hacker-news.firebaseio.com/v0"

_AI_KEYWORDS = re.compile(
    r"\b(?:ai|llm|gpt|claude|gemini|openai|anthropic|deepmind|deepseek|qwen|llama|"
    r"agent|agents|transformer|diffusion|rag|mcp|neural|inference|fine[- ]?tun|"
    r"multimodal|vlm|reasoning|coding assistant|copilot|cursor)\b",
    re.IGNORECASE,
)
_OPEN_SOURCE_KEYWORDS = re.compile(
    r"\b(?:open[- ]?source|github|git|rust|python|typescript|compiler|kernel|linux|"
    r"database|postgres|sqlite|wasm|docker|kubernetes|arxiv|paper|benchmark|framework|"
    r"library|sdk|cli|show hn)\b",
    re.IGNORECASE,
)
_HARDWARE_KEYWORDS = re.compile(
    r"\b(?:gpu|cpu|npu|tpu|chip|semiconductor|silicon|nvidia|amd|intel|arm|risc-v|"
    r"tsmc|apple silicon|robot|robotics|humanoid|drone|autonomous|lidar|hardware|"
    r"fpga|battery|quantum|wearable|ar|vr|xr|display|usb-c)\b",
    re.IGNORECASE,
)


def _classify_hn_title(title: str, url: str) -> str | None:
    text = f"{title} {url}"
    if _AI_KEYWORDS.search(text):
        return "ai_models"
    if _HARDWARE_KEYWORDS.search(text):
        return "hardware_frontier"
    if _OPEN_SOURCE_KEYWORDS.search(text) or "github.com" in url.lower():
        return "open_source"
    return None


async def fetch_hackernews(
    cfg: dict[str, Any],
    proxy: str = "",
) -> tuple[list[RawItem], dict[str, Any]]:
    if not cfg or not cfg.get("enabled", True):
        return [], {"enabled": False, "items": 0}

    max_scan = int(cfg.get("max_scan", 60))
    max_items = int(cfg.get("max_items", 15))
    min_score = int(cfg.get("min_score", 80))
    weight = float(cfg.get("weight", 1.6))

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(15.0, connect=8.0),
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    items: list[RawItem] = []
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(f"{_HN_BASE}/topstories.json")
            resp.raise_for_status()
            story_ids = (resp.json() or [])[:max_scan]

            sem = asyncio.Semaphore(12)

            async def _get_story(sid: int) -> dict[str, Any] | None:
                async with sem:
                    try:
                        r = await client.get(f"{_HN_BASE}/item/{sid}.json")
                        if r.status_code == 200:
                            return r.json()
                    except Exception:
                        return None
                return None

            stories = await asyncio.gather(*[_get_story(sid) for sid in story_ids])
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}".strip(": ")
        logger.warning("Hacker News collector failed: %s", err_msg)
        return [], {"enabled": True, "items": 0, "error": err_msg}

    for story in stories:
        if not story or story.get("type") != "story":
            continue
        score = int(story.get("score") or 0)
        if score < min_score:
            continue
        title = str(story.get("title") or "").strip()
        url = str(story.get("url") or "").strip()
        if not title or not url:
            continue
        section = _classify_hn_title(title, url)
        if not section:
            continue

        pub_ts = int(story.get("time") or 0)
        pub_dt = (
            datetime.fromtimestamp(pub_ts, tz=timezone.utc)
            if pub_ts
            else datetime.now(timezone.utc)
        )
        comments = int(story.get("descendants") or 0)
        hn_discussion = f"https://news.ycombinator.com/item?id={story.get('id')}"

        items.append(
            RawItem(
                id=stable_item_id(url, title),
                title=title,
                url=url,
                canonical_url=canonicalize_url(url),
                source="Hacker News",
                lang="en",
                section_hint=section,
                published_at=pub_dt.isoformat(),
                summary=f"Hacker News 热门讨论（{score} 赞 / {comments} 评论）。讨论页：{hn_discussion}",
                score=float(score),
                weight=weight,
                tags=["hackernews"],
                extra={"hn_url": hn_discussion, "comments": comments},
            )
        )
        if len(items) >= max_items:
            break

    return items, {"enabled": True, "items": len(items)}
