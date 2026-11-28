from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from daily_news.collectors.aggregator import collect_all_items
from daily_news.config import load_settings
from daily_news.delivery.pushplus import push_daily_to_pushplus, push_weekly_to_pushplus
from daily_news.delivery.storage import load_all_daily_digests, load_all_weekly_digests
from daily_news.delivery.wecom import push_daily_to_wecom, push_weekly_to_wecom
from daily_news.media.podcast import format_duration_mmss
from daily_news.media.poster import _detect_local_browser_executable, render_podcast_cover
from daily_news.pipeline import run_daily_pipeline, run_weekly_pipeline
from daily_news.processing.dedup import cluster_events


def _setup_logging(verbose: bool) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _cmd_check() -> int:
    settings = load_settings()
    env_exists = (settings.project_root / ".env").exists()
    browser_path = _detect_local_browser_executable()

    print("=== 每日资讯 (Daily AI News) 环境自检 ===")
    print(f"项目根目录     : {settings.project_root}")
    print(f".env 配置文件  : {'已找到' if env_exists else '未创建（请复制 .env.example 为 .env）'}")
    print(f"Gemini API Key : {'已配置 (' + settings.gemini_flash_model + ' / ' + settings.gemini_pro_model + ')' if settings.has_gemini else '未配置（将自动使用本地演示模式）'}")
    print(f"播客风格       : {settings.podcast_style} ({settings.podcast_host_a_name} & {settings.podcast_host_b_name})")
    print(f"播客公网地址   : {settings.clean_public_base_url}")
    print(f"PushPlus 个人微信 : {'已配置 (' + settings.pushplus_channel + ')' if settings.has_pushplus else '未配置'}")
    print(f"企微自建应用      : {'已配置（可同步个人微信）' if settings.has_wecom_app else '未配置'}")
    print(f"企微群机器人      : {'已配置' if settings.has_wecom_webhook else '未配置'}")
    print(f"Cloudflare R2  : {'已配置' if settings.has_r2 else '未配置（默认输出到本地 site/）'}")
    print(f"本机浏览器     : {browser_path or '将使用 Playwright 内置 Chromium'}")
    print(f"已配置 RSS 源  : {len(settings.sources_config.get('rss_sources') or [])} 个")
    return 0


async def _cmd_test_fetch() -> int:
    settings = load_settings()
    items, stats = await collect_all_items(settings, exclude_recent_days=0)
    clusters = cluster_events(items)
    print("=== 实时采集测试结果 ===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"\n原始采集: {len(items)} 条 -> 事件级去重聚类: {len(clusters)} 个独立事件")
    print("\nTop 10 聚类预览：")
    for c in clusters[:10]:
        rel = f" (+{len(c.related)} 条关联报道)" if c.related else ""
        print(f"  [{c.cluster_id}] ({c.primary.section_hint} | {c.primary.source}) {c.primary.title}{rel}")
    return 0


async def _cmd_test_push(weekly: bool = False) -> int:
    settings = load_settings()
    if weekly:
        weeklies = load_all_weekly_digests(settings)
        if not weeklies:
            print("尚无已生成的周报归档，请先运行 `python -m daily_news weekly --no-push`。")
            return 1
        latest_w = weeklies[0]
        poster_rel = latest_w.assets.get("poster_rel")
        poster_path = (settings.site_dir / poster_rel) if poster_rel else None
        channels = []
        pp_res = await push_weekly_to_pushplus(latest_w, settings)
        if pp_res.get("pushed"):
            channels.append(pp_res)
        wecom_res = await push_weekly_to_wecom(latest_w, poster_path, settings)
        if wecom_res.get("pushed"):
            channels.extend(wecom_res.get("channels") or [])
        res = {"pushed": bool(channels), "weekly": latest_w.week_id, "channels": channels}
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    digests = load_all_daily_digests(settings)
    if not digests:
        print("尚无已生成的早报归档，请先运行 `python -m daily_news run --no-push`。")
        return 1
    latest = digests[0]
    poster_rel = latest.assets.get("poster_rel")
    poster_path = (settings.site_dir / poster_rel) if poster_rel else None
    channels = []
    pp_res = await push_daily_to_pushplus(latest, settings)
    if pp_res.get("pushed"):
        channels.append(pp_res)
    wecom_res = await push_daily_to_wecom(latest, poster_path, settings)
    if wecom_res.get("pushed"):
        channels.extend(wecom_res.get("channels") or [])
    res = {"pushed": bool(channels), "date": latest.date, "channels": channels}
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="daily-news",
        description="每日 AI 与科技资讯自动采集、Gemini 精选、双人播客、长图与企业微信/RSS 分发引擎",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出详细调试日志")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="运行每日早报完整流水线")
    p_run.add_argument("--date", default=None, help="指定日期 YYYY-MM-DD（默认当天）")
    p_run.add_argument("--demo", action="store_true", help="使用本地演示模式（不消耗 Gemini API）")
    p_run.add_argument("--no-audio", action="store_true", help="跳过语音播客生成")
    p_run.add_argument("--no-poster", action="store_true", help="跳过早报长图渲染")
    p_run.add_argument("--no-push", action="store_true", help="跳过企业微信推送")

    p_wk = sub.add_parser("weekly", help="汇总近 7 天早报生成每周深度周报与周末播客")
    p_wk.add_argument("--days", type=int, default=7, help="回溯天数（默认 7）")
    p_wk.add_argument("--demo", action="store_true", help="使用本地演示模式")
    p_wk.add_argument("--no-audio", action="store_true", help="跳过周末播客生成")
    p_wk.add_argument("--no-poster", action="store_true", help="跳过周报长图渲染")
    p_wk.add_argument("--no-push", action="store_true", help="跳过企业微信推送")

    sub.add_parser("test-fetch", help="仅测试实时采集与事件级去重效果")
    p_push = sub.add_parser("test-push", help="将最新一期已生成的早报/周报推送到微信")
    p_push.add_argument("--weekly", action="store_true", help="推送最新一期深度周报")
    sub.add_parser("render-cover", help="重新渲染 1400x1400 播客封面图")
    sub.add_parser("check", help="检查本地配置与运行环境")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if args.command == "check":
        return _cmd_check()
    if args.command == "test-fetch":
        return asyncio.run(_cmd_test_fetch())
    if args.command == "test-push":
        return asyncio.run(_cmd_test_push(weekly=args.weekly))
    if args.command == "render-cover":
        settings = load_settings()
        out = asyncio.run(
            render_podcast_cover(settings.site_dir / "podcast" / "cover.png", settings)
        )
        print(f"播客封面已生成：{out}")
        return 0
    if args.command == "run":
        settings = load_settings()
        res = asyncio.run(
            run_daily_pipeline(
                settings,
                date_str=args.date,
                demo=args.demo,
                skip_audio=args.no_audio,
                skip_poster=args.no_poster,
                skip_push=args.no_push,
            )
        )
        print("\n=== 今日早报产出完成 ===")
        dur = res.get("audio_duration_sec")
        if dur:
            res["audio_duration_mmss"] = format_duration_mmss(float(dur))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "weekly":
        settings = load_settings()
        res = asyncio.run(
            run_weekly_pipeline(
                settings,
                days=args.days,
                demo=args.demo,
                skip_audio=args.no_audio,
                skip_poster=args.no_poster,
                skip_push=args.no_push,
            )
        )
        print("\n=== 每周深度周报产出完成 ===")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
