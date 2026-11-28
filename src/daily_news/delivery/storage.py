from __future__ import annotations

import json
import logging
import mimetypes
from pathlib import Path

from daily_news.config import Settings
from daily_news.models import DailyDigest, WeeklyDigest

logger = logging.getLogger(__name__)


def load_all_daily_digests(settings: Settings) -> list[DailyDigest]:
    daily_dir = settings.data_dir / "daily"
    if not daily_dir.exists():
        return []
    digests: list[DailyDigest] = []
    for fp in sorted(daily_dir.glob("*.json"), reverse=True):
        try:
            digests.append(DailyDigest.from_dict(json.loads(fp.read_text(encoding="utf-8"))))
        except Exception as exc:
            logger.warning("Skipping corrupt daily archive %s: %s", fp.name, exc)
    return digests


def load_all_weekly_digests(settings: Settings) -> list[WeeklyDigest]:
    weekly_dir = settings.data_dir / "weekly"
    if not weekly_dir.exists():
        return []
    digests: list[WeeklyDigest] = []
    for fp in sorted(weekly_dir.glob("*.json"), reverse=True):
        try:
            digests.append(WeeklyDigest.from_dict(json.loads(fp.read_text(encoding="utf-8"))))
        except Exception as exc:
            logger.warning("Skipping corrupt weekly archive %s: %s", fp.name, exc)
    return digests


def next_issue_number(settings: Settings, date_str: str) -> int:
    existing = load_all_daily_digests(settings)
    for d in existing:
        if d.date == date_str:
            return d.issue_number
    if not existing:
        return 1
    return max(d.issue_number for d in existing) + 1


def save_daily_digest(digest: DailyDigest, settings: Settings) -> Path:
    archive_path = settings.data_dir / "daily" / f"{digest.date}.json"
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(digest.to_dict(), ensure_ascii=False, indent=2)
    archive_path.write_text(content, encoding="utf-8")

    # Also mirror a copy into site/episodes/<date>/digest.json for static consumers / Phase 2 PWA
    site_json = settings.site_dir / "episodes" / digest.date / "digest.json"
    site_json.parent.mkdir(parents=True, exist_ok=True)
    site_json.write_text(content, encoding="utf-8")
    return archive_path


def save_weekly_digest(weekly: WeeklyDigest, settings: Settings) -> Path:
    archive_path = settings.data_dir / "weekly" / f"{weekly.week_id}.json"
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(weekly.to_dict(), ensure_ascii=False, indent=2)
    archive_path.write_text(content, encoding="utf-8")

    site_json = settings.site_dir / "weekly" / weekly.week_id / "weekly.json"
    site_json.parent.mkdir(parents=True, exist_ok=True)
    site_json.write_text(content, encoding="utf-8")
    return archive_path


def _guess_content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".xml":
        return "application/rss+xml; charset=utf-8"
    if ext == ".html":
        return "text/html; charset=utf-8"
    if ext == ".json":
        return "application/json; charset=utf-8"
    if ext == ".mp3":
        return "audio/mpeg"
    if ext == ".png":
        return "image/png"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def upload_site_to_r2(settings: Settings) -> int:
    """Optionally sync generated site/ assets to Cloudflare R2 (S3-compatible)."""
    if not settings.has_r2:
        return 0
    try:
        import boto3  # type: ignore[import-not-found]
    except ImportError:
        logger.warning(
            "R2 credentials detected, but boto3 is not installed. Run `pip install boto3` to enable R2 sync."
        )
        return 0

    s3 = boto3.client(
        "s3",
        endpoint_url=settings.r2_endpoint_url,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key,
        region_name="auto",
    )

    uploaded = 0
    for fp in settings.site_dir.rglob("*"):
        if not fp.is_file():
            continue
        rel_key = fp.relative_to(settings.site_dir).as_posix()
        content_type = _guess_content_type(fp)
        cache_control = (
            "public, max-age=300"
            if fp.suffix.lower() in (".xml", ".html", ".json")
            else "public, max-age=604800"
        )
        s3.upload_file(
            str(fp),
            settings.r2_bucket_name,
            rel_key,
            ExtraArgs={"ContentType": content_type, "CacheControl": cache_control},
        )
        uploaded += 1

    logger.info("Synced %d files to Cloudflare R2 bucket [%s].", uploaded, settings.r2_bucket_name)
    return uploaded
