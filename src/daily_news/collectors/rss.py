from __future__ import annotations

import asyncio
import calendar
import html
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import feedparser
import httpx

from daily_news.models import RawItem
from daily_news.processing.dedup import canonicalize_url, stable_item_id

logger = logging.getLogger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_ROUNDUP_TITLE_RE = re.compile(
    r"(?:极客早知道|派早报|少数派早报|爱范儿早报|8点1氪|氪星晚报|科技早报|每日早报|"
    r"(?:^|[｜|【\[\s])(?:早报|晚报|日报)(?:[｜|:：】\]\s]|$))"
)


def is_roundup_title(title: str) -> bool:
    """Return True for multi-story digest/roundup posts that pack unrelated news items."""
    t = (title or "").strip()
    if not t:
        return False
    if _ROUNDUP_TITLE_RE.search(t):
        return True
    if t.count("；") >= 2:
        return True
    return False


def clean_html_text(raw: str, max_len: int = 500) -> str:
    if not raw:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", raw))
    text = _SPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def _parse_entry_time(entry: Any) -> datetime:
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        val = getattr(entry, attr, None) or (
            entry.get(attr) if isinstance(entry, dict) else None
        )
        if val:
            try:
                ts = calendar.timegm(val)
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except Exception:
                pass
    for attr in ("published", "updated", "date"):
        val = entry.get(attr) if isinstance(entry, dict) else getattr(entry, attr, None)
        if val:
            try:
                dt = parsedate_to_datetime(str(val))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except Exception:
                try:
                    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    return dt.astimezone(timezone.utc)
                except Exception:
                    pass
    return datetime.now(timezone.utc)


async def _fetch_single_feed(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    source_cfg: dict[str, Any],
) -> tuple[str, list[RawItem], str | None]:
    name = str(source_cfg["name"])
    url = str(source_cfg["url"])
    lang = str(source_cfg.get("lang", "en"))
    section_hint = str(source_cfg.get("section_hint", "ai_models"))
    weight = float(source_cfg.get("weight", 1.2))
    max_items = int(source_cfg.get("max_items", 10))

    async with semaphore:
        try:
            resp = await client.get(url, follow_redirects=True)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}".strip(": ")
            logger.warning("RSS source failed [%s]: %s", name, err_msg)
            return name, [], err_msg

    items: list[RawItem] = []
    for entry in parsed.entries[:max_items]:
        title = clean_html_text(str(entry.get("title", "")), max_len=240)
        link = str(entry.get("link", "")).strip()
        if not title or not link or is_roundup_title(title):
            continue

        raw_summary = entry.get("summary") or entry.get("description") or ""
        if not raw_summary and entry.get("content"):
            try:
                raw_summary = entry["content"][0].get("value", "")
            except Exception:
                raw_summary = ""
        summary = clean_html_text(str(raw_summary), max_len=450)
        pub_dt = _parse_entry_time(entry)

        tags: list[str] = []
        for tag in entry.get("tags", [])[:5]:
            term = tag.get("term") if isinstance(tag, dict) else None
            if term:
                tags.append(str(term).strip())

        item_extra: dict[str, Any] = {}
        custom_lookback = source_cfg.get("lookback_hours")
        if custom_lookback is not None:
            try:
                hrs = int(custom_lookback)
                if hrs > 0:
                    item_extra["lookback_hours"] = hrs
            except (TypeError, ValueError):
                pass

        items.append(
            RawItem(
                id=stable_item_id(link, title),
                title=title,
                url=link,
                canonical_url=canonicalize_url(link),
                source=name,
                lang=lang,
                section_hint=section_hint,
                published_at=pub_dt.isoformat(),
                summary=summary,
                score=0.0,
                weight=weight,
                tags=tags,
                extra=item_extra,
            )
        )
    if not items:
        logger.warning(
            "RSS source returned 0 entries [%s] (bozo=%s, content-type=%s)",
            name,
            getattr(parsed, "bozo", False),
            resp.headers.get("content-type", ""),
        )
        return name, [], "empty feed (0 entries; possible HTML/anti-bot response)"
    return name, items, None


async def fetch_rss_sources(
    sources: list[dict[str, Any]],
    proxy: str = "",
    timeout_sec: float = 18.0,
    concurrency: int = 10,
) -> tuple[list[RawItem], dict[str, Any]]:
    if not sources:
        return [], {"ok": 0, "failed": 0, "errors": {}}

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout_sec, connect=10.0),
        "headers": {
            "User-Agent": _USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        },
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    semaphore = asyncio.Semaphore(concurrency)
    all_items: list[RawItem] = []
    errors: dict[str, str] = {}
    ok_count = 0

    async with httpx.AsyncClient(**client_kwargs) as client:
        tasks = [
            _fetch_single_feed(client, semaphore, src)
            for src in sources
            if src.get("enabled", True)
        ]
        results = await asyncio.gather(*tasks)

    for name, items, err in results:
        if err is not None:
            errors[name] = err
        else:
            ok_count += 1
            all_items.extend(items)

    return all_items, {
        "ok": ok_count,
        "failed": len(errors),
        "items": len(all_items),
        "errors": errors,
    }
