from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

import httpx

from daily_news.config import SECTION_META, SECTION_ORDER, Settings
from daily_news.media.podcast import format_duration_mmss
from daily_news.models import DailyDigest, WeeklyDigest

logger = logging.getLogger(__name__)

_PUSHPLUS_SEND_URL = "https://www.pushplus.plus/send"


def _has_real_public_url(settings: Settings) -> bool:
    base = settings.clean_public_base_url
    return bool(base and base.startswith("https://") and "example.github.io" not in base)


def format_daily_pushplus_html(digest: DailyDigest, settings: Settings) -> tuple[str, str]:
    """Build a mobile-friendly HTML digest card for PushPlus personal WeChat delivery."""
    title = f"☀️ AI早报 {digest.date}｜{digest.headline}"
    if len(title) > 95:
        title = title[:94] + "…"

    audio_dur = float(digest.assets.get("audio_duration_sec") or 0)
    dur_str = format_duration_mmss(audio_dur) if audio_dur > 0 else "约4分钟"
    has_public = _has_real_public_url(settings)
    base = settings.clean_public_base_url

    parts: list[str] = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Microsoft YaHei\',sans-serif;color:#0f172a;line-height:1.65;max-width:680px;margin:0 auto;">',
        '<div style="background:linear-gradient(135deg,#0f172a,#1e3a8a);color:#ffffff;padding:18px 20px;border-radius:12px;margin-bottom:16px;">',
        f'<div style="font-size:12px;color:#93c5fd;margin-bottom:6px;">AI 与科技每日早报 · NO.{digest.issue_number:03d} · {html.escape(digest.date)}</div>',
        f'<div style="font-size:18px;font-weight:700;line-height:1.4;margin-bottom:8px;">{html.escape(digest.headline)}</div>',
    ]
    if digest.editor_note:
        parts.append(
            f'<div style="font-size:13px;color:#e2e8f0;background:rgba(255,255,255,0.1);padding:10px 12px;border-radius:8px;border-left:3px solid #38bdf8;">{html.escape(digest.editor_note)}</div>'
        )
    parts.append(
        f'<div style="font-size:12px;color:#cbd5e1;margin-top:10px;">📡 精选 {len(digest.items)} 条 · 🎧 双人科技早茶（{html.escape(dur_str)}）</div>'
    )
    parts.append("</div>")

    audio_rel = str(digest.assets.get("audio_rel") or "")
    poster_rel = str(digest.assets.get("poster_rel") or "")

    if has_public and audio_rel:
        audio_url = f"{base}/{audio_rel.lstrip('/')}"
        parts.append(
            '<div style="background:#eef2ff;border:1px solid #c7d2fe;border-radius:12px;padding:14px 16px;margin-bottom:16px;color:#1e1b4b;">'
            f'<div style="font-size:14.5px;font-weight:700;margin-bottom:4px;">🎧 今日双人科技早茶播客（{html.escape(dur_str)}）</div>'
            f'<div style="font-size:12.5px;color:#4338ca;margin-bottom:8px;">{html.escape(digest.podcast_script.title or "点击下方播放或打开网页版收听")}</div>'
            f'<audio controls preload="metadata" src="{html.escape(audio_url, quote=True)}" style="width:100%;margin-bottom:10px;"></audio>'
            '<div style="display:flex;flex-wrap:wrap;gap:8px;font-size:12.5px;">'
            f'<a href="{html.escape(base + "/", quote=True)}" style="background:#2563eb;color:#ffffff;padding:6px 12px;border-radius:6px;text-decoration:none;font-weight:600;">▶ 打开网页版播放器</a> '
            f'<a href="{html.escape(audio_url, quote=True)}" style="background:#ffffff;color:#2563eb;border:1px solid #93c5fd;padding:6px 12px;border-radius:6px;text-decoration:none;font-weight:600;">🎵 直接播放 MP3</a> '
            f'<a href="{html.escape(base + "/podcast/feed.xml", quote=True)}" style="background:#ffffff;color:#4338ca;border:1px solid #c7d2fe;padding:6px 12px;border-radius:6px;text-decoration:none;">📡 播客 RSS</a>'
            "</div>"
            "</div>"
        )

    for sec_key in SECTION_ORDER:
        sec_items = [it for it in digest.items if it.section == sec_key]
        if not sec_items:
            continue
        meta = SECTION_META[sec_key]
        parts.append(
            f'<div style="margin:18px 0 10px;padding-left:10px;border-left:4px solid {meta["accent"]};font-size:16px;font-weight:700;color:#0f172a;">{html.escape(meta["title"])}</div>'
        )
        for it in sec_items:
            stars = "★" * min(5, max(1, it.importance))
            parts.append(
                '<div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:10px;padding:14px 15px;margin-bottom:12px;">'
            )
            parts.append(
                f'<div style="font-size:12px;color:#64748b;margin-bottom:4px;">{html.escape(it.source_name)} · <span style="color:{meta["accent"]};">{stars}</span></div>'
            )
            parts.append(
                f'<div style="font-size:15px;font-weight:700;margin-bottom:6px;"><a href="{html.escape(it.primary_url, quote=True)}" style="color:#0f172a;text-decoration:none;">{html.escape(it.title_zh)}</a></div>'
            )
            if it.one_liner:
                parts.append(
                    f'<div style="font-size:13px;font-weight:600;color:{meta["accent"]};background:{meta["bg"]};padding:7px 10px;border-radius:6px;margin-bottom:8px;">{html.escape(it.one_liner)}</div>'
                )
            if it.key_facts:
                parts.append('<ul style="margin:0 0 8px 16px;padding:0;font-size:13px;color:#334155;">')
                for fact in it.key_facts:
                    parts.append(f'<li style="margin-bottom:3px;">{html.escape(fact)}</li>')
                parts.append("</ul>")
            if it.so_what:
                parts.append(
                    f'<div style="font-size:12.5px;color:#1e293b;background:#f8fafc;padding:7px 10px;border-radius:6px;"><strong>为什么值得关注：</strong>{html.escape(it.so_what)}</div>'
                )
            if it.open_source_angle:
                parts.append(
                    f'<div style="font-size:12.5px;color:#065f46;background:#ecfdf5;padding:7px 10px;border-radius:6px;margin-top:6px;"><strong>🛠 开源/论文速评：</strong>{html.escape(it.open_source_angle)}</div>'
                )
            parts.append(
                f'<div style="margin-top:8px;font-size:12.5px;"><a href="{html.escape(it.primary_url, quote=True)}" style="color:{meta["accent"]};font-weight:600;">👉 点击查看原文（{html.escape(it.source_name)}）</a></div>'
            )
            parts.append("</div>")

    if has_public:
        if poster_rel:
            poster_url = f"{base}/{poster_rel.lstrip('/')}"
            parts.append(
                '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px;margin-top:16px;font-size:13px;color:#1e293b;">'
                '<div style="font-weight:700;margin-bottom:6px;">🖼 今日高清早报长图（长按保存 / 一键转发微信群与朋友圈）</div>'
                f'<img src="{html.escape(poster_url, quote=True)}" alt="每日早报长图" style="width:100%;height:auto;border-radius:8px;margin-top:6px;" />'
                "</div>"
            )
    else:
        parts.append(
            '<div style="background:#f1f5f9;border-radius:10px;padding:12px 14px;margin-top:14px;font-size:12.5px;color:#475569;">'
            f'🎧 今日双人播客（{html.escape(dur_str)}）与高清长图已生成于本地。接入 GitHub Pages 公网域名（<code>PUBLIC_BASE_URL</code>）后，消息顶部将直接内嵌播客播放器，底部附带高清长图。'
            "</div>"
        )

    parts.append("</div>")
    return title, "\n".join(parts)


def format_weekly_pushplus_html(weekly: WeeklyDigest, settings: Settings) -> tuple[str, str]:
    title = f"🧭 AI科技深度周报 {weekly.week_id}｜{weekly.headline}"
    if len(title) > 95:
        title = title[:94] + "…"

    has_public = _has_real_public_url(settings)
    base = settings.clean_public_base_url

    audio_dur = float(weekly.assets.get("audio_duration_sec") or 0)
    dur_str = format_duration_mmss(audio_dur) if audio_dur > 0 else "约8分钟"
    audio_rel = str(weekly.assets.get("audio_rel") or "")
    poster_rel = str(weekly.assets.get("poster_rel") or "")

    parts: list[str] = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Microsoft YaHei\',sans-serif;color:#0f172a;line-height:1.65;max-width:680px;margin:0 auto;">',
        '<div style="background:linear-gradient(135deg,#0f172a,#312e81);color:#ffffff;padding:18px 20px;border-radius:12px;margin-bottom:16px;">',
        f'<div style="font-size:12px;color:#c7d2fe;margin-bottom:6px;">每周深度科技复盘 · {html.escape(weekly.week_id)} · {html.escape(weekly.date_range)}</div>',
        f'<div style="font-size:18px;font-weight:700;line-height:1.4;margin-bottom:8px;">{html.escape(weekly.headline)}</div>',
        f'<div style="font-size:13px;color:#e2e8f0;">{html.escape(weekly.overview)}</div>',
        "</div>",
    ]

    if has_public and audio_rel:
        audio_url = f"{base}/{audio_rel.lstrip('/')}"
        parts.append(
            '<div style="background:#eef2ff;border:1px solid #c7d2fe;border-radius:12px;padding:14px 16px;margin-bottom:16px;color:#1e1b4b;">'
            f'<div style="font-size:14.5px;font-weight:700;margin-bottom:6px;">🎧 周末深度对谈播客（{html.escape(dur_str)}）</div>'
            f'<audio controls preload="metadata" src="{html.escape(audio_url, quote=True)}" style="width:100%;margin-bottom:10px;"></audio>'
            '<div style="font-size:12.5px;">'
            f'<a href="{html.escape(base + "/", quote=True)}" style="color:#2563eb;font-weight:600;margin-right:12px;">▶ 打开网页版</a>'
            f'<a href="{html.escape(audio_url, quote=True)}" style="color:#2563eb;font-weight:600;margin-right:12px;">🎵 直接播放 MP3</a>'
            f'<a href="{html.escape(base + "/podcast/feed.xml", quote=True)}" style="color:#4338ca;">📡 播客 RSS</a>'
            "</div></div>"
        )

    parts.append('<div style="font-size:16px;font-weight:700;margin:14px 0 8px;">🔥 本周 3 大核心技术趋势</div>')

    for idx, t in enumerate(weekly.top_trends, start=1):
        parts.append(
            '<div style="background:#ffffff;border:1px solid #e2e8f0;border-left:4px solid #4f46e5;border-radius:8px;padding:12px 14px;margin-bottom:10px;">'
            f'<div style="font-size:14.5px;font-weight:700;margin-bottom:4px;">0{idx} · {html.escape(t.title)}</div>'
            f'<div style="font-size:13px;color:#334155;">{html.escape(t.summary)}</div>'
            "</div>"
        )

    if weekly.must_see_projects:
        parts.append('<div style="font-size:16px;font-weight:700;margin:16px 0 8px;">🛠 本周必看开源项目 &amp; 论文</div>')
        for idx, p in enumerate(weekly.must_see_projects, start=1):
            parts.append(
                '<div style="background:#ffffff;border:1px solid #d1fae5;border-radius:8px;padding:12px 14px;margin-bottom:10px;">'
                f'<div style="font-size:14.5px;font-weight:700;"><a href="{html.escape(p.url, quote=True)}" style="color:#065f46;text-decoration:none;">{idx}. {html.escape(p.title)}</a></div>'
                f'<div style="font-size:13px;color:#334155;margin-top:4px;">{html.escape(p.why_notable)}</div>'
                f'<div style="font-size:12.5px;color:#475569;margin-top:4px;"><strong>上手：</strong>{html.escape(p.how_to_use)}</div>'
                "</div>"
            )

    if weekly.next_week_watch:
        parts.append('<div style="background:#fffbeb;border:1px solid #fde68a;border-radius:8px;padding:12px 14px;margin-top:12px;">')
        parts.append('<div style="font-size:14.5px;font-weight:700;color:#92400e;margin-bottom:6px;">🔭 下周重点关注</div><ul style="margin:0 0 0 16px;padding:0;font-size:13px;color:#78350f;">')
        for w in weekly.next_week_watch:
            parts.append(f'<li style="margin-bottom:3px;">{html.escape(w)}</li>')
        parts.append("</ul></div>")

    if has_public and poster_rel:
        poster_url = f"{base}/{poster_rel.lstrip('/')}"
        parts.append(
            '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:14px;margin-top:14px;">'
            '<div style="font-size:13px;font-weight:700;margin-bottom:6px;">🖼 本周深度周报长图（长按保存转发）</div>'
            f'<img src="{html.escape(poster_url, quote=True)}" alt="每周深度周报长图" style="width:100%;height:auto;border-radius:8px;" />'
            "</div>"
        )

    parts.append("</div>")
    return title, "\n".join(parts)


async def _send_pushplus(
    *,
    settings: Settings,
    title: str,
    html_content: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "token": settings.pushplus_token,
        "title": title,
        "content": html_content,
        "template": "html",
        "channel": settings.pushplus_channel,
    }
    if settings.pushplus_topic:
        payload["topic"] = settings.pushplus_topic

    last_err: Exception | None = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(25.0)) as client:
        for attempt in range(1, 4):
            try:
                resp = await client.post(_PUSHPLUS_SEND_URL, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                    wait_s = 2.0 * attempt
                    logger.warning(
                        "PushPlus HTTP %d (attempt %d/3), retrying in %.1fs...",
                        resp.status_code,
                        attempt,
                        wait_s,
                    )
                    await asyncio.sleep(wait_s)
                    continue

                resp.raise_for_status()
                data = resp.json()
                code = int(data.get("code") or 0)
                if code == 200:
                    return {
                        "mode": "pushplus",
                        "channel": settings.pushplus_channel,
                        "msg": data.get("msg"),
                        "data": data.get("data"),
                    }

                if code in (429, 500, 502, 503, 504, 999) and attempt < 3:
                    wait_s = 2.0 * attempt
                    logger.warning(
                        "PushPlus transient error code=%d (attempt %d/3), retrying in %.1fs...",
                        code,
                        attempt,
                        wait_s,
                    )
                    await asyncio.sleep(wait_s)
                    continue

                raise RuntimeError(f"PushPlus send failed: {data}")
            except httpx.RequestError as exc:
                last_err = exc
                if attempt < 3:
                    wait_s = 2.0 * attempt
                    logger.warning(
                        "PushPlus request error (%s: %s, attempt %d/3), retrying in %.1fs...",
                        type(exc).__name__,
                        exc,
                        attempt,
                        wait_s,
                    )
                    await asyncio.sleep(wait_s)
                    continue
                raise RuntimeError(
                    f"PushPlus send failed after 3 attempts ({type(exc).__name__}: {exc})"
                ) from exc

    raise RuntimeError(f"PushPlus send exhausted retries: {last_err}")


async def push_daily_to_pushplus(
    digest: DailyDigest,
    settings: Settings,
) -> dict[str, Any]:
    if not settings.has_pushplus:
        return {"pushed": False}
    title, html_content = format_daily_pushplus_html(digest, settings)
    res = await _send_pushplus(settings=settings, title=title, html_content=html_content)
    logger.info("Pushed daily digest to PushPlus (%s).", settings.pushplus_channel)
    return {"pushed": True, **res}


async def push_weekly_to_pushplus(
    weekly: WeeklyDigest,
    settings: Settings,
) -> dict[str, Any]:
    if not settings.has_pushplus:
        return {"pushed": False}
    title, html_content = format_weekly_pushplus_html(weekly, settings)
    res = await _send_pushplus(settings=settings, title=title, html_content=html_content)
    logger.info("Pushed weekly digest to PushPlus (%s).", settings.pushplus_channel)
    return {"pushed": True, **res}
