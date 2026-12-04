from __future__ import annotations

import base64
import hashlib
import html
import logging
from pathlib import Path
from typing import Any

import httpx

from daily_news.config import SECTION_META, SECTION_ORDER, Settings
from daily_news.media.podcast import format_duration_mmss
from daily_news.media.poster import prepare_wecom_image
from daily_news.models import DailyDigest, WeeklyDigest

logger = logging.getLogger(__name__)

_WECOM_API = "https://qyapi.weixin.qq.com/cgi-bin"


def split_utf8_chunks(text: str, max_bytes: int = 1950) -> list[str]:
    """Split text cleanly along line boundaries so every chunk stays under WeCom's 2048B limit."""
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_bytes = 0

    for line in text.splitlines():
        line_bytes = len((line + "\n").encode("utf-8"))
        if current_lines and current_bytes + line_bytes > max_bytes:
            chunks.append("\n".join(current_lines).strip())
            current_lines = [line]
            current_bytes = line_bytes
        else:
            current_lines.append(line)
            current_bytes += line_bytes

    if current_lines:
        chunks.append("\n".join(current_lines).strip())
    return chunks


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _esc_href(url: str) -> str:
    return html.escape(url or "", quote=True)


def format_daily_for_personal_wechat(digest: DailyDigest, settings: Settings) -> str:
    """Format daily digest as WeCom App `text` (renders clickable <a> links inside Personal WeChat!)."""
    audio_dur = float(digest.assets.get("audio_duration_sec") or 0)
    dur_str = format_duration_mmss(audio_dur) if audio_dur > 0 else "约4分钟"

    lines = [
        f"☀️ AI 与科技早报｜{_esc(digest.date)}（第{digest.issue_number}期）",
        f"【{_esc(digest.headline)}】",
    ]
    if digest.editor_note:
        lines.append(_esc(digest.editor_note))
    lines.append("")

    for sec_key in SECTION_ORDER:
        sec_items = [it for it in digest.items if it.section == sec_key]
        if not sec_items:
            continue
        meta = SECTION_META[sec_key]
        lines.append(f"▍{_esc(meta['title'])}")
        for it in sec_items:
            stars = "★" * min(5, max(1, it.importance))
            lines.append(f"• {_esc(it.title_zh)} ({stars})")
            if it.one_liner:
                lines.append(f"  {_esc(it.one_liner)}")
            lines.append(
                f'  👉 <a href="{_esc_href(it.primary_url)}">原文：{_esc(it.source_name)}</a>'
            )
        lines.append("")

    base = settings.clean_public_base_url
    if base and "example.github.io" not in base:
        lines.append(
            f'🎧 双人早茶播客（{_esc(dur_str)}）：<a href="{_esc_href(base + "/")}">在线收听 &amp; 完整网页版</a>'
        )
        lines.append(
            f'📡 播客 RSS：<a href="{_esc_href(base + "/podcast/feed.xml")}">订阅地址</a>'
        )
    else:
        lines.append(f"🎧 今日双人播客（{_esc(dur_str)}）与高清早报长图已同步生成（见下图👇）")

    return "\n".join(lines).strip()


def format_daily_for_webhook_markdown(digest: DailyDigest, settings: Settings) -> str:
    """Format daily digest as WeCom Group Bot Markdown."""
    lines = [
        f"## ☀️ AI 与科技早报｜{digest.date}（第{digest.issue_number}期）",
        f"> **{digest.headline}**",
    ]
    if digest.editor_note:
        lines.append(f"> {digest.editor_note}")
    lines.append("")

    for sec_key in SECTION_ORDER:
        sec_items = [it for it in digest.items if it.section == sec_key]
        if not sec_items:
            continue
        lines.append(f"### {SECTION_META[sec_key]['title']}")
        for it in sec_items:
            lines.append(f"- **[{it.title_zh}]({it.primary_url})** `{it.source_name}`")
            if it.one_liner:
                lines.append(f"  {it.one_liner}")
        lines.append("")

    base = settings.clean_public_base_url
    if base and "example.github.io" not in base:
        lines.append(
            f"🎧 [打开网页版与播客]({base}/) ｜ 📡 [播客 RSS]({base}/podcast/feed.xml)"
        )
    return "\n".join(lines).strip()


def format_weekly_for_personal_wechat(weekly: WeeklyDigest, settings: Settings) -> str:
    lines = [
        f"🧭 AI 与科技深度周报｜{_esc(weekly.week_id)}",
        f"【{_esc(weekly.headline)}】",
        f"周期：{_esc(weekly.date_range)}",
        _esc(weekly.overview),
        "",
        "▍本周 3 大核心趋势",
    ]
    for idx, t in enumerate(weekly.top_trends, start=1):
        lines.append(f"{idx}. {_esc(t.title)}：{_esc(t.summary)}")

    if weekly.must_see_projects:
        lines.append("")
        lines.append("▍本周必看开源项目 / 论文")
        for idx, p in enumerate(weekly.must_see_projects[:5], start=1):
            lines.append(
                f'{idx}. <a href="{_esc_href(p.url)}">{_esc(p.title)}</a> — {_esc(p.why_notable)}'
            )

    base = settings.clean_public_base_url
    if base and "example.github.io" not in base:
        lines.append("")
        lines.append(
            f'🎧 <a href="{_esc_href(base + "/")}">收听周末深度播客 &amp; 查看周报长图</a>'
        )
    return "\n".join(lines).strip()


def format_weekly_for_webhook_markdown(weekly: WeeklyDigest, settings: Settings) -> str:
    """Format weekly digest as WeCom Group Bot Markdown (without raw HTML <a> tags)."""
    lines = [
        f"## 🧭 AI 与科技深度周报｜{weekly.week_id}",
        f"> **{weekly.headline}**（{weekly.date_range}）",
        weekly.overview,
        "",
        "### 🔥 本周 3 大核心趋势",
    ]
    for idx, t in enumerate(weekly.top_trends, start=1):
        lines.append(f"{idx}. **{t.title}**：{t.summary}")

    if weekly.must_see_projects:
        lines.append("")
        lines.append("### 🛠 本周必看开源项目 / 论文")
        for idx, p in enumerate(weekly.must_see_projects[:5], start=1):
            lines.append(f"{idx}. **[{p.title}]({p.url})** — {p.why_notable}")

    base = settings.clean_public_base_url
    if base and "example.github.io" not in base:
        lines.append("")
        lines.append(
            f"🎧 [收听周末深度播客 & 查看周报长图]({base}/) ｜ 📡 [播客 RSS]({base}/podcast/feed.xml)"
        )
    return "\n".join(lines).strip()


async def _get_app_access_token(
    client: httpx.AsyncClient, corp_id: str, secret: str
) -> str:
    resp = await client.get(
        f"{_WECOM_API}/gettoken",
        params={"corpid": corp_id, "corpsecret": secret},
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("errcode", 0) != 0:
        raise RuntimeError(f"WeCom gettoken error: {data}")
    return str(data["access_token"])


async def _push_via_wecom_app(
    settings: Settings,
    text_body: str,
    poster_path: Path | None,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
        token = await _get_app_access_token(
            client, settings.wecom_corp_id, settings.wecom_secret
        )
        agent_id = int(settings.wecom_agent_id)
        chunks = split_utf8_chunks(text_body, max_bytes=1950)
        msg_ids: list[str] = []

        for chunk in chunks:
            resp = await client.post(
                f"{_WECOM_API}/message/send",
                params={"access_token": token},
                json={
                    "touser": settings.wecom_to_user,
                    "msgtype": "text",
                    "agentid": agent_id,
                    "text": {"content": chunk},
                    "safe": 0,
                },
            )
            resp.raise_for_status()
            res = resp.json()
            if res.get("errcode", 0) != 0:
                raise RuntimeError(f"WeCom app text send failed: {res}")
            msg_ids.append(str(res.get("msgid", "")))

        image_sent = False
        if poster_path and poster_path.exists():
            img_bytes, img_name = prepare_wecom_image(poster_path)
            content_type = "image/jpeg" if img_name.endswith(".jpg") else "image/png"
            up_resp = await client.post(
                f"{_WECOM_API}/media/upload",
                params={"access_token": token, "type": "image"},
                files={"media": (img_name, img_bytes, content_type)},
            )
            up_resp.raise_for_status()
            up_data = up_resp.json()
            if up_data.get("errcode", 0) != 0:
                raise RuntimeError(f"WeCom media upload failed: {up_data}")
            media_id = str(up_data["media_id"])

            img_resp = await client.post(
                f"{_WECOM_API}/message/send",
                params={"access_token": token},
                json={
                    "touser": settings.wecom_to_user,
                    "msgtype": "image",
                    "agentid": agent_id,
                    "image": {"media_id": media_id},
                    "safe": 0,
                },
            )
            img_resp.raise_for_status()
            img_data = img_resp.json()
            if img_data.get("errcode", 0) != 0:
                raise RuntimeError(f"WeCom app image send failed: {img_data}")
            image_sent = True

    return {"mode": "app", "text_chunks": len(chunks), "image_sent": image_sent, "msg_ids": msg_ids}


async def _push_via_webhook(
    webhook_url: str,
    markdown_body: str,
    poster_path: Path | None,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
        md_chunks = split_utf8_chunks(markdown_body, max_bytes=3900)
        for chunk in md_chunks:
            resp = await client.post(
                webhook_url,
                json={"msgtype": "markdown", "markdown": {"content": chunk}},
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode", 0) != 0:
                raise RuntimeError(f"WeCom webhook markdown failed: {data}")

        image_sent = False
        if poster_path and poster_path.exists():
            img_bytes, _ = prepare_wecom_image(poster_path, max_bytes=1_900_000)
            b64 = base64.b64encode(img_bytes).decode("ascii")
            md5 = hashlib.md5(img_bytes).hexdigest()
            resp = await client.post(
                webhook_url,
                json={"msgtype": "image", "image": {"base64": b64, "md5": md5}},
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode", 0) != 0:
                raise RuntimeError(f"WeCom webhook image failed: {data}")
            image_sent = True

    return {"mode": "webhook", "markdown_chunks": len(md_chunks), "image_sent": image_sent}


async def push_daily_to_wecom(
    digest: DailyDigest,
    poster_path: Path | None,
    settings: Settings,
) -> dict[str, Any]:
    results: dict[str, Any] = {"pushed": False, "channels": []}

    if settings.has_wecom_app:
        text_body = format_daily_for_personal_wechat(digest, settings)
        res = await _push_via_wecom_app(settings, text_body, poster_path)
        results["channels"].append(res)
        results["pushed"] = True
        logger.info("Pushed daily digest to WeCom Self-Built App (syncs to Personal WeChat).")

    if settings.has_wecom_webhook:
        md_body = format_daily_for_webhook_markdown(digest, settings)
        res = await _push_via_webhook(settings.wecom_webhook_url, md_body, poster_path)
        results["channels"].append(res)
        results["pushed"] = True
        logger.info("Pushed daily digest to WeCom Group Bot Webhook.")

    if not results["pushed"]:
        logger.info("WeCom credentials not configured; skipping push.")
    return results


async def push_weekly_to_wecom(
    weekly: WeeklyDigest,
    poster_path: Path | None,
    settings: Settings,
) -> dict[str, Any]:
    results: dict[str, Any] = {"pushed": False, "channels": []}
    if settings.has_wecom_app:
        text_body = format_weekly_for_personal_wechat(weekly, settings)
        res = await _push_via_wecom_app(settings, text_body, poster_path)
        results["channels"].append(res)
        results["pushed"] = True

    if settings.has_wecom_webhook:
        md_body = format_weekly_for_webhook_markdown(weekly, settings)
        res = await _push_via_webhook(settings.wecom_webhook_url, md_body, poster_path)
        results["channels"].append(res)
        results["pushed"] = True

    return results
