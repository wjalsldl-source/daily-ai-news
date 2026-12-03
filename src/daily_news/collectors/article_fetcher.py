from __future__ import annotations

import asyncio
import html
import logging
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import httpx

from daily_news.models import EventCluster

logger = logging.getLogger(__name__)

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_GITHUB_RESERVED_OWNERS = {
    "topics",
    "search",
    "explore",
    "trending",
    "orgs",
    "users",
    "settings",
    "notifications",
    "marketplace",
    "features",
    "sponsors",
    "pulls",
    "issues",
}

_SKIP_HOSTS = {
    "twitter.com",
    "www.twitter.com",
    "x.com",
    "www.x.com",
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
}

_SKIP_EXTENSIONS = (".pdf", ".zip", ".tar.gz", ".png", ".jpg", ".jpeg", ".gif", ".mp4", ".webp")

_SKIP_TAGS = {
    "script",
    "style",
    "noscript",
    "svg",
    "nav",
    "header",
    "footer",
    "aside",
    "form",
    "iframe",
    "button",
    "template",
}

_BLOCK_TAGS = {
    "p",
    "h1",
    "h2",
    "h3",
    "h4",
    "li",
    "blockquote",
    "pre",
    "div",
    "section",
    "br",
    "tr",
}

_CONTENT_TAGS = {"p", "h1", "h2", "h3", "h4", "li", "blockquote"}


def extract_github_repo_slug(url: str) -> str | None:
    """Return 'owner/repo' for root GitHub repository URLs, else None."""
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return None
    host = parsed.netloc.lower()
    if host not in ("github.com", "www.github.com"):
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) != 2:
        return None
    owner, repo = parts[0], parts[1]
    if owner.lower() in _GITHUB_RESERVED_OWNERS:
        return None
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return f"{owner}/{repo}"


def clean_markdown_text(md: str, max_chars: int = 2400) -> str:
    """Strip markdown noise (badges, images, HTML tags, huge code blocks) to plain text."""
    if not md:
        return ""
    text = re.sub(r"<!--.*?-->", " ", md, flags=re.DOTALL)
    # Remove linked badge images [![alt](img)](link) and bare images ![alt](img)
    text = re.sub(r"\[!\[[^\]]*\]\([^\)]*\)\]\([^\)]*\)", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^\)]*\)", " ", text)
    # Replace markdown links [label](url) with label
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    # Remove overly long fenced code blocks while keeping short commands
    text = re.sub(
        r"```[\s\S]*?```",
        lambda m: " " if len(m.group(0)) > 260 else m.group(0).replace("```", " "),
        text,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[#>*`|~]{1,}", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        return text[: max_chars - 1].rstrip() + "…"
    return text


class _ReadableHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_stack: list[str] = []
        self._in_main_depth = 0
        self._in_content_depth = 0
        self._current_buf: list[str] = []
        self.main_blocks: list[str] = []
        self.body_blocks: list[str] = []
        self.meta_descriptions: list[str] = []

    def _flush(self) -> None:
        if not self._current_buf:
            return
        chunk = re.sub(r"\s+", " ", "".join(self._current_buf)).strip()
        self._current_buf.clear()
        if not chunk:
            return
        if self._in_main_depth > 0:
            self.main_blocks.append(chunk)
        if self._in_content_depth > 0:
            self.body_blocks.append(chunk)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            key = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if key in ("description", "og:description", "twitter:description"):
                content = re.sub(r"\s+", " ", attr_map.get("content", "")).strip()
                if content:
                    self.meta_descriptions.append(content)
            return

        if self._skip_stack:
            if t in _SKIP_TAGS:
                self._skip_stack.append(t)
            return

        if t in _SKIP_TAGS:
            self._flush()
            self._skip_stack.append(t)
            return

        if t in ("article", "main"):
            self._flush()
            self._in_main_depth += 1
        if t in _CONTENT_TAGS:
            self._flush()
            self._in_content_depth += 1
        elif t in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_stack:
            if t in _SKIP_TAGS and t in self._skip_stack:
                while self._skip_stack:
                    popped = self._skip_stack.pop()
                    if popped == t:
                        break
            return

        if t in _CONTENT_TAGS:
            self._flush()
            if self._in_content_depth > 0:
                self._in_content_depth -= 1
        elif t in ("article", "main"):
            self._flush()
            if self._in_main_depth > 0:
                self._in_main_depth -= 1
        elif t in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skip_stack and (self._in_main_depth > 0 or self._in_content_depth > 0):
            self._current_buf.append(data)


def _dedupe_blocks(blocks: list[str]) -> str:
    cleaned: list[str] = []
    prev = ""
    for b in blocks:
        if len(b) < 8:
            continue
        if b != prev:
            cleaned.append(b)
            prev = b
    return "\n".join(cleaned)


def extract_readable_text(html_text: str, max_chars: int = 2400) -> str:
    """Extract clean article text from raw HTML without third-party dependencies."""
    if not html_text:
        return ""
    parser = _ReadableHTMLParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass

    main_text = _dedupe_blocks(parser.main_blocks)
    body_text = _dedupe_blocks(parser.body_blocks)

    chosen = main_text if len(main_text) >= 200 else (body_text or main_text)
    if len(chosen) < 120 and parser.meta_descriptions:
        meta = max(parser.meta_descriptions, key=len)
        chosen = f"{meta}\n{chosen}".strip() if chosen else meta

    chosen = re.sub(r"\n{3,}", "\n\n", chosen).strip()
    if len(chosen) > max_chars:
        return chosen[: max_chars - 1].rstrip() + "…"
    return chosen


def _is_stub_summary(summary: str) -> bool:
    s = (summary or "").strip()
    if not s:
        return True
    return s.startswith("Hacker News 热门讨论")


def _should_skip_url(url: str) -> bool:
    if not url:
        return True
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return True
    if parsed.scheme not in ("http", "https"):
        return True
    if parsed.netloc.lower() in _SKIP_HOSTS:
        return True
    path_lower = parsed.path.lower()
    return any(path_lower.endswith(ext) for ext in _SKIP_EXTENSIONS)


async def fetch_cluster_evidence(
    cluster: EventCluster,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    *,
    github_token: str = "",
    max_chars: int = 2400,
) -> dict[str, Any]:
    """Fetch grounded text evidence (abstract, GitHub README, article body, or RSS fallback)."""
    preloaded = str(cluster.primary.extra.get("full_text") or "").strip()
    if len(preloaded) >= 200:
        return {
            "text": preloaded[:max_chars],
            "source_depth": "abstract",
            "fetched_url": cluster.primary.url,
        }

    candidate_urls: list[str] = []
    for raw_url in [cluster.primary.url, *[r.url for r in cluster.related[:2]]]:
        u = (raw_url or "").strip()
        if u and u not in candidate_urls:
            candidate_urls.append(u)

    for url in candidate_urls:
        if _should_skip_url(url):
            continue

        slug = extract_github_repo_slug(url)
        if slug:
            api_url = f"https://api.github.com/repos/{slug}/readme"
            headers = {
                "Accept": "application/vnd.github.raw+json",
                "User-Agent": "DailyAINewsBot/0.2",
            }
            if github_token:
                headers["Authorization"] = f"Bearer {github_token}"
            async with semaphore:
                try:
                    resp = await client.get(api_url, headers=headers)
                    if resp.status_code == 200:
                        cleaned = clean_markdown_text(resp.text[:200_000], max_chars=max_chars)
                        if len(cleaned) >= 160:
                            return {
                                "text": cleaned,
                                "source_depth": "readme",
                                "fetched_url": url,
                            }
                except Exception as exc:
                    logger.debug("GitHub README fetch failed [%s]: %s", slug, exc)
            continue

        async with semaphore:
            try:
                resp = await client.get(
                    url,
                    headers={
                        "User-Agent": _BROWSER_UA,
                        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
                    },
                )
                if resp.status_code == 200:
                    ct = (resp.headers.get("content-type") or "").lower()
                    if "text/plain" in ct:
                        text = re.sub(r"\s+", " ", resp.text[:200_000]).strip()
                        if len(text) >= 220:
                            return {
                                "text": text[:max_chars],
                                "source_depth": "full_text",
                                "fetched_url": url,
                            }
                    elif "html" in ct or not ct:
                        extracted = extract_readable_text(
                            resp.text[:400_000], max_chars=max_chars
                        )
                        if len(extracted) >= 220:
                            return {
                                "text": extracted,
                                "source_depth": "full_text",
                                "fetched_url": url,
                            }
            except Exception as exc:
                logger.debug("Article fetch failed [%s]: %s", url, exc)

    # Fallback to real RSS/corroborated summaries when live page fetch fails or is blocked
    real_summaries: list[str] = []
    for item in [cluster.primary, *cluster.related[:2]]:
        s = (item.summary or "").strip()
        if s and not _is_stub_summary(s) and s not in real_summaries:
            real_summaries.append(s)

    combined_summary = "\n".join(real_summaries).strip()
    if len(combined_summary) >= 180:
        return {
            "text": combined_summary[:max_chars],
            "source_depth": "rss_summary",
            "fetched_url": "",
        }

    fallback_parts = [cluster.primary.title]
    if combined_summary:
        fallback_parts.append(combined_summary)
    elif cluster.primary.summary:
        fallback_parts.append(cluster.primary.summary)
    return {
        "text": "\n".join(fallback_parts)[:max_chars],
        "source_depth": "snippet_only",
        "fetched_url": "",
    }


async def enrich_clusters_with_articles(
    clusters: list[EventCluster],
    *,
    proxy: str = "",
    github_token: str = "",
    max_chars: int = 2400,
    timeout_sec: float = 10.0,
    concurrency: int = 6,
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Concurrently enrich selected EventClusters with article/README/abstract evidence."""
    if not clusters:
        return {}, {}

    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout_sec, connect=6.0),
        "follow_redirects": True,
    }
    if proxy:
        client_kwargs["proxy"] = proxy

    semaphore = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(**client_kwargs) as client:
        results = await asyncio.gather(
            *[
                fetch_cluster_evidence(
                    cluster,
                    client,
                    semaphore,
                    github_token=github_token,
                    max_chars=max_chars,
                )
                for cluster in clusters
            ]
        )

    evidence_map: dict[str, dict[str, Any]] = {}
    depth_counts: dict[str, int] = {}
    for cluster, ev in zip(clusters, results):
        evidence_map[cluster.cluster_id] = ev
        depth = str(ev.get("source_depth") or "snippet_only")
        depth_counts[depth] = depth_counts.get(depth, 0) + 1

    return evidence_map, depth_counts
