from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


SECTION_ORDER = ("ai_models", "open_source", "hardware_frontier")

SECTION_META: dict[str, dict[str, str]] = {
    "ai_models": {
        "title": "AI 大模型与应用",
        "short": "AI 前沿",
        "en": "AI MODELS & APPS",
        "accent": "#2563EB",
        "bg": "#EFF6FF",
        "border": "#BFDBFE",
    },
    "open_source": {
        "title": "开源与技术前沿",
        "short": "开源 / 论文",
        "en": "OPEN SOURCE & PAPERS",
        "accent": "#059669",
        "bg": "#ECFDF5",
        "border": "#A7F3D0",
    },
    "hardware_frontier": {
        "title": "硬件与前沿科技",
        "short": "硬件 / 机器人",
        "en": "HARDWARE & FRONTIER",
        "accent": "#D97706",
        "bg": "#FFFBEB",
        "border": "#FDE68A",
    },
}


def resolve_project_root() -> Path:
    """Resolve repository root reliably even on non-ASCII Windows paths."""
    env_root = os.getenv("DAILY_NEWS_ROOT")
    if env_root:
        return Path(env_root).resolve()
    # src/daily_news/config.py -> repo root is 3 levels up
    return Path(__file__).resolve().parents[2]


def get_timezone(tz_name: str) -> tzinfo:
    """Return tzinfo with graceful Windows Python 3.9 fallback when tzdata is absent."""
    if ZoneInfo is not None:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    if tz_name in ("Asia/Shanghai", "Asia/Chongqing", "PRC", "CST"):
        return timezone(timedelta(hours=8), name="CST")
    if tz_name in ("UTC", "Etc/UTC"):
        return timezone.utc
    return timezone(timedelta(hours=8), name=tz_name)


@dataclass
class Settings:
    project_root: Path
    config_path: Path
    data_dir: Path
    site_dir: Path

    # Gemini API
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_flash_model: str = "gemini-3.8-flash"
    gemini_pro_model: str = "gemini-3.1-pro-preview"

    # Network
    http_proxy: str = ""
    github_token: str = ""

    # Podcast / TTS
    podcast_style: str = "dual"
    podcast_host_a_name: str = "晓晓"
    podcast_host_a_voice: str = "zh-CN-XiaoxiaoNeural"
    podcast_host_b_name: str = "云希"
    podcast_host_b_voice: str = "zh-CN-YunxiNeural"
    podcast_speech_rate: str = "+4%"
    podcast_pause_ms: int = 280

    # Public RSS metadata
    public_base_url: str = "https://example.github.io/daily-ai-news"
    podcast_title: str = "每日 AI 科技早茶"
    podcast_subtitle: str = "每天 4 分钟，双人精讲全球 AI 大模型、开源前沿与硬核科技"
    podcast_author: str = "每日资讯 AI 引擎"
    podcast_email: str = "podcast@example.com"

    # WeCom
    wecom_corp_id: str = ""
    wecom_agent_id: str = ""
    wecom_secret: str = ""
    wecom_to_user: str = "@all"
    wecom_webhook_url: str = ""

    # PushPlus (personal WeChat delivery)
    pushplus_token: str = ""
    pushplus_channel: str = "wechat"
    pushplus_topic: str = ""

    # Pipeline tuning
    timezone_name: str = "Asia/Shanghai"
    lookback_hours: int = 36
    max_daily_items: int = 10

    # Optional R2 storage
    r2_endpoint_url: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""

    sources_config: dict[str, Any] = field(default_factory=dict)

    @property
    def tz(self) -> tzinfo:
        return get_timezone(self.timezone_name)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    @property
    def has_gemini(self) -> bool:
        return bool(self.gemini_api_key.strip())

    @property
    def has_wecom_app(self) -> bool:
        return bool(
            self.wecom_corp_id.strip()
            and self.wecom_agent_id.strip()
            and self.wecom_secret.strip()
        )

    @property
    def has_wecom_webhook(self) -> bool:
        return bool(self.wecom_webhook_url.strip())

    @property
    def has_pushplus(self) -> bool:
        return bool(self.pushplus_token.strip())

    @property
    def has_r2(self) -> bool:
        return bool(
            self.r2_endpoint_url.strip()
            and self.r2_access_key_id.strip()
            and self.r2_secret_access_key.strip()
            and self.r2_bucket_name.strip()
        )

    @property
    def clean_public_base_url(self) -> str:
        return self.public_base_url.rstrip("/")

    def ensure_directories(self) -> None:
        (self.data_dir / "daily").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "weekly").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "raw").mkdir(parents=True, exist_ok=True)
        (self.site_dir / "episodes").mkdir(parents=True, exist_ok=True)
        (self.site_dir / "weekly").mkdir(parents=True, exist_ok=True)
        (self.site_dir / "podcast").mkdir(parents=True, exist_ok=True)


def load_settings(root: Path | None = None) -> Settings:
    project_root = (root or resolve_project_root()).resolve()
    env_file = project_root / ".env"
    if env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False, encoding="utf-8")

    config_path = project_root / "config" / "sources.yaml"
    sources_config: dict[str, Any] = {}
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            sources_config = yaml.safe_load(fh) or {}

    def _int(name: str, default: int) -> int:
        raw = os.getenv(name, "").strip()
        if not raw:
            return default
        try:
            return int(raw)
        except ValueError:
            return default

    proxy = (
        os.getenv("HTTP_PROXY", "").strip()
        or os.getenv("HTTPS_PROXY", "").strip()
        or os.getenv("http_proxy", "").strip()
        or os.getenv("https_proxy", "").strip()
    )

    settings = Settings(
        project_root=project_root,
        config_path=config_path,
        data_dir=project_root / "data",
        site_dir=project_root / "site",
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_base_url=os.getenv(
            "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"
        ).strip()
        or "https://generativelanguage.googleapis.com/v1beta",
        gemini_flash_model=os.getenv("GEMINI_FLASH_MODEL", "gemini-3.8-flash").strip()
        or "gemini-3.8-flash",
        gemini_pro_model=os.getenv("GEMINI_PRO_MODEL", "gemini-3.1-pro-preview").strip()
        or "gemini-3.1-pro-preview",
        http_proxy=proxy,
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        podcast_style=(os.getenv("PODCAST_STYLE", "dual").strip().lower() or "dual"),
        podcast_host_a_name=os.getenv("PODCAST_HOST_A_NAME", "晓晓").strip() or "晓晓",
        podcast_host_a_voice=os.getenv(
            "PODCAST_HOST_A_VOICE", "zh-CN-XiaoxiaoNeural"
        ).strip()
        or "zh-CN-XiaoxiaoNeural",
        podcast_host_b_name=os.getenv("PODCAST_HOST_B_NAME", "云希").strip() or "云希",
        podcast_host_b_voice=os.getenv(
            "PODCAST_HOST_B_VOICE", "zh-CN-YunxiNeural"
        ).strip()
        or "zh-CN-YunxiNeural",
        podcast_speech_rate=os.getenv("PODCAST_SPEECH_RATE", "+4%").strip() or "+4%",
        podcast_pause_ms=_int("PODCAST_PAUSE_MS", 280),
        public_base_url=os.getenv(
            "PUBLIC_BASE_URL", "https://example.github.io/daily-ai-news"
        ).strip()
        or "https://example.github.io/daily-ai-news",
        podcast_title=os.getenv("PODCAST_TITLE", "每日 AI 科技早茶").strip()
        or "每日 AI 科技早茶",
        podcast_subtitle=os.getenv(
            "PODCAST_SUBTITLE",
            "每天 4 分钟，双人精讲全球 AI 大模型、开源前沿与硬核科技",
        ).strip(),
        podcast_author=os.getenv("PODCAST_AUTHOR", "每日资讯 AI 引擎").strip()
        or "每日资讯 AI 引擎",
        podcast_email=os.getenv("PODCAST_EMAIL", "podcast@example.com").strip()
        or "podcast@example.com",
        wecom_corp_id=os.getenv("WECOM_CORP_ID", "").strip(),
        wecom_agent_id=os.getenv("WECOM_AGENT_ID", "").strip(),
        wecom_secret=os.getenv("WECOM_SECRET", "").strip(),
        wecom_to_user=os.getenv("WECOM_TO_USER", "@all").strip() or "@all",
        wecom_webhook_url=os.getenv("WECOM_WEBHOOK_URL", "").strip(),
        pushplus_token=os.getenv("PUSHPLUS_TOKEN", "").strip(),
        pushplus_channel=os.getenv("PUSHPLUS_CHANNEL", "wechat").strip() or "wechat",
        pushplus_topic=os.getenv("PUSHPLUS_TOPIC", "").strip(),
        timezone_name=os.getenv("TIMEZONE", "Asia/Shanghai").strip()
        or "Asia/Shanghai",
        lookback_hours=_int("LOOKBACK_HOURS", 36),
        max_daily_items=_int("MAX_DAILY_ITEMS", 10),
        r2_endpoint_url=os.getenv("R2_ENDPOINT_URL", "").strip(),
        r2_access_key_id=os.getenv("R2_ACCESS_KEY_ID", "").strip(),
        r2_secret_access_key=os.getenv("R2_SECRET_ACCESS_KEY", "").strip(),
        r2_bucket_name=os.getenv("R2_BUCKET_NAME", "").strip(),
        sources_config=sources_config,
    )
    settings.ensure_directories()
    return settings
