from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from daily_news.config import SECTION_META, Settings
from daily_news.media.podcast import format_duration_mmss
from daily_news.models import DailyDigest, WeeklyDigest

logger = logging.getLogger(__name__)

_ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
_ATOM_NS = "http://www.w3.org/2005/Atom"

ET.register_namespace("itunes", _ITUNES_NS)
ET.register_namespace("atom", _ATOM_NS)


def _rfc2822(iso_str: str, fallback_date: str = "") -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return format_datetime(dt)
    except Exception:
        if fallback_date:
            try:
                dt = datetime.strptime(fallback_date, "%Y-%m-%d").replace(
                    hour=8, tzinfo=timezone.utc
                )
                return format_datetime(dt)
            except Exception:
                pass
        return format_datetime(datetime.now(timezone.utc))


def _join_public_url(base_url: str, rel_path: str) -> str:
    clean_rel = "/".join(quote(seg) for seg in rel_path.lstrip("/").split("/"))
    return f"{base_url.rstrip('/')}/{clean_rel}"


def _is_inside_dir(target: Path, parent: Path) -> bool:
    try:
        target.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _asset_exists(site_dir: Path, rel_path: str, verify_local: bool) -> bool:
    if not rel_path:
        return False
    if not verify_local:
        return True
    return (site_dir / rel_path.lstrip("/")).is_file()


def _daily_show_notes(
    digest: DailyDigest,
    base_url: str,
    *,
    site_dir: Path | None = None,
    verify_local: bool = False,
) -> str:
    lines: list[str] = []
    if digest.podcast_script.summary:
        lines.append(digest.podcast_script.summary)
    elif digest.editor_note:
        lines.append(digest.editor_note)

    lines.append("")
    lines.append("【本期精选资讯与原文直达】")
    for idx, it in enumerate(digest.items, start=1):
        sec_short = SECTION_META.get(it.section, {}).get("short", it.section)
        lines.append(f"{idx}. [{sec_short}] {it.title_zh}")
        if it.one_liner:
            lines.append(f"   亮点：{it.one_liner}")
        lines.append(f"   原文（{it.source_name}）：{it.primary_url}")

    poster_rel = str(digest.assets.get("poster_rel") or "")
    if poster_rel and (
        site_dir is None or _asset_exists(site_dir, poster_rel, verify_local)
    ):
        lines.append("")
        lines.append(f"高清早报长图：{_join_public_url(base_url, poster_rel)}")
    return "\n".join(lines)


def _weekly_show_notes(
    weekly: WeeklyDigest,
    base_url: str,
    *,
    site_dir: Path | None = None,
    verify_local: bool = False,
) -> str:
    lines = [weekly.overview, "", "【本周 3 大核心趋势】"]
    for idx, t in enumerate(weekly.top_trends, start=1):
        lines.append(f"{idx}. {t.title}：{t.summary}")

    if weekly.must_see_projects:
        lines.append("")
        lines.append("【本周必看开源项目 / 论文】")
        for idx, p in enumerate(weekly.must_see_projects, start=1):
            lines.append(f"{idx}. {p.title} - {p.why_notable} ({p.url})")

    poster_rel = str(weekly.assets.get("poster_rel") or "")
    if poster_rel and (
        site_dir is None or _asset_exists(site_dir, poster_rel, verify_local)
    ):
        lines.append("")
        lines.append(f"周报长图：{_join_public_url(base_url, poster_rel)}")
    return "\n".join(lines)


def build_podcast_rss(
    daily_digests: list[DailyDigest],
    weekly_digests: list[WeeklyDigest],
    output_path: Path,
    settings: Settings,
    max_episodes: int = 45,
) -> Path:
    """Build an Apple Podcasts / Xiaoyuzhou / Pocket Casts compliant RSS 2.0 XML."""
    base_url = settings.clean_public_base_url
    feed_url = _join_public_url(base_url, "podcast/feed.xml")
    cover_url = _join_public_url(base_url, "podcast/cover.png")

    rss = ET.Element(
        "rss",
        {
            "version": "2.0",
            f"{{{_ITUNES_NS}}}version": "1.0",
        },
    )
    # Clean standard RSS root attributes
    rss.attrib.pop(f"{{{_ITUNES_NS}}}version", None)

    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = settings.podcast_title
    ET.SubElement(channel, "link").text = f"{base_url}/"
    ET.SubElement(channel, "language").text = "zh-cn"
    ET.SubElement(channel, "description").text = settings.podcast_subtitle
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(settings.now())
    ET.SubElement(channel, "generator").text = "Daily AI News Engine"

    ET.SubElement(
        channel,
        f"{{{_ATOM_NS}}}link",
        {"href": feed_url, "rel": "self", "type": "application/rss+xml"},
    )

    ET.SubElement(channel, f"{{{_ITUNES_NS}}}author").text = settings.podcast_author
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}subtitle").text = settings.podcast_subtitle
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}summary").text = settings.podcast_subtitle
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}explicit").text = "false"
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}type").text = "episodic"
    ET.SubElement(channel, f"{{{_ITUNES_NS}}}image", {"href": cover_url})

    owner = ET.SubElement(channel, f"{{{_ITUNES_NS}}}owner")
    ET.SubElement(owner, f"{{{_ITUNES_NS}}}name").text = settings.podcast_author
    ET.SubElement(owner, f"{{{_ITUNES_NS}}}email").text = settings.podcast_email

    cat = ET.SubElement(channel, f"{{{_ITUNES_NS}}}category", {"text": "Technology"})
    ET.SubElement(cat, f"{{{_ITUNES_NS}}}category", {"text": "Tech News"})

    # Combine daily and weekly episodes whose MP3s are available
    verify_local = _is_inside_dir(output_path, settings.site_dir)
    entries: list[tuple[str, dict[str, Any]]] = []
    for d in daily_digests:
        audio_rel = str(d.assets.get("audio_rel") or "")
        if not _asset_exists(settings.site_dir, audio_rel, verify_local):
            continue
        entries.append(
            (
                d.generated_at or d.date,
                {
                    "guid": f"daily-{d.date}",
                    "title": d.podcast_script.title or f"第{d.issue_number}期｜{d.headline}",
                    "summary": d.podcast_script.summary or d.editor_note,
                    "description": _daily_show_notes(
                        d,
                        base_url,
                        site_dir=settings.site_dir,
                        verify_local=verify_local,
                    ),
                    "pub_date": _rfc2822(d.generated_at, d.date),
                    "audio_url": _join_public_url(base_url, audio_rel),
                    "audio_bytes": int(d.assets.get("audio_bytes") or 0),
                    "duration": format_duration_mmss(
                        float(d.assets.get("audio_duration_sec") or 0)
                    ),
                    "episode_num": d.issue_number,
                    "link": f"{base_url}/#daily-{d.date}",
                },
            )
        )

    for w in weekly_digests:
        audio_rel = str(w.assets.get("audio_rel") or "")
        if not _asset_exists(settings.site_dir, audio_rel, verify_local):
            continue
        entries.append(
            (
                w.generated_at or w.week_id,
                {
                    "guid": f"weekly-{w.week_id}",
                    "title": f"【周末深度】{w.podcast_script.title or w.headline}",
                    "summary": w.podcast_script.summary or w.overview,
                    "description": _weekly_show_notes(
                        w,
                        base_url,
                        site_dir=settings.site_dir,
                        verify_local=verify_local,
                    ),
                    "pub_date": _rfc2822(w.generated_at),
                    "audio_url": _join_public_url(base_url, audio_rel),
                    "audio_bytes": int(w.assets.get("audio_bytes") or 0),
                    "duration": format_duration_mmss(
                        float(w.assets.get("audio_duration_sec") or 0)
                    ),
                    "episode_num": None,
                    "link": f"{base_url}/#weekly-{w.week_id}",
                },
            )
        )

    entries.sort(key=lambda pair: pair[0], reverse=True)

    for _, ep in entries[:max_episodes]:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = ep["title"]
        ET.SubElement(item, "link").text = ep["link"]
        guid = ET.SubElement(item, "guid", {"isPermaLink": "false"})
        guid.text = ep["guid"]
        ET.SubElement(item, "pubDate").text = ep["pub_date"]
        ET.SubElement(item, "description").text = ep["description"]
        ET.SubElement(item, f"{{{_ITUNES_NS}}}summary").text = ep["summary"]
        ET.SubElement(item, f"{{{_ITUNES_NS}}}author").text = settings.podcast_author
        ET.SubElement(item, f"{{{_ITUNES_NS}}}duration").text = ep["duration"]
        ET.SubElement(item, f"{{{_ITUNES_NS}}}explicit").text = "false"
        ET.SubElement(item, f"{{{_ITUNES_NS}}}episodeType").text = "full"
        if ep["episode_num"]:
            ET.SubElement(item, f"{{{_ITUNES_NS}}}episode").text = str(ep["episode_num"])
        ET.SubElement(
            item,
            "enclosure",
            {
                "url": ep["audio_url"],
                "length": str(max(1, ep["audio_bytes"])),
                "type": "audio/mpeg",
            },
        )

    ET.indent(rss, space="  ")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    xml_bytes = ET.tostring(rss, encoding="utf-8", xml_declaration=True)
    output_path.write_bytes(xml_bytes)
    logger.info(
        "Podcast RSS feed written: %s (%d episodes)",
        output_path,
        min(len(entries), max_episodes),
    )
    return output_path
