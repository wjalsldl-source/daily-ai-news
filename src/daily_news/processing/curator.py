from __future__ import annotations

import json
import logging
from typing import Any

from daily_news.config import SECTION_META, SECTION_ORDER, Settings
from daily_news.models import (
    CuratedItem,
    DailyDigest,
    DialogueTurn,
    EventCluster,
    PodcastScript,
    SourceLink,
)
from daily_news.processing.gemini_client import GeminiClient

logger = logging.getLogger(__name__)


_CURATION_SYSTEM_PROMPT = """你是一位资深的全球 AI 与硬核科技早报总编辑，服务于追求极高信噪比的开发者与科技从业者。

你的任务是从候选新闻聚类（EventClusters）中，执行以下 4 项严格编辑工作：
1. **事件级去重合并**：如果多个 cluster_id 报道的是同一件新闻（包括英文一手源与中文媒体二次报道），必须合并为 1 条，优先保留官方/海外一手权威链接作为主链接，把中文优质媒体或其他权威报道放入 extra_cluster_ids。
2. **高信噪比过滤**：坚决剔除纯商业融资通稿、公关水贴、泛泛而谈的行业鸡汤、无关政治/娱乐新闻。
3. **三大板块均衡精选**：严格将每条归类到以下 3 个 section 之一，并尽量保持三大板块均衡覆盖：
   - `ai_models`：AI 大模型与应用（新模型发布、AI 工具、Agent、大厂关键技术与产品动态）
   - `open_source`：开源与技术前沿（GitHub 热门项目、开发框架更新、热门 AI 论文通俗解读）
   - `hardware_frontier`：硬件与前沿科技（芯片算力、消费电子、具身智能/机器人、自动驾驶）
4. **结构化深度提炼（全部输出自然流畅的简体中文，专有技术术语如 Transformer、MCP、CUDA、Agent、LoRA 等保留英文）**：
   - `title_zh`：精准有信息量的中文标题（16~32 字，避免标题党）。
   - `one_liner`：一句话核心亮点（25~45 字，读完即懂发生了什么）。
   - `key_facts`：恰好 3 条硬核关键事实（包含具体参数、性能指标、版本号或能力变化，每条 18~45 字）。
   - `so_what`：为什么值得关注（30~60 字，点透对开发者、行业格局或普通用户的影响）。
   - `open_source_angle`：当 `section == "open_source"` 时必填（50~90 字），明确回答：**解决了什么痛点？和现有方案相比强在哪？开发者/普通人现在能不能直接上手？** 其他板块可留空字符串。
   - `importance`：1~5 整数（5 为重磅里程碑，4 为高价值必看，3 为值得了解）。

输出必须严格为合法 JSON 对象，字段如下：
{
  "headline": "今日早报主标题（14~26字，概括今天最重磅的1~2个焦点）",
  "editor_note": "主编晨间导读（2句话，60~100字，有温度且干练）",
  "items": [
    {
      "cluster_id": "c001",
      "extra_cluster_ids": ["c014"],
      "section": "ai_models",
      "importance": 5,
      "title_zh": "...",
      "one_liner": "...",
      "key_facts": ["...", "...", "..."],
      "so_what": "...",
      "open_source_angle": "",
      "tags": ["大模型", "Agent"]
    }
  ]
}
"""


def _build_podcast_system_prompt(settings: Settings) -> str:
    if settings.podcast_style == "single":
        return f"""你是科技早报播客主播「{settings.podcast_host_a_name}」。
请把今日精选科技早报改写成一篇 **3～4 分钟（800～1100 字）** 的单人干练新闻速递口播稿。
要求：
1. 纯口语化中文播报，适合通勤收听；绝对不要输出 Markdown 符号（如 **、#、-）、网址、项目编号。
2. 英文缩写与产品名保持自然可读（如 GPT、Agent、GitHub、NVIDIA）。
3. 结构：简洁晨间问候 → 重点拆解 Top 4 重磅新闻（讲清背景与意义）→ 30 秒快讯串烧其余要点 → 温暖收尾提醒去图文早报点原文。
4. 拆分为 8~14 个自然段落放入 turns，所有 speaker 均为 "A"，name 为 "{settings.podcast_host_a_name}"。

输出严格 JSON：
{{
  "title": "第 N 期播客标题（15~28字，有吸引力）",
  "summary": "本期播客看点简介（50~90字，用于播客 App 简介展示）",
  "turns": [
    {{"speaker": "A", "name": "{settings.podcast_host_a_name}", "text": "..."}}
  ]
}}
"""

    host_a = settings.podcast_host_a_name
    host_b = settings.podcast_host_b_name
    return f"""你是一位顶级的中文科技播客节目制作人，擅长写出类似 NotebookLM 风格的**双人一问一答科技早茶**对话脚本。

两位固定主播人设：
- **A（{host_a}，女声主理人）**：节奏感极强、视角贴近产品与普通人体验，负责开场串联、抛出好问题、适时追问“这跟我们有什么关系？”和做生活化类比。
- **B（{host_b}，男声技术搭档）**：硬核开发者背景、表达风趣接地气，擅长把大模型、开源项目、论文和芯片算力“说人话”，一针见血点出亮点与槽点。

创作硬性要求：
1. **时长与体量**：总字数控制在 **1000～1350 个汉字**（约 3.5～5 分钟通勤听完），包含 **16～26 轮自然对话**，每轮控制在 35～95 字之间，禁止单人长篇念稿！
2. **高度口语化**：像两个懂技术的老朋友喝早茶聊天，有自然接话（如“诶对”“说白了就是”“这事有意思在哪呢”），但不要过度夸张或尴尬油腻。
3. **绝对纯净文本**：禁止出现任何 Markdown 标记（`**`、`#`、`-`）、URL 链接、括号舞台提示（如 `（笑）`、`[掌声]`）。所有台词都是直接交给语音合成朗读的文字。
4. **节目结构**：
   - 开场（2 轮）：轻松问好 + 一句话抛今天最大看点；
   - 核心精讲（10～16 轮）：挑今天最重要、最有聊头的 4～5 条新闻（横跨 AI 大模型、开源/论文、硬件前沿），一问一答拆透“发生了什么 + 为什么厉害”；
   - 科技快报串烧（3～4 轮）：用轻快节奏带过其余精选亮点；
   - 收尾（2 轮）：一句话总结今日感受，提醒听众在早报长图或单集简介里直达原文。

输出严格 JSON：
{{
  "title": "本期播客标题（16~30字，自然抓耳）",
  "summary": "本期播客单集简介（60~110字，列出核心话题）",
  "turns": [
    {{"speaker": "A", "name": "{host_a}", "text": "..."}},
    {{"speaker": "B", "name": "{host_b}", "text": "..."}}
  ]
}}
"""


def _resolve_curated_items(
    raw_items_json: list[dict[str, Any]],
    cluster_map: dict[str, EventCluster],
) -> list[CuratedItem]:
    curated: list[CuratedItem] = []
    used_primary_ids: set[str] = set()

    for idx, entry in enumerate(raw_items_json, start=1):
        cid = str(entry.get("cluster_id") or "").strip()
        cluster = cluster_map.get(cid)
        if not cluster or cid in used_primary_ids:
            continue
        used_primary_ids.add(cid)

        section = str(entry.get("section") or cluster.primary.section_hint).strip()
        if section not in SECTION_ORDER:
            section = cluster.primary.section_hint
        if section not in SECTION_ORDER:
            section = "ai_models"

        extra_links: list[SourceLink] = []
        seen_urls = {cluster.primary.canonical_url}

        def _add_link(name: str, url: str, canonical: str) -> None:
            if url and canonical not in seen_urls and len(extra_links) < 3:
                seen_urls.add(canonical)
                extra_links.append(SourceLink(name=name, url=url))

        for rel in cluster.related:
            _add_link(rel.source, rel.url, rel.canonical_url)

        for extra_cid in entry.get("extra_cluster_ids") or []:
            extra_cluster = cluster_map.get(str(extra_cid).strip())
            if extra_cluster:
                used_primary_ids.add(extra_cluster.cluster_id)
                _add_link(
                    extra_cluster.primary.source,
                    extra_cluster.primary.url,
                    extra_cluster.primary.canonical_url,
                )

        facts = [str(x).strip() for x in (entry.get("key_facts") or []) if str(x).strip()]
        if not facts:
            facts = [str(entry.get("one_liner") or cluster.primary.title)]

        tags = [str(t).strip() for t in (entry.get("tags") or []) if str(t).strip()][:4]

        curated.append(
            CuratedItem(
                id=f"n{idx:02d}",
                title_zh=str(entry.get("title_zh") or cluster.primary.title).strip(),
                original_title=cluster.primary.title,
                section=section,
                importance=max(1, min(5, int(entry.get("importance") or 3))),
                one_liner=str(entry.get("one_liner") or "").strip(),
                key_facts=facts[:3],
                so_what=str(entry.get("so_what") or "").strip(),
                open_source_angle=str(entry.get("open_source_angle") or "").strip(),
                primary_url=cluster.primary.url,
                source_name=cluster.primary.source,
                published_at=cluster.primary.published_at,
                extra_sources=extra_links,
                tags=tags,
            )
        )

    # Sort by section order, then importance descending
    section_rank = {sec: i for i, sec in enumerate(SECTION_ORDER)}
    curated.sort(key=lambda it: (section_rank.get(it.section, 9), -it.importance))
    for idx, it in enumerate(curated, start=1):
        it.id = f"n{idx:02d}"
    return curated


def _parse_podcast_script(
    payload: dict[str, Any],
    settings: Settings,
    fallback_title: str,
) -> PodcastScript:
    turns_raw = payload.get("turns") or []
    turns: list[DialogueTurn] = []
    for row in turns_raw:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        speaker = str(row.get("speaker") or "A").strip().upper()
        if speaker not in ("A", "B"):
            speaker = "A"
        if settings.podcast_style == "single":
            speaker = "A"
        name = (
            settings.podcast_host_a_name
            if speaker == "A"
            else settings.podcast_host_b_name
        )
        turns.append(DialogueTurn(speaker=speaker, name=name, text=text))

    return PodcastScript(
        title=str(payload.get("title") or fallback_title).strip(),
        style=settings.podcast_style,
        summary=str(payload.get("summary") or "").strip(),
        turns=turns,
    )


async def curate_with_gemini(
    *,
    clusters: list[EventCluster],
    settings: Settings,
    date_str: str,
    issue_number: int,
    raw_count: int,
) -> DailyDigest:
    client = GeminiClient(settings)
    top_clusters = clusters[:80]
    cluster_map = {c.cluster_id: c for c in top_clusters}

    candidates_json = json.dumps(
        [c.to_compact_dict() for c in top_clusters],
        ensure_ascii=False,
        indent=1,
    )

    user_prompt = (
        f"今天是 {date_str}（第 {issue_number} 期早报）。\n"
        f"请从下面 {len(top_clusters)} 个候选事件聚类中，去重并精选出最多 {settings.max_daily_items} 条最高价值资讯"
        f"（建议结构：AI 大模型与应用 4 条、开源与技术前沿 3 条、硬件与前沿科技 3 条；可根据当天重磅程度微调）。\n\n"
        f"候选事件列表：\n{candidates_json}"
    )

    logger.info("Calling Gemini (%s) to curate %d clusters...", settings.gemini_flash_model, len(top_clusters))
    curation_data = await client.generate_json(
        system_prompt=_CURATION_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        tier="flash",
        temperature=0.35,
        max_output_tokens=16384,
    )

    curated_items = _resolve_curated_items(
        curation_data.get("items") or [],
        cluster_map,
    )
    if not curated_items:
        raise RuntimeError("Gemini returned 0 valid curated items.")

    headline = str(curation_data.get("headline") or curated_items[0].title_zh).strip()
    editor_note = str(curation_data.get("editor_note") or "").strip()

    # Step 2: Generate conversational podcast script using Pro tier
    digest_for_podcast = json.dumps(
        {
            "date": date_str,
            "issue_number": issue_number,
            "headline": headline,
            "editor_note": editor_note,
            "items": [it.to_dict() for it in curated_items],
        },
        ensure_ascii=False,
        indent=1,
    )
    podcast_user_prompt = (
        f"请根据以下 {date_str} 第 {issue_number} 期 AI 与科技早报内容，创作今日通勤播客脚本：\n\n"
        f"{digest_for_podcast}"
    )

    logger.info("Calling Gemini (%s) to write podcast script...", settings.gemini_pro_model)
    podcast_data = await client.generate_json(
        system_prompt=_build_podcast_system_prompt(settings),
        user_prompt=podcast_user_prompt,
        tier="pro",
        temperature=0.72,
        max_output_tokens=12288,
    )
    podcast_script = _parse_podcast_script(
        podcast_data,
        settings,
        fallback_title=f"第{issue_number}期｜{headline}",
    )

    return DailyDigest(
        date=date_str,
        issue_number=issue_number,
        generated_at=settings.now().isoformat(),
        headline=headline,
        editor_note=editor_note,
        items=curated_items,
        podcast_script=podcast_script,
        stats={
            "mode": "gemini",
            "raw_count": raw_count,
            "cluster_count": len(clusters),
            "selected_count": len(curated_items),
            "podcast_chars": podcast_script.char_count,
            "token_usage": client.usage.to_dict(),
        },
    )


def curate_demo_fallback(
    *,
    clusters: list[EventCluster],
    settings: Settings,
    date_str: str,
    issue_number: int,
    raw_count: int,
) -> DailyDigest:
    """Offline / no-API-key preview builder using real fetched clusters."""
    selected: list[EventCluster] = []
    quotas = {"ai_models": 4, "open_source": 3, "hardware_frontier": 3}
    used: set[str] = set()

    for sec in SECTION_ORDER:
        count = 0
        for c in clusters:
            if c.cluster_id in used:
                continue
            if c.primary.section_hint == sec:
                selected.append(c)
                used.add(c.cluster_id)
                count += 1
                if count >= quotas[sec]:
                    break

    for c in clusters:
        if len(selected) >= settings.max_daily_items:
            break
        if c.cluster_id not in used:
            selected.append(c)
            used.add(c.cluster_id)

    items: list[CuratedItem] = []
    for idx, c in enumerate(selected, start=1):
        p = c.primary
        summary_clean = p.summary.strip() or f"来自 {p.source} 的最新科技动态。"
        sec = p.section_hint if p.section_hint in SECTION_ORDER else "ai_models"
        extra_links = [
            SourceLink(name=r.source, url=r.url)
            for r in c.related[:2]
            if r.url != p.url
        ]
        open_angle = ""
        if sec == "open_source":
            open_angle = "预览模式示例：配置 GEMINI_API_KEY 后，这里将由 Gemini 自动拆解该项目/论文解决的痛点、对比优势与上手门槛。"
        items.append(
            CuratedItem(
                id=f"n{idx:02d}",
                title_zh=p.title[:48],
                original_title=p.title,
                section=sec,
                importance=5 if idx <= 2 else (4 if idx <= 6 else 3),
                one_liner=summary_clean[:70],
                key_facts=[
                    f"一手来源：{p.source}（原始语言：{'中文' if p.lang == 'zh' else '英文'}）",
                    summary_clean[:95],
                    f"同事件关联报道数：{1 + len(c.related)} 个来源",
                ],
                so_what="当前为本地演示模式，填入 GEMINI_API_KEY 后将由 Gemini 自动完成中文化润色与深度影响解读。",
                open_source_angle=open_angle,
                primary_url=p.url,
                source_name=p.source,
                published_at=p.published_at,
                extra_sources=extra_links,
                tags=p.tags[:3] or [SECTION_META[sec]["short"]],
            )
        )

    section_rank = {sec: i for i, sec in enumerate(SECTION_ORDER)}
    items.sort(key=lambda it: (section_rank.get(it.section, 9), -it.importance))
    for idx, it in enumerate(items, start=1):
        it.id = f"n{idx:02d}"

    host_a = settings.podcast_host_a_name
    host_b = settings.podcast_host_b_name
    top_titles = [it.title_zh for it in items[:3]]

    if settings.podcast_style == "single":
        turns = [
            DialogueTurn("A", host_a, f"早上好，欢迎收听 {date_str} 第 {issue_number} 期每日 AI 科技早报。今天我们一共从全球信息源中精选了 {len(items)} 条高价值动态。"),
            DialogueTurn("A", host_a, f"首先聚焦今日核心看点：{'；'.join(top_titles)}。目前处于无密钥演示模式，接入 Gemini API 后，这里将自动生成完整流畅的中文口语精讲。"),
            DialogueTurn("A", host_a, "以上就是本期演示版快报，完整的原文链接和高颜值早报长图已经为你准备好，我们明天早上八点见。"),
        ]
    else:
        turns = [
            DialogueTurn("A", host_a, f"早上好，欢迎来到 {date_str} 的每日 AI 科技早茶，我是{host_a}。"),
            DialogueTurn("B", host_b, f"哈喽大家好，我是{host_b}。今天我们这套引擎已经自动从全球二十多个科技源里抓回了 {raw_count} 条原始动态，去重精选出 {len(items)} 条。"),
            DialogueTurn("A", host_a, f"没错！今天榜单最靠前的焦点包括：{top_titles[0] if top_titles else '前沿 AI 动态'}。"),
            DialogueTurn("B", host_b, "现在听到的这段是无密钥演示模式，主要用来验收双人语音合成、停顿节奏和播客订阅链路。只要把你的 Gemini API Key 填进环境变量，我俩明天就能把每条海外重磅新闻和开源项目给你聊透。"),
            DialogueTurn("A", host_a, "没错，早报高清长图和所有原文链接都已经同步生成好了，方便你直接转发微信群或者收藏慢看。"),
            DialogueTurn("B", host_b, "感谢收听今天的演示期早茶，祝你今天工作顺利，我们下期见！"),
        ]

    headline = f"{date_str} AI 与科技精选早报（演示模式）"
    podcast = PodcastScript(
        title=f"第{issue_number}期｜{date_str} AI 与科技早茶（演示版）",
        style=settings.podcast_style,
        summary=f"本期从 {raw_count} 条原始资讯中实时采集并去重精选 {len(items)} 条，涵盖 AI 大模型、开源前沿与硬核硬件。",
        turns=turns,
    )

    return DailyDigest(
        date=date_str,
        issue_number=issue_number,
        generated_at=settings.now().isoformat(),
        headline=headline,
        editor_note=f"今日共实时采集 {raw_count} 条中英文原始资讯，经事件级聚类去重为 {len(clusters)} 个独立事件，精选 {len(items)} 条呈现（填入 GEMINI_API_KEY 即可解锁全量 AI 中文精译与深度播客）。",
        items=items,
        podcast_script=podcast,
        stats={
            "mode": "demo",
            "raw_count": raw_count,
            "cluster_count": len(clusters),
            "selected_count": len(items),
            "podcast_chars": podcast.char_count,
        },
    )
