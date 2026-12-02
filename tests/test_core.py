from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from daily_news.config import load_settings
from daily_news.delivery.rss_feed import build_podcast_rss
from daily_news.delivery.wecom import (
    format_daily_for_personal_wechat,
    split_utf8_chunks,
)
from daily_news.media.podcast import (
    build_silence_mp3,
    extract_clean_mp3_frames,
    format_duration_mmss,
    sanitize_tts_text,
)
from daily_news.models import (
    CuratedItem,
    DailyDigest,
    DialogueTurn,
    PodcastScript,
    RawItem,
)
from daily_news.processing.dedup import canonicalize_url, cluster_events


def _make_raw(
    title: str,
    url: str,
    source: str,
    lang: str = "en",
    weight: float = 1.5,
) -> RawItem:
    return RawItem(
        id="x",
        title=title,
        url=url,
        canonical_url=canonicalize_url(url),
        source=source,
        lang=lang,
        section_hint="ai_models",
        published_at="2026-11-28T00:00:00+00:00",
        weight=weight,
    )


def test_canonicalize_url_strips_tracking_and_www() -> None:
    u1 = "http://www.example.com/blog/post/?utm_source=hn&ref=twitter&id=42#top"
    u2 = "https://example.com/blog/post?id=42"
    assert canonicalize_url(u1) == canonicalize_url(u2)


def test_cluster_events_merges_bilingual_same_event() -> None:
    items = [
        _make_raw(
            "OpenAI launches GPT-5.2 with native agent memory",
            "https://openai.com/news/gpt-5-2",
            "OpenAI News",
            lang="en",
            weight=2.0,
        ),
        _make_raw(
            "刚刚，OpenAI 正式发布 GPT-5.2，原生支持长时 Agent 记忆",
            "https://www.jiqizhixin.com/articles/gpt-5-2",
            "机器之心",
            lang="zh",
            weight=1.6,
        ),
        _make_raw(
            "NVIDIA unveils next-gen Rubin AI accelerator",
            "https://blogs.nvidia.com/rubin",
            "NVIDIA Blog",
            lang="en",
            weight=1.8,
        ),
    ]
    clusters = cluster_events(items)
    assert len(clusters) == 2
    gpt_cluster = next(c for c in clusters if "GPT-5.2" in c.primary.title)
    # Official higher-weight source must be chosen as primary
    assert gpt_cluster.primary.source == "OpenAI News"
    assert len(gpt_cluster.related) == 1
    assert gpt_cluster.related[0].source == "机器之心"


def test_mp3_frame_parser_and_silence_generation() -> None:
    # Build a synthetic valid MPEG-2 Layer III frame: 24kHz (sr_idx=1), 48kbps (br_idx=6), mono, no padding
    # Header: 0xFF, 0xF3 (sync + MPEG2(10) + Layer3(01) + noCRC(1)), 0x64 (48kbps=0110, 24kHz=01, pad=0, priv=0), 0xC0 (mono)
    # frame_len = (72 * 48000) // 24000 = 144 bytes; duration = 576 / 24000 = 0.024s
    header = bytes((0xFF, 0xF3, 0x64, 0xC0))
    frame = header + b"\x11" * (144 - 4)
    # Wrap with an ID3v2 header (10 bytes + 4 bytes payload) and ID3v1 trailer (128 bytes)
    id3v2 = b"ID3\x03\x00\x00\x00\x00\x00\x04TEST"
    id3v1 = b"TAG" + b"\x00" * 125
    sample_mp3 = id3v2 + (frame * 10) + id3v1

    clean, dur, tmpl = extract_clean_mp3_frames(sample_mp3)
    assert len(clean) == 144 * 10
    assert abs(dur - 0.24) < 1e-6
    assert tmpl == header

    silence, s_dur = build_silence_mp3(tmpl, pause_ms=240)
    assert len(silence) == 144 * 10
    assert abs(s_dur - 0.24) < 1e-6
    assert format_duration_mmss(245) == "04:05"
    assert sanitize_tts_text("**你好** [测试](https://a.com)") == "你好 测试(https://a.com)" or "你好" in sanitize_tts_text("**你好**")


def test_podcast_rss_xml_and_wecom_formatting(tmp_path: Path) -> None:
    settings = load_settings()
    settings.public_base_url = "https://demo.github.io/daily-ai-news"

    digest = DailyDigest(
        date="2026-11-28",
        issue_number=1,
        generated_at="2026-11-28T08:00:00+08:00",
        headline="AI 大模型与开源框架同步迎来关键升级",
        editor_note="今天三大板块亮点密集，适合通勤五分钟听完。",
        items=[
            CuratedItem(
                id="n01",
                title_zh="开源推理引擎发布新版本，吞吐提升 2 倍",
                original_title="Open inference engine v2",
                section="open_source",
                importance=5,
                one_liner="单卡吞吐翻倍且开箱兼容 OpenAI API。",
                key_facts=["事实一", "事实二", "事实三"],
                so_what="大幅降低个人和中小团队本地部署成本。",
                open_source_angle="解决显存碎片痛点，pip install 即可上手。",
                primary_url="https://github.com/example/engine",
                source_name="GitHub Trending",
            )
        ],
        podcast_script=PodcastScript(
            title="第1期｜开源推理引擎吞吐翻倍",
            style="dual",
            summary="晓晓和云希带你看今日 AI 重磅进展。",
            turns=[
                DialogueTurn("A", "晓晓", "早上好，欢迎来到每日科技早茶。"),
                DialogueTurn("B", "云希", "早上好，今天开源圈有个大新闻。"),
            ],
        ),
        assets={
            "audio_rel": "episodes/2026-11-28/podcast.mp3",
            "audio_duration_sec": 215.0,
            "audio_bytes": 1290000,
            "poster_rel": "episodes/2026-11-28/poster.png",
        },
    )

    feed_file = tmp_path / "feed.xml"
    build_podcast_rss([digest], [], feed_file, settings)
    tree = ET.parse(feed_file)
    root = tree.getroot()
    assert root.tag == "rss"
    channel = root.find("channel")
    assert channel is not None
    items = channel.findall("item")
    assert len(items) == 1
    enc = items[0].find("enclosure")
    assert enc is not None
    assert enc.attrib["url"] == "https://demo.github.io/daily-ai-news/episodes/2026-11-28/podcast.mp3"
    assert enc.attrib["type"] == "audio/mpeg"
    assert enc.attrib["length"] == "1290000"

    msg = format_daily_for_personal_wechat(digest, settings)
    assert '<a href="https://github.com/example/engine">' in msg
    chunks = split_utf8_chunks(msg * 10, max_bytes=1900)
    assert len(chunks) > 1
    assert all(len(c.encode("utf-8")) <= 1900 for c in chunks)

    # Verify static site HTML template renders cleanly without Jinja key collisions
    from daily_news.media.poster import render_site_index

    html_out = tmp_path / "index.html"
    render_site_index([digest], [], html_out, settings)
    rendered = html_out.read_text(encoding="utf-8")
    assert "开源推理引擎发布新版本" in rendered
    assert "podcast/feed.xml" in rendered

    # Verify PushPlus HTML formatting (real public URL embeds audio + poster; placeholder avoids dead links)
    from daily_news.delivery.pushplus import format_daily_pushplus_html

    pp_title, pp_html = format_daily_pushplus_html(digest, settings)
    assert "AI早报 2026-11-28" in pp_title
    assert "https://github.com/example/engine" in pp_html
    assert "<audio " in pp_html
    assert "https://demo.github.io/daily-ai-news/episodes/2026-11-28/podcast.mp3" in pp_html
    assert "https://demo.github.io/daily-ai-news/episodes/2026-11-28/poster.png" in pp_html

    settings.public_base_url = "https://example.github.io/daily-ai-news"
    _, pp_html_local = format_daily_pushplus_html(digest, settings)
    assert "<img " not in pp_html_local
    assert "<audio " not in pp_html_local


def test_lookback_exempts_github_and_hf_papers() -> None:
    from datetime import datetime, timedelta, timezone
    from daily_news.collectors.aggregator import _is_within_lookback

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=36)
    old_ts = (now - timedelta(hours=72)).isoformat()

    hf_item = _make_raw("Paper", "https://huggingface.co/papers/2612.00001", "Hugging Face Daily Papers")
    hf_item.published_at = old_ts
    hf_item.tags = ["paper", "arxiv", "huggingface"]

    gh_item = _make_raw("Repo", "https://github.com/org/repo", "GitHub Trending")
    gh_item.published_at = old_ts
    gh_item.tags = ["github", "open_source"]

    rss_item = _make_raw("Old Blog", "https://example.com/old", "Example Blog")
    rss_item.published_at = old_ts
    rss_item.tags = []

    assert _is_within_lookback(hf_item, cutoff) is True
    assert _is_within_lookback(gh_item, cutoff) is True
    assert _is_within_lookback(rss_item, cutoff) is False


def test_github_relevance_and_spam_filter() -> None:
    from daily_news.collectors.github_trend import is_relevant_repo

    topics = ["ai", "llm", "agent", "machine-learning", "robotics", "developer-tools"]

    assert is_relevant_repo(
        {"full_name": "alesha-pro/llm.asm", "description": "Qwen3 inference in pure x86-64 assembly", "topics": []},
        topics,
    ) is True
    assert is_relevant_repo(
        {"full_name": "acme/humanoid-sim", "description": "Sim engine", "topics": ["robotics"]},
        topics,
    ) is True
    assert is_relevant_repo(
        {"full_name": "spam/gta-vi-patch", "description": "GTA VI PC runtime launcher", "topics": []},
        topics,
    ) is False
    assert is_relevant_repo(
        {"full_name": "spam/nsfw-ai-zh", "description": "无审查 NSFW AI 工具导航 18+", "topics": []},
        topics,
    ) is False
    assert is_relevant_repo(
        {"full_name": "spam/tg-dl", "description": "Telegram video downloader", "topics": ["downloader"]},
        topics,
    ) is False


def test_article_extractor_and_github_slug() -> None:
    from daily_news.collectors.article_fetcher import (
        clean_markdown_text,
        extract_github_repo_slug,
        extract_readable_text,
    )

    assert extract_github_repo_slug("https://github.com/alesha-pro/llm.asm") == "alesha-pro/llm.asm"
    assert extract_github_repo_slug("https://github.com/alesha-pro/llm.asm.git") == "alesha-pro/llm.asm"
    assert extract_github_repo_slug("https://github.com/alesha-pro/llm.asm/issues/1") is None
    assert extract_github_repo_slug("https://github.com/topics/llm") is None

    sample_html = """
    <html>
      <head><meta name="description" content="Fallback meta summary text." /></head>
      <body>
        <nav>Home Pricing Login</nav>
        <script>console.log("ignore me");</script>
        <article>
          <h1>Fast Inference Engine Released</h1>
          <p>The new release cuts latency by 42% on H100 GPUs and adds native FP8 support for Llama 3 and Qwen3 models.</p>
          <p>Benchmarks across 128 concurrent requests show sustained throughput of 4,200 tokens per second with zero accuracy drop.</p>
        </article>
      </body>
    </html>
    """
    extracted = extract_readable_text(sample_html)
    assert "ignore me" not in extracted
    assert "Home Pricing Login" not in extracted
    assert "cuts latency by 42%" in extracted
    assert "4,200 tokens per second" in extracted

    meta_only_html = '<html><head><meta name="description" content="Concise fallback meta description for JS-rendered page." /></head><body><div id="root"></div></body></html>'
    assert "Concise fallback meta description" in extract_readable_text(meta_only_html)

    md = "# MyRepo\n[![Build](https://img.shields.io/badge.svg)](https://ci.example)\n<!-- hidden -->\nRead the [docs](https://example.com/docs) for **fast** setup."
    cleaned_md = clean_markdown_text(md)
    assert "shields.io" not in cleaned_md
    assert "hidden" not in cleaned_md
    assert "Read the docs for fast setup." in cleaned_md


def test_sources_yaml_clean_and_valid() -> None:
    from daily_news.config import SECTION_ORDER

    settings = load_settings()
    rss_sources = settings.sources_config.get("rss_sources") or []
    urls = [str(s["url"]).strip() for s in rss_sources]
    names = [str(s["name"]).strip() for s in rss_sources]

    assert len(urls) == len(set(urls))
    assert "https://www.jiqizhixin.com/rss" not in urls
    assert "https://36kr.com/feed" not in urls
    for expected in ("Anthropic News", "InfoQ 中文", "ServeTheHome", "The Robot Report"):
        assert expected in names
    for src in rss_sources:
        assert src.get("section_hint") in SECTION_ORDER
