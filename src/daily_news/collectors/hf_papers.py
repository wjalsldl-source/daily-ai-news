from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from daily_news.models import RawItem
from daily_news.processing.dedup import canonicalize_url, stable_item_id

logger = logging.getLogger(__name__)

_HF_DAILY_PAPERS_URL = "https://huggingface.co/api/daily_papers"


async def fetch_hf_papers(
    cfg: dict[str, Any],
    proxy: str = "",
) -> tuple[list[RawItem], dict[str, Any]]:
    if not cfg or not cfg.get("enabled", True):
        return [], {"enabled": False, "items": 0}

    max_items = int(cfg.get("max_items", 10))
    weight = float(cfg.get("weight", 1.8))

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(18.0, connect=10.0),
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(_HF_DAILY_PAPERS_URL, follow_redirects=True)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}".strip(": ")
        logger.warning("Hugging Face Daily Papers failed: %s", err_msg)
        return [], {"enabled": True, "items": 0, "error": err_msg}

    if not isinstance(payload, list):
        return [], {"enabled": True, "items": 0}

    # Sort by upvotes descending
    payload.sort(
        key=lambda row: int((row.get("paper") or {}).get("upvotes") or 0),
        reverse=True,
    )

    items: list[RawItem] = []
    for row in payload[:max_items]:
        paper = row.get("paper") or {}
        paper_id = str(paper.get("id") or "").strip()
        title = str(paper.get("title") or row.get("title") or "").strip()
        if not paper_id or not title:
            continue

        url = f"https://huggingface.co/papers/{paper_id}"
        raw_abstract = str(paper.get("summary") or row.get("summary") or "").strip()
        clean_abstract = " ".join(raw_abstract.split())
        summary = clean_abstract[:420]
        upvotes = int(paper.get("upvotes") or 0)
        published_at = str(
            row.get("publishedAt")
            or paper.get("publishedAt")
            or datetime.now(timezone.utc).isoformat()
        )
        # Normalize trailing Z
        try:
            pub_dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            published_at = pub_dt.astimezone(timezone.utc).isoformat()
        except Exception:
            published_at = datetime.now(timezone.utc).isoformat()

        items.append(
            RawItem(
                id=stable_item_id(url, title),
                title=f"[论文] {title}",
                url=url,
                canonical_url=canonicalize_url(url),
                source="Hugging Face Daily Papers",
                lang="en",
                section_hint="open_source",
                published_at=published_at,
                summary=f"HF 热门论文（{upvotes} upvotes）：{summary}",
                score=float(upvotes * 5),
                weight=weight,
                tags=["paper", "arxiv", "huggingface"],
                extra={
                    "paper_id": paper_id,
                    "upvotes": upvotes,
                    "full_text": clean_abstract[:2400],
                },
            )
        )

    return items, {"enabled": True, "items": len(items)}
