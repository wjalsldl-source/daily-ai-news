from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from daily_news.models import EventCluster, RawItem

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "ref",
    "ref_src",
    "source",
    "spm",
    "from",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "s",
    "t",
}

_STOP_WORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "into",
    "your",
    "about",
    "new",
    "how",
    "why",
    "what",
    "are",
    "now",
    "can",
    "has",
    "have",
    "will",
    "its",
    "over",
    "more",
    "than",
    "just",
    "using",
    "via",
    "out",
    "not",
    "all",
    "you",
    "our",
    "they",
    "their",
    "after",
    "first",
    "says",
    "launches",
    "announces",
    "releases",
    "发布",
    "推出",
    "上线",
    "正式",
    "全新",
    "最新",
    "开源",
    "今日",
    "重磅",
    "刚刚",
    "宣布",
    "模型",
    "技术",
    "科技",
}

# Proper nouns & model/hardware tokens that strongly anchor cross-lingual matching
_ENTITY_PATTERN = re.compile(
    r"\b(?:"
    r"gpt[- ]?\d(?:\.\d+)?(?:[- ]?(?:mini|nano|pro|turbo|o))?"
    r"|claude[- ]?\d?(?:\.\d+)?(?:[- ]?(?:opus|sonnet|haiku))?"
    r"|gemini[- ]?\d?(?:\.\d+)?(?:[- ]?(?:pro|flash|ultra|nano))?"
    r"|deepseek[- ]?[a-z0-9.+-]*"
    r"|qwen[- ]?\d?(?:\.\d+)?[a-z0-9.-]*"
    r"|llama[- ]?\d(?:\.\d+)?[a-z0-9.-]*"
    r"|mistral|mixtral|grok[- ]?\d?(?:\.\d+)?|sora|veo|codex|cursor|windsurf|antigravity"
    r"|openai|anthropic|deepmind|google|meta|microsoft|nvidia|amd|intel|tsmc|apple|tesla|spacex|xai"
    r"|hugging ?face|pytorch|vllm|ollama|langchain|mcp|cuda|blackwell|rubin|rtx ?\d{4}"
    r"|waymo|optimus|figure ?\d+|unitree|humanoid|robotaxi"
    r"|[a-z0-9_.-]+/[a-z0-9_.-]+"
    r")\b",
    re.IGNORECASE,
)


def canonicalize_url(url: str) -> str:
    """Normalize a URL by removing tracking params, fragments, and www prefix."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except Exception:
        return raw

    scheme = "https" if parsed.scheme in ("http", "https", "") else parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = re.sub(r"/+", "/", parsed.path).rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_query.sort()
    query = urlencode(filtered_query)
    return urlunparse((scheme, netloc, path, "", query, ""))


def stable_item_id(url: str, title: str) -> str:
    base = canonicalize_url(url) or title.strip().lower()
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:12]


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"[\s\-_|:：丨【】\[\]()（）《》“”\"'.,!?！？/]+", " ", title.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def tokenize(text: str) -> set[str]:
    """Extract informative ASCII words and CJK bigrams for similarity comparison."""
    norm = normalize_title(text)
    tokens: set[str] = set()
    for word in re.findall(r"[a-z0-9][a-z0-9.+_-]{1,}", norm):
        if word not in _STOP_WORDS:
            tokens.add(word)
    for cjk_run in re.findall(r"[\u4e00-\u9fff]{2,}", norm):
        if len(cjk_run) == 2:
            if cjk_run not in _STOP_WORDS:
                tokens.add(cjk_run)
        else:
            for i in range(len(cjk_run) - 1):
                bg = cjk_run[i : i + 2]
                if bg not in _STOP_WORDS:
                    tokens.add(bg)
    return tokens


def extract_entities(text: str) -> set[str]:
    found: set[str] = set()
    for match in _ENTITY_PATTERN.findall(text or ""):
        norm = re.sub(r"[\s_-]+", "", match.lower())
        if len(norm) >= 3:
            found.add(norm)
    return found


def event_similarity(a: RawItem, b: RawItem) -> float:
    """Compute an event-level similarity score in [0.0, 1.0]."""
    if a.canonical_url and a.canonical_url == b.canonical_url:
        return 1.0

    norm_a = normalize_title(a.title)
    norm_b = normalize_title(b.title)
    if norm_a == norm_b:
        return 1.0

    toks_a = tokenize(a.title)
    toks_b = tokenize(b.title)
    jaccard = 0.0
    if toks_a and toks_b:
        jaccard = len(toks_a & toks_b) / len(toks_a | toks_b)

    seq_ratio = SequenceMatcher(None, norm_a, norm_b).ratio()

    # Cross-lingual or entity-anchored similarity
    ent_a = extract_entities(a.title)
    ent_b = extract_entities(b.title)
    entity_score = 0.0
    if ent_a and ent_b:
        overlap = ent_a & ent_b
        if len(overlap) >= 2:
            entity_score = min(0.88, 0.55 + 0.15 * len(overlap))
        elif len(overlap) == 1 and a.lang != b.lang:
            # One distinctive entity + similar numeric/version cue across EN/ZH
            nums_a = set(re.findall(r"\b\d+(?:\.\d+)?[bkmgt]?\b", a.title.lower()))
            nums_b = set(re.findall(r"\b\d+(?:\.\d+)?[bkmgt]?\b", b.title.lower()))
            if nums_a & nums_b:
                entity_score = 0.72

    return max(jaccard, seq_ratio * 0.92 if a.lang == b.lang else 0.0, entity_score)


def _item_rank_key(item: RawItem) -> tuple[float, int, float, str]:
    # Prefer higher source authority weight, English first-hand origin on tie, then score
    return (
        item.weight,
        1 if item.lang == "en" else 0,
        item.score,
        item.published_at,
    )


def cluster_events(
    items: list[RawItem],
    similarity_threshold: float = 0.58,
) -> list[EventCluster]:
    """Group duplicate/same-event reports into single EventClusters."""
    if not items:
        return []

    # Sort best-authority items first so cluster primaries are authoritative
    sorted_items = sorted(items, key=_item_rank_key, reverse=True)
    clusters: list[EventCluster] = []

    for item in sorted_items:
        matched_cluster: EventCluster | None = None
        best_sim = 0.0

        for cluster in clusters:
            sim = event_similarity(item, cluster.primary)
            if sim >= similarity_threshold and sim > best_sim:
                best_sim = sim
                matched_cluster = cluster

        if matched_cluster is not None:
            # Avoid exact duplicate URL inside related
            existing_urls = {
                x.canonical_url for x in matched_cluster.all_items if x.canonical_url
            }
            if not item.canonical_url or item.canonical_url not in existing_urls:
                matched_cluster.related.append(item)
                # Multi-source corroboration boosts importance gently
                matched_cluster.combined_weight += min(0.35, item.weight * 0.2)
        else:
            clusters.append(
                EventCluster(
                    cluster_id=f"c{len(clusters) + 1:03d}",
                    primary=item,
                    related=[],
                    combined_weight=item.weight + min(0.4, item.score / 1000.0),
                )
            )

    clusters.sort(key=lambda c: (c.combined_weight, c.primary.published_at), reverse=True)
    # Re-index cluster IDs cleanly after final sort
    for idx, cluster in enumerate(clusters, start=1):
        cluster.cluster_id = f"c{idx:03d}"
    return clusters
