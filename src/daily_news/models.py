from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class RawItem:
    id: str
    title: str
    url: str
    canonical_url: str
    source: str
    lang: str  # "en" | "zh"
    section_hint: str  # "ai_models" | "open_source" | "hardware_frontier"
    published_at: str  # ISO-8601 UTC string
    summary: str = ""
    score: float = 0.0
    weight: float = 1.0
    tags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RawItem:
        return cls(**data)


@dataclass
class EventCluster:
    cluster_id: str
    primary: RawItem
    related: list[RawItem] = field(default_factory=list)
    combined_weight: float = 1.0

    @property
    def all_items(self) -> list[RawItem]:
        return [self.primary, *self.related]

    def to_compact_dict(self) -> dict[str, Any]:
        sources = [self.primary.source]
        seen = {self.primary.source}
        for rel in self.related:
            if rel.source not in seen:
                sources.append(rel.source)
                seen.add(rel.source)
        return {
            "cluster_id": self.cluster_id,
            "title": self.primary.title,
            "url": self.primary.url,
            "source": self.primary.source,
            "lang": self.primary.lang,
            "section_hint": self.primary.section_hint,
            "published_at": self.primary.published_at,
            "summary": self.primary.summary[:320],
            "tags": self.primary.tags,
            "weight": round(self.combined_weight, 2),
            "corroborated_by": sources,
            "related": [
                {
                    "title": r.title,
                    "source": r.source,
                    "lang": r.lang,
                    "url": r.url,
                }
                for r in self.related[:3]
            ],
        }


@dataclass
class SourceLink:
    name: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "url": self.url}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceLink:
        return cls(name=str(data.get("name", "")), url=str(data.get("url", "")))


@dataclass
class CuratedItem:
    id: str
    title_zh: str
    original_title: str
    section: str  # "ai_models" | "open_source" | "hardware_frontier"
    importance: int  # 1-5
    one_liner: str
    key_facts: list[str]
    so_what: str
    primary_url: str
    source_name: str
    published_at: str = ""
    open_source_angle: str = ""
    extra_sources: list[SourceLink] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title_zh": self.title_zh,
            "original_title": self.original_title,
            "section": self.section,
            "importance": self.importance,
            "one_liner": self.one_liner,
            "key_facts": self.key_facts,
            "so_what": self.so_what,
            "open_source_angle": self.open_source_angle,
            "primary_url": self.primary_url,
            "source_name": self.source_name,
            "published_at": self.published_at,
            "extra_sources": [s.to_dict() for s in self.extra_sources],
            "tags": self.tags,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CuratedItem:
        return cls(
            id=str(data.get("id", "")),
            title_zh=str(data.get("title_zh", "")),
            original_title=str(data.get("original_title", "")),
            section=str(data.get("section", "ai_models")),
            importance=max(1, min(5, int(data.get("importance", 3)))),
            one_liner=str(data.get("one_liner", "")),
            key_facts=[str(x) for x in data.get("key_facts", [])],
            so_what=str(data.get("so_what", "")),
            open_source_angle=str(data.get("open_source_angle", "")),
            primary_url=str(data.get("primary_url", "")),
            source_name=str(data.get("source_name", "")),
            published_at=str(data.get("published_at", "")),
            extra_sources=[
                SourceLink.from_dict(s) for s in data.get("extra_sources", [])
            ],
            tags=[str(t) for t in data.get("tags", [])],
        )


@dataclass
class DialogueTurn:
    speaker: str  # "A" | "B"
    name: str
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"speaker": self.speaker, "name": self.name, "text": self.text}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DialogueTurn:
        return cls(
            speaker=str(data.get("speaker", "A")),
            name=str(data.get("name", "晓晓")),
            text=str(data.get("text", "")),
        )


@dataclass
class PodcastScript:
    title: str
    style: str  # "dual" | "single"
    summary: str
    turns: list[DialogueTurn]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "style": self.style,
            "summary": self.summary,
            "turns": [t.to_dict() for t in self.turns],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PodcastScript:
        return cls(
            title=str(data.get("title", "")),
            style=str(data.get("style", "dual")),
            summary=str(data.get("summary", "")),
            turns=[DialogueTurn.from_dict(t) for t in data.get("turns", [])],
        )

    @property
    def char_count(self) -> int:
        return sum(len(t.text) for t in self.turns)


@dataclass
class DailyDigest:
    date: str  # YYYY-MM-DD
    issue_number: int
    generated_at: str
    headline: str
    editor_note: str
    items: list[CuratedItem]
    podcast_script: PodcastScript
    stats: dict[str, Any] = field(default_factory=dict)
    assets: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "issue_number": self.issue_number,
            "generated_at": self.generated_at,
            "headline": self.headline,
            "editor_note": self.editor_note,
            "items": [i.to_dict() for i in self.items],
            "podcast_script": self.podcast_script.to_dict(),
            "stats": self.stats,
            "assets": self.assets,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DailyDigest:
        return cls(
            date=str(data["date"]),
            issue_number=int(data.get("issue_number", 1)),
            generated_at=str(data.get("generated_at", "")),
            headline=str(data.get("headline", "")),
            editor_note=str(data.get("editor_note", "")),
            items=[CuratedItem.from_dict(i) for i in data.get("items", [])],
            podcast_script=PodcastScript.from_dict(data.get("podcast_script", {})),
            stats=dict(data.get("stats", {})),
            assets=dict(data.get("assets", {})),
        )


@dataclass
class WeeklyTrend:
    title: str
    summary: str
    evidence_titles: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WeeklyTrend:
        return cls(
            title=str(data.get("title", "")),
            summary=str(data.get("summary", "")),
            evidence_titles=[str(x) for x in data.get("evidence_titles", [])],
        )


@dataclass
class WeeklyProject:
    title: str
    url: str
    why_notable: str
    how_to_use: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WeeklyProject:
        return cls(
            title=str(data.get("title", "")),
            url=str(data.get("url", "")),
            why_notable=str(data.get("why_notable", "")),
            how_to_use=str(data.get("how_to_use", "")),
        )


@dataclass
class WeeklyDigest:
    week_id: str  # e.g. 2026-W48
    date_range: str
    generated_at: str
    headline: str
    overview: str
    top_trends: list[WeeklyTrend]
    must_see_projects: list[WeeklyProject]
    next_week_watch: list[str]
    podcast_script: PodcastScript
    source_days: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    assets: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "week_id": self.week_id,
            "date_range": self.date_range,
            "generated_at": self.generated_at,
            "headline": self.headline,
            "overview": self.overview,
            "top_trends": [t.to_dict() for t in self.top_trends],
            "must_see_projects": [p.to_dict() for p in self.must_see_projects],
            "next_week_watch": self.next_week_watch,
            "podcast_script": self.podcast_script.to_dict(),
            "source_days": self.source_days,
            "stats": self.stats,
            "assets": self.assets,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WeeklyDigest:
        return cls(
            week_id=str(data["week_id"]),
            date_range=str(data.get("date_range", "")),
            generated_at=str(data.get("generated_at", "")),
            headline=str(data.get("headline", "")),
            overview=str(data.get("overview", "")),
            top_trends=[WeeklyTrend.from_dict(t) for t in data.get("top_trends", [])],
            must_see_projects=[
                WeeklyProject.from_dict(p) for p in data.get("must_see_projects", [])
            ],
            next_week_watch=[str(x) for x in data.get("next_week_watch", [])],
            podcast_script=PodcastScript.from_dict(data.get("podcast_script", {})),
            source_days=[str(d) for d in data.get("source_days", [])],
            stats=dict(data.get("stats", {})),
            assets=dict(data.get("assets", {})),
        )
