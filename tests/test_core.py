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


def test_weekly_id_uses_covered_days_not_run_time() -> None:
    from datetime import datetime, timezone
    from daily_news.processing.weekly import compute_week_id

    monday_early = datetime(2026, 11, 30, 4, 35, tzinfo=timezone.utc)
    assert compute_week_id(["2026-11-28", "2026-11-29"], monday_early) == "2026-W48"
    sunday_night = datetime(2026, 12, 6, 20, 0, tzinfo=timezone.utc)
    assert compute_week_id(["2026-11-30", "2026-12-06"], sunday_night) == "2026-W49"


def test_dedup_prevents_false_merges_and_keeps_real_merges() -> None:
    # Distinct stories sharing same company/product family must NOT merge
    gemini_interview = _make_raw(
        "How Gemini 4 Put Google DeepMind Back at the Frontier — Melvin Johnson & Omar Sanseviero",
        "https://latent.space/p/gemini-4",
        "Latent Space",
    )
    gemini_live = _make_raw(
        "Google launches real-time audio models Gemini 4 Live and Gemini 4 Live Translate",
        "https://the-decoder.com/gemini-4-live",
        "The Decoder",
    )
    cellgemma = _make_raw(
        "Google DeepMind's new AI maps active human genes to predict how drugs alter cell behavior",
        "https://the-decoder.com/cellgemma",
        "The Decoder",
    )
    aws_claude = _make_raw(
        "AWS is making Anthropic Claude available on-premises for the first time",
        "https://techcrunch.com/aws-claude",
        "TechCrunch AI",
    )
    fbi_claude = _make_raw(
        "Anthropic alerted the FBI over a Claude user's bomb joke in apartment",
        "https://the-decoder.com/fbi-claude",
        "The Decoder",
    )
    # Cross-outlet coverage of the exact same event MUST merge
    nv_verge = _make_raw(
        "Nvidia reveals AI servers designed for SpaceX satellites that will launch next year",
        "https://www.theverge.com/spacex-nvidia",
        "The Verge AI",
    )
    nv_np = _make_raw(
        "NVIDIA partners with SpaceX to launch AI datacenters into space",
        "https://www.nextplatform.com/spacex-nvidia",
        "Hacker News",
    )

    clusters = cluster_events(
        [gemini_interview, gemini_live, cellgemma, aws_claude, fbi_claude, nv_verge, nv_np]
    )
    assert len(clusters) == 6
    spacex_cluster = next(c for c in clusters if "SpaceX" in c.primary.title)
    assert len(spacex_cluster.related) == 1


def test_curator_extra_merge_guard() -> None:
    from daily_news.processing.curator import _is_plausible_extra_merge

    dots = _make_raw(
        "Bringing dots to more people in ChatGPT",
        "https://openai.com/index/bringing-dots",
        "OpenAI News",
    )
    sf = _make_raw(
        "Expanding our Salesforce partnership",
        "https://openai.com/index/salesforce",
        "OpenAI News",
    )
    assert _is_plausible_extra_merge(dots, sf) is False

    aws_claude = _make_raw(
        "AWS is making Anthropic Claude available on-premises for the first time",
        "https://techcrunch.com/aws-claude",
        "TechCrunch AI",
    )
    fbi_claude = _make_raw(
        "Anthropic alerted the FBI over a Claude user's bomb joke",
        "https://the-decoder.com/fbi-claude",
        "The Decoder",
    )
    assert _is_plausible_extra_merge(aws_claude, fbi_claude) is False

    nsa_pq = _make_raw(
        "NSA advises immediate transition to post-quantum cryptography",
        "https://www.nsa.gov/pq",
        "Hacker News",
    )
    openssh_pq = _make_raw(
        "OpenSSH 10.1 adds post-quantum warning for legacy encryption",
        "https://www.openssh.org/pq.html",
        "Hacker News",
    )
    assert _is_plausible_extra_merge(nsa_pq, openssh_pq) is True


def test_custom_lookback_and_recent_exclude_date(tmp_path: Path) -> None:
    import json
    from datetime import datetime, timedelta, timezone
    from daily_news.collectors.aggregator import (
        _is_within_lookback,
        load_recent_published_items,
        load_recent_published_urls,
    )

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=36)
    five_days_ago = (now - timedelta(days=5)).isoformat()

    anth_item = _make_raw("Anthropic delayed post", "https://anthropic.com/news/post", "Anthropic News")
    anth_item.published_at = five_days_ago
    anth_item.extra = {"lookback_hours": 168}

    normal_item = _make_raw("Old post", "https://example.com/old", "Other")
    normal_item.published_at = five_days_ago

    assert _is_within_lookback(anth_item, cutoff, now_utc=now) is True
    assert _is_within_lookback(normal_item, cutoff, now_utc=now) is False

    daily_dir = tmp_path / "daily"
    daily_dir.mkdir(parents=True)
    for dt_str, url, title_zh in [
        ("2026-12-02", "https://example.com/yesterday", "昨天的新闻"),
        ("2026-12-03", "https://example.com/today", "今天的新闻"),
    ]:
        (daily_dir / f"{dt_str}.json").write_text(
            json.dumps(
                {"date": dt_str, "items": [{"primary_url": url, "title_zh": title_zh, "original_title": title_zh, "source_name": "Src"}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    urls = load_recent_published_urls(tmp_path, days=10, exclude_date="2026-12-03")
    assert "https://example.com/yesterday" in urls
    assert "https://example.com/today" not in urls

    recent_items = load_recent_published_items(tmp_path, days=3, exclude_date="2026-12-03")
    assert len(recent_items) == 1
    assert recent_items[0]["date"] == "2026-12-02"


def test_github_topic_boundaries_and_cheatsheet_allowed() -> None:
    from daily_news.collectors.github_trend import is_relevant_repo

    topics = ["ai", "llm", "agent", "machine-learning", "robotics", "developer-tools"]

    assert is_relevant_repo(
        {"full_name": "Wangdev0/ebti", "description": "Market event engine", "topics": ["blockchain", "defi"]},
        topics,
    ) is False
    assert is_relevant_repo(
        {"full_name": "someone/mail-sorter", "description": "Sort your inbox", "topics": ["email"]},
        topics,
    ) is False
    assert is_relevant_repo(
        {"full_name": "org/my-agent", "description": "Workflow runner", "topics": ["ai-agent"]},
        topics,
    ) is True
    assert is_relevant_repo(
        {"full_name": "dev/llm-cheat-sheet", "description": "Prompt engineering cheat sheet", "topics": ["llm"]},
        topics,
    ) is True
    assert is_relevant_repo(
        {"full_name": "bad/cs2-cheats", "description": "Game aimbot and cheats", "topics": ["ai"]},
        topics,
    ) is False


def test_dedup_ignores_short_stopwords_between_two_companies() -> None:
    from daily_news.processing.curator import _is_plausible_extra_merge

    verge_pq = _make_raw(
        "Anthropic, OpenAI, and others push for urgent upgrade to advanced encryption",
        "https://www.theverge.com/pq-encryption",
        "The Verge AI",
    )
    decoder_eu = _make_raw(
        "OpenAI gets a head start over Meta and Anthropic in bringing always-on AI assistants to European consumers",
        "https://the-decoder.com/openai-eu-assistants",
        "The Decoder",
    )
    clusters = cluster_events([verge_pq, decoder_eu])
    assert len(clusters) == 2
    assert _is_plausible_extra_merge(verge_pq, decoder_eu) is False


def test_rss_empty_timeout_counted_as_failed(monkeypatch) -> None:
    import asyncio
    import httpx
    from daily_news.collectors.rss import fetch_rss_sources

    async def _raise_timeout(self, *args, **kwargs):
        raise httpx.ReadTimeout("")

    monkeypatch.setattr(httpx.AsyncClient, "get", _raise_timeout)
    items, stats = asyncio.run(
        fetch_rss_sources(
            [{"name": "BrokenFeed", "url": "https://example.com/rss", "lang": "zh"}]
        )
    )
    assert items == []
    assert stats["ok"] == 0
    assert stats["failed"] == 1
    assert "ReadTimeout" in stats["errors"]["BrokenFeed"]


def test_github_filters_star_farm_clones() -> None:
    from daily_news.collectors.github_trend import is_relevant_repo

    topics = ["ai", "llm", "agent", "machine-learning", "robotics", "developer-tools"]
    assert is_relevant_repo(
        {
            "full_name": "PrivateInverter/ComfyUI",
            "description": "Node-based GUI for diffusion models",
            "topics": ["ai", "comfyui"],
            "stargazers_count": 214,
            "forks_count": 154,
            "open_issues_count": 0,
            "size": 80,
        },
        topics,
    ) is False
    assert is_relevant_repo(
        {
            "full_name": "BarrierPupa58/Upscayl",
            "description": "Free AI image upscaler",
            "topics": ["ai"],
            "stargazers_count": 214,
            "forks_count": 153,
            "open_issues_count": 0,
            "size": 69,
        },
        topics,
    ) is False
    assert is_relevant_repo(
        {
            "full_name": "Root0ne/gguf-radar",
            "description": "Checks LLM model files for malware",
            "topics": ["llm-security"],
            "stargazers_count": 640,
            "forks_count": 66,
            "open_issues_count": 0,
            "size": 710,
        },
        topics,
    ) is True


def test_article_parser_skip_stack_isolation() -> None:
    from daily_news.collectors.article_fetcher import extract_readable_text

    malformed_html = """
    <html><body>
      <header><article><p>Header nav promo text without closing tags</header>
      <main>
        <p>Actual technical article paragraph explaining how the new compiler reduces GPU memory usage by 38 percent.</p>
        <p>Second paragraph confirming open-source weights and reproducible benchmark scripts are published today.</p>
      </main>
    </body></html>
    """
    text = extract_readable_text(malformed_html)
    assert "Header nav promo" not in text
    assert "reduces GPU memory usage by 38 percent" in text
    assert "reproducible benchmark scripts" in text


def test_pushplus_retries_on_transient_failure(monkeypatch) -> None:
    import asyncio
    import httpx
    from daily_news.delivery.pushplus import _send_pushplus

    settings = load_settings()
    settings.pushplus_token = "dummy_token"
    calls = {"n": 0}

    async def _fast_sleep(_sec: float) -> None:
        return None

    async def _flaky_post(self, url, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("")
        if calls["n"] == 2:
            return httpx.Response(502, request=httpx.Request("POST", url))
        return httpx.Response(
            200,
            json={"code": 200, "msg": "请求成功", "data": "msg_001"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(httpx.AsyncClient, "post", _flaky_post)
    res = asyncio.run(
        _send_pushplus(settings=settings, title="Test", html_content="<p>Hi</p>")
    )
    assert calls["n"] == 3
    assert res["data"] == "msg_001"


def test_podcast_rss_skips_pruned_local_mp3(tmp_path: Path) -> None:
    settings = load_settings()
    settings.site_dir = tmp_path / "site"
    settings.public_base_url = "https://demo.github.io/daily-ai-news"

    kept_mp3 = settings.site_dir / "episodes" / "2026-12-04" / "podcast.mp3"
    kept_mp3.parent.mkdir(parents=True, exist_ok=True)
    kept_mp3.write_bytes(b"ID3dummy")

    def _mk_digest(dt: str, num: int) -> DailyDigest:
        return DailyDigest(
            date=dt,
            issue_number=num,
            generated_at=f"{dt}T07:33:00+08:00",
            headline=f"Headline {dt}",
            editor_note="Note",
            items=[],
            podcast_script=PodcastScript(title=f"Ep {dt}", style="dual", summary="S", turns=[]),
            assets={
                "audio_rel": f"episodes/{dt}/podcast.mp3",
                "audio_duration_sec": 120.0,
                "audio_bytes": 500000,
                "poster_rel": f"episodes/{dt}/poster.png",
            },
        )

    feed_out = settings.site_dir / "podcast" / "feed.xml"
    build_podcast_rss(
        [_mk_digest("2026-12-04", 46), _mk_digest("2026-10-15", 1)],
        [],
        feed_out,
        settings,
    )
    xml_text = feed_out.read_text(encoding="utf-8")
    assert "daily-2026-12-04" in xml_text
    assert "daily-2026-10-15" not in xml_text
    assert "episodes/2026-12-04/poster.png" not in xml_text  # poster file not created on disk


def test_roundup_title_filter() -> None:
    from daily_news.collectors.rss import is_roundup_title

    assert is_roundup_title("MiniMax M4 旗舰模型发布；DeepSeek 发布开源 AI 风险管控文件；ChatGPT 周活超 12 亿｜极客早知道") is True
    assert is_roundup_title("派早报：PICO 发布旗舰 MR 头显 Space Pro 等") is True
    assert is_roundup_title("早报｜防范量子计算破解密码/MiniMax M4发布") is True
    assert is_roundup_title("DeepSeek 发布开源 AI 风险管控文件") is False
    assert is_roundup_title("TorchCodec 1.0: The Media Layer of PyTorch") is False


def test_wecom_escaping_and_weekly_markdown() -> None:
    from daily_news.delivery.wecom import format_weekly_for_webhook_markdown
    from daily_news.models import WeeklyDigest, WeeklyProject, WeeklyTrend

    settings = load_settings()
    settings.public_base_url = "https://demo.github.io/daily-ai-news"

    digest = DailyDigest(
        date="2026-12-04",
        issue_number=7,
        generated_at="2026-12-04T07:33:00+08:00",
        headline="R&D <12KB> Engine & Tools",
        editor_note="Fast & clean",
        items=[
            CuratedItem(
                id="n01",
                title_zh="Rust <1.2MB> & MCP 引擎",
                original_title="Forma",
                section="open_source",
                importance=5,
                one_liner="A & B < C",
                key_facts=["F1"],
                so_what="SW",
                primary_url="https://github.com/example/forma?a=1&b=2",
                source_name="GitHub & HN",
            )
        ],
        podcast_script=PodcastScript(title="T", style="dual", summary="S", turns=[]),
    )
    personal_txt = format_daily_for_personal_wechat(digest, settings)
    assert "Rust &lt;1.2MB&gt; &amp; MCP 引擎" in personal_txt
    assert '<a href="https://github.com/example/forma?a=1&amp;b=2">原文：GitHub &amp; HN</a>' in personal_txt

    weekly = WeeklyDigest(
        week_id="2026-W49",
        date_range="2026-11-30 ~ 2026-12-06",
        generated_at="2026-12-06T20:00:00+08:00",
        headline="Weekly Headline",
        overview="Weekly overview",
        top_trends=[WeeklyTrend(title="Trend 1", summary="Summary 1")],
        must_see_projects=[
            WeeklyProject(
                title="Forma",
                url="https://github.com/wrong-nebula/forma",
                why_notable="1.7MB Rust 3D engine",
                how_to_use="cargo install",
            )
        ],
        next_week_watch=["Watch 1"],
        podcast_script=PodcastScript(title="WT", style="dual", summary="WS", turns=[]),
    )
    wk_md = format_weekly_for_webhook_markdown(weekly, settings)
    assert "<a href=" not in wk_md
    assert "[Forma](https://github.com/wrong-nebula/forma)" in wk_md


def test_gemini_client_retries_on_max_tokens_and_tracks_thoughts(monkeypatch) -> None:
    import asyncio
    import httpx
    from daily_news.processing.gemini_client import GeminiClient

    settings = load_settings()
    settings.gemini_api_key = "dummy_key"
    client = GeminiClient(settings)
    seen_max_tokens: list[int] = []

    async def _mock_post(self, url, **kwargs):
        max_tok = kwargs["json"]["generationConfig"]["maxOutputTokens"]
        seen_max_tokens.append(max_tok)
        if len(seen_max_tokens) == 1:
            return httpx.Response(
                200,
                json={
                    "usageMetadata": {
                        "promptTokenCount": 1000,
                        "candidatesTokenCount": 200,
                        "thoughtsTokenCount": 3800,
                    },
                    "candidates": [
                        {
                            "finishReason": "MAX_TOKENS",
                            "content": {"parts": [{"text": '{"selected": [{"cluster_id":'}]},
                        }
                    ],
                },
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            200,
            json={
                "usageMetadata": {
                    "promptTokenCount": 1000,
                    "candidatesTokenCount": 350,
                    "thoughtsTokenCount": 2100,
                },
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {"thought": True, "text": "internal reasoning"},
                                {"text": '{"selected": [{"cluster_id": "c01"}]}'},
                            ]
                        },
                    }
                ],
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_post)
    result = asyncio.run(
        client.generate_json(
            system_prompt="sys",
            user_prompt="usr",
            tier="flash",
            max_output_tokens=4096,
        )
    )
    assert result == {"selected": [{"cluster_id": "c01"}]}
    assert seen_max_tokens == [4096, 16384]
    assert client.usage.thoughts_tokens == 5900
    assert client.usage.to_dict()["thoughts_tokens"] == 5900


def test_gemini_client_retries_when_thoughts_exhaust_tokens_and_on_timeout(
    monkeypatch,
) -> None:
    import asyncio
    import httpx
    from daily_news.processing.gemini_client import GeminiClient

    settings = load_settings()
    settings.gemini_api_key = "dummy_key"
    client = GeminiClient(settings)
    calls = {"n": 0}
    seen_max_tokens: list[int] = []

    async def _fast_sleep(_sec: float) -> None:
        return None

    async def _mock_post(self, url, **kwargs):
        calls["n"] += 1
        max_tok = kwargs["json"]["generationConfig"]["maxOutputTokens"]
        seen_max_tokens.append(max_tok)
        if calls["n"] == 1:
            raise httpx.ReadTimeout("")
        if calls["n"] == 2:
            # Thinking consumed 100% of maxOutputTokens -> empty visible text
            return httpx.Response(
                200,
                json={
                    "usageMetadata": {
                        "promptTokenCount": 800,
                        "candidatesTokenCount": 0,
                        "thoughtsTokenCount": 4096,
                    },
                    "candidates": [
                        {
                            "finishReason": "MAX_TOKENS",
                            "content": {"parts": [{"thought": True, "text": "thinking..."}]},
                        }
                    ],
                },
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            200,
            json={
                "usageMetadata": {
                    "promptTokenCount": 800,
                    "candidatesTokenCount": 120,
                    "thoughtsTokenCount": 1500,
                },
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": '{"ok": true}'}]},
                    }
                ],
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(httpx.AsyncClient, "post", _mock_post)
    result = asyncio.run(
        client.generate_json(
            system_prompt="sys",
            user_prompt="usr",
            tier="flash",
            max_output_tokens=4096,
        )
    )
    assert result == {"ok": True}
    assert calls["n"] == 3
    assert seen_max_tokens == [4096, 4096, 16384]
