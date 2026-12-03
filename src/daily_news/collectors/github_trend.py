from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from daily_news.models import RawItem
from daily_news.processing.dedup import canonicalize_url, stable_item_id

logger = logging.getLogger(__name__)

_GH_SEARCH_URL = "https://api.github.com/search/repositories"

_EXCLUDED_REPO_RE = re.compile(
    r"(?:\b(?:nsfw|hentai|porn|airdrop|xbox|ps5|playstation|gta|rockstar|"
    r"cryptocurrency|defi|memecoin|solana|aimbot|wallhack|keygen)\b"
    r"|18\+"
    r"|\bcheats?\b(?!\s*[-_]?sheets?\b)"
    r"|\bcrack(?:ed|ing|s)?\b(?!.*interview)"
    r"|gta\s?(?:vi|6|v|5)"
    r"|telegram.*downloader|video.*downloader|data[- _]?brokers)",
    re.IGNORECASE,
)

_TECH_RELEVANCE_RE = re.compile(
    r"\b(?:ai|llm|gpt|claude|gemini|qwen|llama|deepseek|mistral|agent|agentic|"
    r"mcp|rag|vlm|diffusion|transformer|neural|inference|cuda|triton|onnx|gguf|"
    r"pytorch|tensorflow|ml|machine[- ]?learning|deep[- ]?learning|robot|robotics|"
    r"humanoid|embedded|compiler|kernel|os|bare[- ]?metal|rust|gpu|npu|sdk|cli|"
    r"framework|database|vector|embedding|benchmark|eval|coding|copilot|ide|"
    r"voice|tts|asr|ocr|vision|multimodal|quantiz|lora|fine[- ]?tun)\b",
    re.IGNORECASE,
)


def _topic_matches(repo_topic: str, configured_set: set[str]) -> bool:
    if repo_topic in configured_set:
        return True
    parts = {p for p in re.split(r"[-_]+", repo_topic) if p}
    return bool(parts & configured_set)


def _is_suspicious_star_farm(repo: dict[str, Any]) -> bool:
    """Detect botnet fake-star clone repos (abnormally high fork/star ratio with zero issues or tiny size)."""
    stars = int(repo.get("stargazers_count") or 0)
    if stars < 50:
        return False
    forks = int(repo.get("forks_count") or 0)
    issues = int(repo.get("open_issues_count") or 0)
    size_kb = int(repo.get("size") or 0)
    fork_ratio = forks / max(1, stars)
    return fork_ratio >= 0.45 and (issues == 0 or size_kb < 200)


def is_relevant_repo(repo: dict[str, Any], configured_topics: list[str]) -> bool:
    """Filter out obvious off-topic/spam/star-farm repos while preserving AI/tech & topic matches."""
    if _is_suspicious_star_farm(repo):
        return False

    full_name = str(repo.get("full_name") or "")
    desc = str(repo.get("description") or "")
    repo_topics = [str(t).strip().lower() for t in (repo.get("topics") or []) if str(t).strip()]
    combined = f"{full_name} {desc} {' '.join(repo_topics)}"

    if _EXCLUDED_REPO_RE.search(combined):
        return False

    configured_set = {t.strip().lower() for t in configured_topics if t.strip()}
    if not configured_set:
        return True

    for rt in repo_topics:
        if _topic_matches(rt, configured_set):
            return True

    if _TECH_RELEVANCE_RE.search(combined):
        return True

    return False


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
    topic_min_stars = int(cfg.get("topic_min_stars", max(50, min_stars // 2)))
    weight = float(cfg.get("weight", 1.7))
    topics = [str(t).strip().lower() for t in (cfg.get("topics") or []) if str(t).strip()]

    since_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime(
        "%Y-%m-%d"
    )

    queries: list[tuple[str, int]] = [
        (f"created:>{since_date} stars:>={min_stars}", 30),
    ]
    for topic in topics[:6]:
        queries.append((f"topic:{topic} created:>{since_date} stars:>={topic_min_stars}", 10))

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "DailyAINewsBot/0.2",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(18.0, connect=10.0),
        "headers": headers,
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    sem = asyncio.Semaphore(3)
    errors: list[str] = []

    async def _run_query(
        client: httpx.AsyncClient, q: str, per_page: int
    ) -> list[dict[str, Any]]:
        async with sem:
            try:
                resp = await client.get(
                    _GH_SEARCH_URL,
                    params={
                        "q": q,
                        "sort": "stars",
                        "order": "desc",
                        "per_page": per_page,
                    },
                )
                resp.raise_for_status()
                return list((resp.json() or {}).get("items") or [])
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                logger.warning("GitHub query failed [%s]: %s", q, err_msg)
                errors.append(f"{q}: {err_msg}")
                return []

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            batch_results = await asyncio.gather(
                *[_run_query(client, q, per_page) for q, per_page in queries]
            )
    except Exception as exc:
        logger.warning("GitHub Trending collector failed: %s", exc)
        return [], {"enabled": True, "items": 0, "error": str(exc)}

    merged_by_name: dict[str, dict[str, Any]] = {}
    for repo_list in batch_results:
        for repo in repo_list:
            if repo.get("fork") or repo.get("archived"):
                continue
            full_name = str(repo.get("full_name") or "").strip()
            if not full_name:
                continue
            key = full_name.lower()
            prev = merged_by_name.get(key)
            if prev is None or int(repo.get("stargazers_count") or 0) > int(
                prev.get("stargazers_count") or 0
            ):
                merged_by_name[key] = repo

    relevant_repos = [
        repo for repo in merged_by_name.values() if is_relevant_repo(repo, topics)
    ]
    relevant_repos.sort(
        key=lambda r: int(r.get("stargazers_count") or 0),
        reverse=True,
    )

    items: list[RawItem] = []
    for repo in relevant_repos:
        full_name = str(repo.get("full_name") or "").strip()
        html_url = str(repo.get("html_url") or "").strip()
        desc = str(repo.get("description") or "").strip()
        if not full_name or not html_url:
            continue

        stars = int(repo.get("stargazers_count") or 0)
        lang = str(repo.get("language") or "Multi")
        repo_topics = [str(t) for t in (repo.get("topics") or [])[:5]]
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
        if repo_topics:
            summary += f" 标签：{', '.join(repo_topics)}"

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
                tags=["github", "open_source", *repo_topics[:3]],
                extra={"stars": stars, "language": lang, "repo": full_name},
            )
        )
        if len(items) >= max_items:
            break

    stats: dict[str, Any] = {
        "enabled": True,
        "items": len(items),
        "queries": len(queries),
    }
    if errors:
        stats["errors"] = errors
    return items, stats
