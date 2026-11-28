from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

import edge_tts

from daily_news.config import Settings
from daily_news.models import DialogueTurn, PodcastScript

logger = logging.getLogger(__name__)

# MPEG Audio Layer III bitrate tables (kbps)
_BITRATES_MPEG1_L3 = [
    0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0
]
_BITRATES_MPEG2_L3 = [
    0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0
]
_SAMPLE_RATES = {
    3: [44100, 48000, 32000],  # MPEG 1
    2: [22050, 24000, 16000],  # MPEG 2
    0: [11025, 12050, 8000],   # MPEG 2.5
}

_CLEAN_MD_RE = re.compile(r"[*_`#~>\[\]]+")
_MULTI_SPACE_RE = re.compile(r"\s+")


def sanitize_tts_text(text: str) -> str:
    cleaned = _CLEAN_MD_RE.sub("", text or "")
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def _parse_mpeg_frame_header(data: bytes, offset: int) -> tuple[int, float, bytes] | None:
    """Parse a 4-byte MPEG Layer III frame header.

    Returns (frame_length_bytes, frame_duration_sec, header_4_bytes) or None.
    """
    if offset + 4 > len(data):
        return None
    b0, b1, b2, b3 = data[offset], data[offset + 1], data[offset + 2], data[offset + 3]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return None

    version_id = (b1 >> 3) & 0x03
    layer_id = (b1 >> 1) & 0x03
    bitrate_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    padding = (b2 >> 1) & 0x01

    if version_id == 1 or layer_id != 1:  # layer_id == 1 => Layer III (MP3)
        return None
    if bitrate_idx in (0, 15) or sr_idx == 3:
        return None

    sample_rate = _SAMPLE_RATES[version_id][sr_idx]
    if version_id == 3:  # MPEG 1
        bitrate_bps = _BITRATES_MPEG1_L3[bitrate_idx] * 1000
        samples_per_frame = 1152
        frame_len = (144 * bitrate_bps) // sample_rate + padding
    else:  # MPEG 2 / 2.5
        bitrate_bps = _BITRATES_MPEG2_L3[bitrate_idx] * 1000
        samples_per_frame = 576
        frame_len = (72 * bitrate_bps) // sample_rate + padding

    if frame_len < 16 or offset + frame_len > len(data):
        return None

    duration = samples_per_frame / float(sample_rate)
    return frame_len, duration, bytes((b0, b1, b2, b3))


def extract_clean_mp3_frames(mp3_bytes: bytes) -> tuple[bytes, float, bytes | None]:
    """Extract raw audio MPEG frames (stripping ID3v2/ID3v1/Xing headers).

    Returns (clean_frame_bytes, duration_seconds, template_header_4bytes).
    """
    n = len(mp3_bytes)
    pos = 0

    # Skip leading ID3v2 tag if present
    if n >= 10 and mp3_bytes[:3] == b"ID3":
        tag_size = (
            ((mp3_bytes[6] & 0x7F) << 21)
            | ((mp3_bytes[7] & 0x7F) << 14)
            | ((mp3_bytes[8] & 0x7F) << 7)
            | (mp3_bytes[9] & 0x7F)
        )
        pos = min(n, 10 + tag_size)

    # Ignore trailing ID3v1 tag if present
    end = n - 128 if n >= 128 and mp3_bytes[n - 128 : n - 125] == b"TAG" else n

    chunks: list[bytes] = []
    total_duration = 0.0
    template_header: bytes | None = None

    while pos + 4 <= end:
        parsed = _parse_mpeg_frame_header(mp3_bytes, pos)
        if parsed is None:
            pos += 1
            continue
        frame_len, frame_dur, hdr = parsed
        frame = mp3_bytes[pos : pos + frame_len]
        pos += frame_len

        # Skip VBR Xing/Info metadata frames so concatenated streams seek cleanly
        if not chunks and (b"Xing" in frame[:48] or b"Info" in frame[:48]):
            continue

        if template_header is None:
            # Build unpadded header template (clear padding bit and set protection=1 no CRC)
            h1 = hdr[1] | 0x01
            h2 = hdr[2] & ~0x02
            template_header = bytes((hdr[0], h1, h2, hdr[3]))

        chunks.append(frame)
        total_duration += frame_dur

    return b"".join(chunks), total_duration, template_header


def build_silence_mp3(template_header: bytes | None, pause_ms: int) -> tuple[bytes, float]:
    """Generate valid silent MP3 frames matching the stream codec parameters."""
    if not template_header or pause_ms <= 0:
        return b"", 0.0

    # Parse exact frame length and duration for our unpadded template header
    probe = template_header + b"\x00" * 1024
    parsed = _parse_mpeg_frame_header(probe, 0)
    if parsed is None:
        return b"", 0.0
    frame_len, frame_dur, _ = parsed

    frame_count = max(1, int(round((pause_ms / 1000.0) / frame_dur)))
    silent_frame = template_header + (b"\x00" * (frame_len - 4))
    return silent_frame * frame_count, frame_count * frame_dur


def measure_mp3_duration(mp3_bytes: bytes) -> float:
    _, duration, _ = extract_clean_mp3_frames(mp3_bytes)
    return duration


def format_duration_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


async def _synthesize_turn(
    turn: DialogueTurn,
    voice: str,
    rate: str,
    semaphore: asyncio.Semaphore,
    proxy: str = "",
) -> bytes:
    clean_text = sanitize_tts_text(turn.text)
    if not clean_text:
        return b""

    async with semaphore:
        for attempt in range(1, 4):
            try:
                kwargs: dict[str, str] = {"voice": voice, "rate": rate}
                if proxy:
                    kwargs["proxy"] = proxy
                comm = edge_tts.Communicate(clean_text, **kwargs)
                buf = bytearray()
                async for chunk in comm.stream():
                    if chunk.get("type") == "audio":
                        buf.extend(chunk["data"])
                if buf:
                    return bytes(buf)
                raise RuntimeError("Empty audio buffer from Edge-TTS")
            except Exception as exc:
                if attempt >= 3:
                    raise RuntimeError(
                        f"Edge-TTS failed for voice={voice} after 3 attempts: {exc}"
                    ) from exc
                logger.warning(
                    "Edge-TTS attempt %d/3 failed (%s), retrying...", attempt, exc
                )
                await asyncio.sleep(1.2 * attempt)
    return b""


async def synthesize_podcast_mp3(
    script: PodcastScript,
    output_path: Path,
    settings: Settings,
) -> tuple[float, int]:
    """Synthesize multi-speaker dialogue to a single seamless MP3 without ffmpeg.

    Returns (duration_seconds, file_size_bytes).
    """
    if not script.turns:
        raise ValueError("PodcastScript has no dialogue turns to synthesize.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(4)

    tasks = []
    for turn in script.turns:
        voice = (
            settings.podcast_host_a_voice
            if turn.speaker == "A"
            else settings.podcast_host_b_voice
        )
        tasks.append(
            _synthesize_turn(
                turn=turn,
                voice=voice,
                rate=settings.podcast_speech_rate,
                semaphore=sem,
                proxy=settings.http_proxy,
            )
        )

    logger.info(
        "Synthesizing %d dialogue turns (%d chars) via Edge-TTS...",
        len(script.turns),
        script.char_count,
    )
    raw_chunks = await asyncio.gather(*tasks)

    merged_parts: list[bytes] = []
    total_duration = 0.0
    stream_template: bytes | None = None

    for idx, (turn, raw_mp3) in enumerate(zip(script.turns, raw_chunks)):
        if not raw_mp3:
            continue
        clean_frames, dur, tmpl = extract_clean_mp3_frames(raw_mp3)
        if not clean_frames:
            continue
        if stream_template is None and tmpl is not None:
            stream_template = tmpl

        # Insert natural conversational pause between turns
        if merged_parts:
            prev_speaker = script.turns[idx - 1].speaker
            pause_ms = (
                settings.podcast_pause_ms
                if prev_speaker != turn.speaker
                else max(120, settings.podcast_pause_ms // 2)
            )
            silence_bytes, silence_dur = build_silence_mp3(stream_template, pause_ms)
            if silence_bytes:
                merged_parts.append(silence_bytes)
                total_duration += silence_dur

        merged_parts.append(clean_frames)
        total_duration += dur

    final_bytes = b"".join(merged_parts)
    if not final_bytes:
        raise RuntimeError("No valid MP3 frames synthesized.")

    output_path.write_bytes(final_bytes)
    size_bytes = len(final_bytes)
    logger.info(
        "Podcast MP3 saved: %s (%s, %.2f MB)",
        output_path,
        format_duration_mmss(total_duration),
        size_bytes / (1024 * 1024),
    )
    return round(total_duration, 2), size_bytes
