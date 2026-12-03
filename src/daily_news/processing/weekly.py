from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any

from daily_news.config import Settings
from daily_news.models import (
    DailyDigest,
    DialogueTurn,
    PodcastScript,
    WeeklyDigest,
    WeeklyProject,
    WeeklyTrend,
)
from daily_news.processing.gemini_client import GeminiClient

logger = logging.getLogger(__name__)


_WEEKLY_SYSTEM_PROMPT = """你是一位极具洞察力的 AI 与科技产业首席分析师，负责撰写《每周深度科技复盘》。
你会通读过去一周的全部每日精选资讯，提炼出真正具有复利价值的宏观趋势，而不是简单罗列旧闻。

输出必须严格为合法 JSON 对象：
{
  "headline": "本周深度周报标题（16~28字）",
  "overview": "本周全局导览（90~150字，点出这一周最核心的主线变化）",
  "top_trends": [
    {
      "title": "核心趋势标题（10~20字）",
      "summary": "趋势深度拆解（80~130字，讲透为什么这代表方向转变）",
      "evidence_titles": ["支撑事件1", "支撑事件2"]
    }
  ],
  "must_see_projects": [
    {
      "title": "开源项目或论文名称",
      "url": "直接沿用输入中的真实链接，绝不编造",
      "why_notable": "为什么值得关注（35~65字）",
      "how_to_use": "开发者/普通人怎么用或关注点（30~55字）"
    }
  ],
  "next_week_watch": [
    "下周值得跟踪的看点1（25~45字）",
    "下周值得跟踪的看点2",
    "下周值得跟踪的看点3"
  ],
  "podcast": {
    "title": "周末深度播客标题（16~30字）",
    "summary": "单集简介（60~110字）",
    "turns": [
      {"speaker": "A", "name": "晓晓", "text": "..."},
      {"speaker": "B", "name": "云希", "text": "..."}
    ]
  }
}

要求：
- `top_trends` 恰好 3 条；`must_see_projects` 3~5 条（优先来自开源/论文板块，URL 必须来自输入原文）；`next_week_watch` 3 条。
- `podcast.turns` 为 22~32 轮双人深度对谈（约 1600~2200 字，适合周末 6~9 分钟收听），自然口语化，禁用 Markdown 符号和舞台提示括号。
"""


def load_recent_daily_digests(data_dir: Path, days: int = 7) -> list[DailyDigest]:
    daily_dir = data_dir / "daily"
    if not daily_dir.exists():
        return []
    files = sorted(daily_dir.glob("*.json"), reverse=True)[:days]
    digests: list[DailyDigest] = []
    for fp in sorted(files):
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
            digests.append(DailyDigest.from_dict(payload))
        except Exception as exc:
            logger.warning("Failed to load daily archive %s: %s", fp.name, exc)
    return digests


def compute_week_id(source_days: list[str], fallback_now: datetime) -> str:
    """Compute ISO week ID from the covered daily archives rather than execution time."""
    for raw_day in reversed(source_days):
        try:
            d = date.fromisoformat(str(raw_day).strip())
            iso_year, iso_week, _ = d.isocalendar()
            return f"{iso_year}-W{iso_week:02d}"
        except Exception:
            continue
    iso_year, iso_week, _ = fallback_now.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


async def generate_weekly_digest(
    settings: Settings,
    *,
    days: int = 7,
    demo: bool = False,
) -> WeeklyDigest:
    digests = load_recent_daily_digests(settings.data_dir, days=days)
    if not digests:
        raise RuntimeError(
            "未找到任何历史早报归档（data/daily/*.json），请先至少运行一次每日早报。"
        )

    now = settings.now()
    source_days = [d.date for d in digests]
    week_id = compute_week_id(source_days, now)
    date_range = (
        f"{source_days[0]} ~ {source_days[-1]}"
        if len(source_days) > 1
        else source_days[0]
    )

    all_items: list[dict[str, Any]] = []
    for d in digests:
        for it in d.items:
            all_items.append(
                {
                    "date": d.date,
                    "section": it.section,
                    "importance": it.importance,
                    "title_zh": it.title_zh,
                    "one_liner": it.one_liner,
                    "so_what": it.so_what,
                    "open_source_angle": it.open_source_angle,
                    "url": it.primary_url,
                    "source": it.source_name,
                }
            )

    if demo or not settings.has_gemini:
        return _build_demo_weekly(
            settings=settings,
            week_id=week_id,
            date_range=date_range,
            source_days=source_days,
            all_items=all_items,
        )

    client = GeminiClient(settings)
    user_prompt = (
        f"以下是 {date_range}（共 {len(digests)} 期早报，{len(all_items)} 条精选新闻）的归档数据。\n"
        f"双人主播名字为 A={settings.podcast_host_a_name}、B={settings.podcast_host_b_name}。\n"
        f"请提炼本周深度周报并创作周末双人深度播客脚本：\n\n"
        f"{json.dumps(all_items, ensure_ascii=False, indent=1)}"
    )

    logger.info(
        "Calling Gemini (%s) to synthesize weekly digest from %d items...",
        settings.gemini_pro_model,
        len(all_items),
    )
    data = await client.generate_json(
        system_prompt=_WEEKLY_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        tier="pro",
        temperature=0.55,
        max_output_tokens=16384,
    )

    trends = [WeeklyTrend.from_dict(t) for t in (data.get("top_trends") or [])[:3]]
    projects = [
        WeeklyProject.from_dict(p) for p in (data.get("must_see_projects") or [])[:5]
    ]
    watch = [str(x).strip() for x in (data.get("next_week_watch") or []) if str(x).strip()]

    pod_raw = data.get("podcast") or {}
    turns: list[DialogueTurn] = []
    for row in pod_raw.get("turns") or []:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        spk = str(row.get("speaker") or "A").strip().upper()
        if spk not in ("A", "B") or settings.podcast_style == "single":
            spk = "A"
        name = (
            settings.podcast_host_a_name if spk == "A" else settings.podcast_host_b_name
        )
        turns.append(DialogueTurn(speaker=spk, name=name, text=text))

    podcast = PodcastScript(
        title=str(pod_raw.get("title") or f"{week_id} 周末科技深聊").strip(),
        style=settings.podcast_style,
        summary=str(pod_raw.get("summary") or data.get("overview") or "").strip(),
        turns=turns,
    )

    return WeeklyDigest(
        week_id=week_id,
        date_range=date_range,
        generated_at=now.isoformat(),
        headline=str(data.get("headline") or f"{week_id} AI 与科技深度周报").strip(),
        overview=str(data.get("overview") or "").strip(),
        top_trends=trends,
        must_see_projects=projects,
        next_week_watch=watch,
        podcast_script=podcast,
        source_days=source_days,
        stats={
            "mode": "gemini",
            "days_covered": len(source_days),
            "items_analyzed": len(all_items),
            "podcast_chars": podcast.char_count,
            "token_usage": client.usage.to_dict(),
        },
    )


def _build_demo_weekly(
    *,
    settings: Settings,
    week_id: str,
    date_range: str,
    source_days: list[str],
    all_items: list[dict[str, Any]],
) -> WeeklyDigest:
    open_items = [x for x in all_items if x["section"] == "open_source"] or all_items
    projects = [
        WeeklyProject(
            title=x["title_zh"],
            url=x["url"],
            why_notable=x["one_liner"][:60],
            how_to_use="点击链接直达项目/论文主页，填入 GEMINI_API_KEY 后将生成完整使用评估。",
        )
        for x in open_items[:5]
    ]
    trends = [
        WeeklyTrend(
            title="AI 模型与应用持续加速迭代",
            summary=f"本周归档共覆盖 {len(source_days)} 期早报、{len(all_items)} 条精选资讯，演示模式已汇总关键条目。",
            evidence_titles=[x["title_zh"] for x in all_items[:2]],
        ),
        WeeklyTrend(
            title="开源生态与前沿论文保持高活跃",
            summary="GitHub 热门项目与 Hugging Face Daily Papers 持续产出实用工具与轻量推理方案。",
            evidence_titles=[x["title_zh"] for x in open_items[:2]],
        ),
        WeeklyTrend(
            title="算力芯片与具身智能同步演进",
            summary="硬件与前沿科技板块围绕芯片算力、消费电子与机器人持续释放信号。",
            evidence_titles=[x["title_zh"] for x in all_items[-2:]],
        ),
    ]
    host_a = settings.podcast_host_a_name
    host_b = settings.podcast_host_b_name
    turns = [
        DialogueTurn("A", host_a, f"周末好！欢迎收听 {week_id} AI 与科技深度周报，我是{host_a}。"),
        DialogueTurn("B", host_b, f"大家好，我是{host_b}。这周我们一共复盘了 {len(source_days)} 期早报、{len(all_items)} 条精选资讯。"),
        DialogueTurn("A", host_a, "当前是本地演示模式周报，配置好 Gemini API Key 之后，每周日晚系统就会自动用 Gemini Pro 通读整周档案，生成 8 到 10 分钟的深度趋势复盘。"),
        DialogueTurn("B", host_b, "完整周报长图和必看开源项目链接都在下方，祝你周末愉快，下周见！"),
    ]
    return WeeklyDigest(
        week_id=week_id,
        date_range=date_range,
        generated_at=settings.now().isoformat(),
        headline=f"{week_id} AI 与科技深度周报（演示模式）",
        overview=f"覆盖 {date_range} 共 {len(source_days)} 天、{len(all_items)} 条精选动态的周期复盘。",
        top_trends=trends,
        must_see_projects=projects,
        next_week_watch=[
            "持续跟踪主流大模型的新版本发布与开发者 API 更新",
            "关注本周开源榜单中热度持续攀升的 Agent 与推理工具",
            "留意算力芯片与具身智能硬件的新品动向",
        ],
        podcast_script=PodcastScript(
            title=f"{week_id}｜周末科技深聊（演示版）",
            style=settings.podcast_style,
            summary=f"复盘 {date_range} 的 {len(all_items)} 条科技精选动态。",
            turns=turns,
        ),
        source_days=source_days,
        stats={
            "mode": "demo",
            "days_covered": len(source_days),
            "items_analyzed": len(all_items),
        },
    )
