from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image
from playwright.async_api import async_playwright

from daily_news.config import SECTION_META, SECTION_ORDER, Settings
from daily_news.media.podcast import format_duration_mmss
from daily_news.models import DailyDigest, WeeklyDigest

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )


def _detect_local_browser_executable() -> str | None:
    env_path = os.getenv("CHROMIUM_PATH", "").strip()
    if env_path and Path(env_path).exists():
        return env_path

    candidates = [
        # Windows Chrome / Edge
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        # Linux Chrome / Chromium (Docker / CI)
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    return None


async def _render_html_to_png(
    html_content: str,
    output_path: Path,
    *,
    width: int = 750,
    fixed_height: int | None = None,
    device_scale_factor: int = 2,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "args": [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--font-render-hinting=medium",
        ],
    }

    async with async_playwright() as p:
        browser = None
        # Prefer Playwright bundled Chromium first if installed; else reuse local Chrome/Edge
        try:
            browser = await p.chromium.launch(**launch_kwargs)
        except Exception as bundled_err:
            local_exe = _detect_local_browser_executable()
            if not local_exe:
                raise RuntimeError(
                    "未找到可用的 Chromium/Chrome 浏览器。请运行 `playwright install chromium` "
                    "或确保本机已安装 Chrome/Edge。"
                ) from bundled_err
            logger.info("Using local system browser for rendering: %s", local_exe)
            launch_kwargs["executable_path"] = local_exe
            browser = await p.chromium.launch(**launch_kwargs)

        try:
            context = await browser.new_context(
                viewport={"width": width, "height": fixed_height or 1200},
                device_scale_factor=device_scale_factor,
            )
            page = await context.new_page()
            await page.set_content(html_content, wait_until="load")
            await page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")

            if fixed_height is not None:
                await page.screenshot(
                    path=str(output_path),
                    clip={"x": 0, "y": 0, "width": width, "height": fixed_height},
                )
            else:
                root_el = await page.query_selector(".poster-root")
                if root_el:
                    await root_el.screenshot(path=str(output_path))
                else:
                    await page.screenshot(path=str(output_path), full_page=True)
        finally:
            await browser.close()

    logger.info("Rendered PNG: %s (%.1f KB)", output_path, output_path.stat().st_size / 1024.0)
    return output_path


def _weekday_zh(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return _WEEKDAYS_ZH[dt.weekday()]
    except Exception:
        return ""


async def render_daily_poster(
    digest: DailyDigest,
    output_path: Path,
    settings: Settings,
) -> Path:
    env = _jinja_env()
    template = env.get_template("daily_poster.html")

    grouped_sections = []
    for sec_key in SECTION_ORDER:
        sec_items = [it for it in digest.items if it.section == sec_key]
        if sec_items:
            grouped_sections.append(
                {
                    "key": sec_key,
                    "meta": SECTION_META[sec_key],
                    "entries": sec_items,
                }
            )

    audio_dur = float(digest.assets.get("audio_duration_sec") or 0)
    html_content = template.render(
        digest=digest,
        weekday=_weekday_zh(digest.date),
        sections=grouped_sections,
        podcast_title=settings.podcast_title,
        podcast_duration=format_duration_mmss(audio_dur) if audio_dur > 0 else "约 4 分钟",
        host_a=settings.podcast_host_a_name,
        host_b=settings.podcast_host_b_name,
        is_dual=(settings.podcast_style != "single"),
        is_demo=(digest.stats.get("mode") == "demo"),
    )
    return await _render_html_to_png(
        html_content,
        output_path,
        width=750,
        fixed_height=None,
        device_scale_factor=2,
    )


async def render_weekly_poster(
    weekly: WeeklyDigest,
    output_path: Path,
    settings: Settings,
) -> Path:
    env = _jinja_env()
    template = env.get_template("weekly_poster.html")
    audio_dur = float(weekly.assets.get("audio_duration_sec") or 0)
    html_content = template.render(
        weekly=weekly,
        podcast_title=settings.podcast_title,
        podcast_duration=format_duration_mmss(audio_dur) if audio_dur > 0 else "约 8 分钟",
    )
    return await _render_html_to_png(
        html_content,
        output_path,
        width=750,
        fixed_height=None,
        device_scale_factor=2,
    )


async def render_podcast_cover(
    output_path: Path,
    settings: Settings,
) -> Path:
    """Render an Apple Podcasts / Xiaoyuzhou compliant 1400x1400 square PNG cover."""
    env = _jinja_env()
    template = env.get_template("podcast_cover.html")
    html_content = template.render(
        title=settings.podcast_title,
        subtitle=settings.podcast_subtitle,
        host_a=settings.podcast_host_a_name,
        host_b=settings.podcast_host_b_name,
        is_dual=(settings.podcast_style != "single"),
    )
    return await _render_html_to_png(
        html_content,
        output_path,
        width=700,
        fixed_height=700,
        device_scale_factor=2,  # 700 * 2 = 1400x1400 exact
    )


def render_site_index(
    daily_digests: list[DailyDigest],
    weekly_digests: list[WeeklyDigest],
    output_path: Path,
    settings: Settings,
) -> Path:
    """Render lightweight static index.html for local preview & GitHub Pages."""
    env = _jinja_env()
    template = env.get_template("site_index.html")
    latest = daily_digests[0] if daily_digests else None
    latest_sections = []
    if latest:
        for sec_key in SECTION_ORDER:
            sec_items = [it for it in latest.items if it.section == sec_key]
            if sec_items:
                latest_sections.append(
                    {
                        "key": sec_key,
                        "meta": SECTION_META[sec_key],
                        "entries": sec_items,
                    }
                )

    html_content = template.render(
        settings=settings,
        latest=latest,
        latest_sections=latest_sections,
        daily_digests=daily_digests[:30],
        weekly_digests=weekly_digests[:12],
        rss_url=f"{settings.clean_public_base_url}/podcast/feed.xml",
        format_duration=format_duration_mmss,
        section_meta=SECTION_META,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_content, encoding="utf-8")
    return output_path


def prepare_wecom_image(png_path: Path, max_bytes: int = 1_900_000) -> tuple[bytes, str]:
    """Ensure poster image stays under WeCom's 2MB image limit without losing legibility.

    Returns (image_bytes, filename).
    """
    raw = png_path.read_bytes()
    if len(raw) <= max_bytes:
        return raw, png_path.name

    logger.info(
        "Poster PNG is %.2f MB (> %.2f MB WeCom limit); compressing to crisp JPEG...",
        len(raw) / (1024 * 1024),
        max_bytes / (1024 * 1024),
    )
    from io import BytesIO

    with Image.open(png_path) as img:
        rgb = img.convert("RGB")
        for quality in (92, 85, 78, 70):
            buf = BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            if len(data) <= max_bytes:
                return data, png_path.with_suffix(".jpg").name

        # Last resort: scale width to 1200px
        ratio = 1200.0 / rgb.width
        resized = rgb.resize((1200, int(rgb.height * ratio)), Image.LANCZOS)
        buf = BytesIO()
        resized.save(buf, format="JPEG", quality=82, optimize=True)
        return buf.getvalue(), png_path.with_suffix(".jpg").name
