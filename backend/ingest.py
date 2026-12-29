"""Media ingestion: URL download (yt-dlp), local upload, waveform extraction, and real demo stream generator."""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import numpy as np
import yt_dlp

from .captions import normalize_word_timings
from .config import PROJECTS_DIR, UPLOADS_DIR
from .models import SourceMetadata, WordToken


def probe_video(video_path: Path) -> dict:
    """Inspect video metadata using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    info = json.loads(res.stdout)
    streams = info.get("streams", [])
    fmt = info.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    width = int(video_stream.get("width", 1280)) if video_stream else 1280
    height = int(video_stream.get("height", 720)) if video_stream else 720

    fps = 30.0
    if video_stream and video_stream.get("avg_frame_rate"):
        raw = video_stream["avg_frame_rate"]
        if "/" in raw:
            num, den = raw.split("/", 1)
            if float(den) > 0:
                fps = round(float(num) / float(den), 2)
        else:
            fps = round(float(raw), 2)

    duration = float(fmt.get("duration") or (video_stream.get("duration") if video_stream else 0.0) or 0.0)
    video_codec = str((video_stream or {}).get("codec_name") or "").lower()
    audio_codec = str((audio_stream or {}).get("codec_name") or "").lower()
    return {
        "width": width,
        "height": height,
        "fps": fps if fps > 0 else 30.0,
        "duration": round(duration, 2),
        "has_audio": audio_stream is not None,
        "video_codec": video_codec,
        "audio_codec": audio_codec,
    }


def extract_waveform(video_path: Path, bins: int = 160) -> list[float]:
    """Decode audio to low-rate mono PCM and compute normalized RMS amplitude bars."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(video_path),
        "-ac",
        "1",
        "-ar",
        "2000",
        "-f",
        "s16le",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return [0.25] * bins

    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size < bins:
        return [round(float(np.abs(samples).mean()), 3)] * bins

    chunks = np.array_split(samples, bins)
    rms = np.array([float(np.sqrt(np.mean(c * c) + 1e-9)) for c in chunks])
    peak = float(np.max(rms)) if rms.size else 1.0
    if peak < 1e-6:
        return [0.15] * bins
    normalized = np.clip(rms / peak, 0.04, 1.0)
    return [round(float(v), 3) for v in normalized]


def detect_platform(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if "twitch.tv" in host:
        return "Twitch"
    if "youtube.com" in host or "youtu.be" in host:
        return "YouTube"
    if "kick.com" in host:
        return "Kick"
    if "tiktok.com" in host:
        return "TikTok"
    return "Live Stream"


def sanitize_streamer_name(raw: Optional[str], fallback: str = "Featured Streamer") -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return fallback
    return re.sub(r"\s+", " ", cleaned)[:60]


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "").strip()


def _pick_bold_font_arg() -> str:
    """Return an FFmpeg drawtext fontfile=... arg valid on Linux, macOS, or Windows."""
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("C:/Windows/Fonts/segoeuib.ttf"),
    ]
    for p in candidates:
        if p.exists():
            escaped = p.as_posix().replace(":", "\\:")
            return f"fontfile='{escaped}':"
    return ""


def generate_demo_stream(project_id: str) -> SourceMetadata:
    """Generate a real 78-second 1280x720 broadcast-style demo video with dynamic audio peaks using FFmpeg."""
    proj_dir = PROJECTS_DIR / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)
    out_path = proj_dir / "source.mp4"
    font_arg = _pick_bold_font_arg()

    # Build a crisp multi-scene 1280x720 stream simulation:
    # - Animated arena gameplay backdrop + stylized corner facecam frame + subtle HUD ticker
    # - Dynamic audio envelope with 4 distinct highlight peaks (at ~10s, ~29s, ~49s, ~66s)
    #   so real FFmpeg/numpy peak detection finds the exact highlights!
    duration = 78
    audio_expr = (
        "0.07*sin(2*PI*160*t)+0.03*sin(2*PI*320*t)"
        "+0.34*exp(-((t-11)*(t-11))/8)*(sin(2*PI*330*t)+0.55*sin(2*PI*495*t))"
        "+0.38*exp(-((t-30)*(t-30))/9)*(sin(2*PI*392*t)+0.65*sin(2*PI*587*t))"
        "+0.32*exp(-((t-49)*(t-49))/7)*(sin(2*PI*440*t)+0.50*sin(2*PI*660*t))"
        "+0.42*exp(-((t-67)*(t-67))/9)*(sin(2*PI*523*t)+0.70*sin(2*PI*784*t))"
    )

    video_filter = (
        "color=c=#0d1321:s=1280x720:r=30:d=78,"
        # Subtle horizon / arena geometry bands (fast, zero per-pixel geq overhead)
        "drawbox=x=0:y=0:w=1280:h=340:color=#172033@0.95:t=fill,"
        "drawbox=x=0:y=340:w=1280:h=380:color=#0f172a@0.95:t=fill,"
        "drawbox=x=0:y=338:w=1280:h=4:color=#334155@0.8:t=fill,"
        # Moving arena panels for crisp motion
        "drawbox=x='mod(t*95,1280)-120':y=210:w=180:h=128:color=#1e293b@0.9:t=fill,"
        "drawbox=x='mod(t*150+460,1280)-120':y=380:w=220:h=160:color=#1e293b@0.85:t=fill,"
        "drawbox=x='mod(t*240+180,1280)-60':y=490:w=110:h=72:color=#0ea5e9@0.45:t=fill,"
        # Highlight glow pulse bars synced with audio peaks
        "drawbox=x=0:y=0:w=1280:h=720:color=#facc15@0.10:t=fill:enable='between(t,8,14)',"
        "drawbox=x=0:y=0:w=1280:h=720:color=#fb7185@0.10:t=fill:enable='between(t,27,33)',"
        "drawbox=x=0:y=0:w=1280:h=720:color=#22d3ee@0.10:t=fill:enable='between(t,46,52)',"
        "drawbox=x=0:y=0:w=1280:h=720:color=#4ade80@0.11:t=fill:enable='between(t,64,70)',"
        # Top-right simulated streamer facecam box (so 'split' layout isolates facecam cleanly)
        "drawbox=x=890:y=24:w=364:h=228:color=#1e293b@0.96:t=fill,"
        "drawbox=x=890:y=24:w=364:h=228:color=#f43f5e@0.92:t=4,"
        "drawbox=x=1028:y=68:w=88:h=88:color=#e2e8f0@0.92:t=fill,"
        "drawbox=x=990:y=164:w=164:h=82:color=#f43f5e@0.88:t=fill,"
        f"drawtext={font_arg}"
        "text='CAM  NovaPlaysLive':x=910:y=36:fontsize=17:fontcolor=#f8fafc,"
        # Live badge
        "drawbox=x=36:y=28:w=116:h=38:color=#e11d48@0.95:t=fill,"
        f"drawtext={font_arg}"
        "text='LIVE':x=66:y=38:fontsize=20:fontcolor=white,"
        f"drawtext={font_arg}"
        "text='48.2K VIEWERS':x=170:y=39:fontsize=18:fontcolor=#cbd5e1,"
        # Center HUD gameplay reticle + killfeed bar
        "drawbox=x=610:y=358:w=60:h=4:color=#22d3ee@0.9:t=fill,"
        "drawbox=x=638:y=330:w=4:h=60:color=#22d3ee@0.9:t=fill,"
        "drawbox=x=36:y=626:w=1208:h=58:color=#090d16@0.82:t=fill,"
        f"drawtext={font_arg}"
        "text='RANKED FINALS  |  LIVE STREAM VOD  |  %{pts\\:hms}':"
        "x=60:y=644:fontsize=22:fontcolor=#e5e7eb,"
        # Scene peak callouts synchronized with audio peaks
        f"drawtext={font_arg}"
        "text='1v3 ENDGAME CLUTCH':x=56:y=118:fontsize=52:fontcolor=#facc15:"
        "borderw=4:bordercolor=black:enable='between(t,4,19)',"
        f"drawtext={font_arg}"
        "text='WAIT FOR THAT FAIL':x=56:y=118:fontsize=52:fontcolor=#fb7185:"
        "borderw=4:bordercolor=black:enable='between(t,22,38)',"
        f"drawtext={font_arg}"
        "text='SPICY HOT TAKE':x=56:y=118:fontsize=52:fontcolor=#22d3ee:"
        "borderw=4:bordercolor=black:enable='between(t,41,57)',"
        f"drawtext={font_arg}"
        "text='CHAT EXPLODED':x=56:y=118:fontsize=52:fontcolor=#4ade80:"
        "borderw=4:bordercolor=black:enable='between(t,60,76)',"
        # Moving action bar along bottom of arena
        "drawbox=x='mod(t*260,1220)':y=594:w=110:h=10:color=#facc15@0.92:t=fill"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        video_filter,
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc=exprs={audio_expr}:s=48000:d={duration}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "24",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)

    meta = probe_video(out_path)
    waveform = extract_waveform(out_path, bins=160)
    return SourceMetadata(
        project_id=project_id,
        source_type="demo",
        source_url="demo://kai-apex-finals-vod",
        title="Insane Late-Night Ranked Finals Stream (Demo VOD)",
        streamer_name="NovaPlaysLive",
        platform="Twitch",
        filename=out_path.name,
        video_url=f"/api/projects/{project_id}/source",
        duration=meta["duration"],
        width=meta["width"],
        height=meta["height"],
        fps=meta["fps"],
        has_audio=meta["has_audio"],
        waveform=waveform,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def is_aria2_available() -> bool:
    """Return True if aria2c is installed on PATH for multi-connection downloads."""
    return shutil.which("aria2c") is not None


def build_format_selector(quality_mode: str = "1080p") -> str:
    """Build a yt-dlp format selector that strictly prefers resolutions above 720p.

    Prefers H.264/AAC MP4 first so FFmpeg can remux/trim instantaneously via stream copy
    without slow CPU re-encoding. Falls back to any codec >720p, and only drops to best
    available if the source video itself has no stream taller than 720p.
    """
    if quality_mode == "max_hd":
        return (
            "bestvideo[vcodec^=avc1][height>720][ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo[height>720]+bestaudio/"
            "best[height>720]/"
            "bestvideo+bestaudio/"
            "best"
        )
    # Default "1080p": strictly >720p, preferring 1080p H.264/AAC for speed + compatibility
    return (
        "bestvideo[vcodec^=avc1][height>720][height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
        "bestvideo[vcodec^=avc1][height>720][ext=mp4]+bestaudio[ext=m4a]/"
        "bestvideo[height>720][height<=1080]+bestaudio/"
        "bestvideo[height>720]+bestaudio/"
        "best[height>720]/"
        "bestvideo+bestaudio/"
        "best"
    )


def build_turbo_ydl_opts(
    out_template: str,
    fmt: Optional[str] = None,
    use_aria2: bool = False,
    progress_hook: Optional[Callable[[dict], None]] = None,
    extra_opts: Optional[dict] = None,
) -> dict:
    """Configure yt-dlp for maximum download throughput above 720p."""
    ydl_opts: dict = {
        "merge_output_format": "mp4",
        "outtmpl": out_template,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "retries": 8,
        "fragment_retries": 10,
        "file_access_retries": 5,
        "concurrent_fragment_downloads": 16,
        "http_chunk_size": 10 * 1024 * 1024,  # 10 MB chunks bypass YouTube throttling
        "buffersize": 1024 * 1024,            # 1 MB socket read buffer
        "hls_prefer_native": True,
        "socket_timeout": 20,
        "continuedl": True,
    }
    if fmt:
        ydl_opts["format"] = fmt
    if use_aria2:
        # Use aria2c 16-connection acceleration for DASH/HTTPS streams while keeping
        # native 16-thread fragment downloading for HLS/m3u8 streams (more reliable).
        ydl_opts["external_downloader"] = {
            "default": "aria2c",
            "m3u8": "native",
            "m3u8_native": "native",
        }
        ydl_opts["external_downloader_args"] = {
            "aria2c": [
                "-x", "16",
                "-s", "16",
                "-k", "1M",
                "--min-split-size=1M",
                "--max-connection-per-server=16",
                "--file-allocation=none",
                "--optimize-concurrent-downloads=true",
                "--summary-interval=1",
            ]
        }
    if progress_hook:
        ydl_opts["progress_hooks"] = [progress_hook]
    if extra_opts:
        ydl_opts.update(extra_opts)
    return ydl_opts


def _can_stream_copy_mp4(meta: dict) -> bool:
    """Return True when video/audio codecs are already browser-safe MP4 codecs."""
    vcodec = (meta.get("video_codec") or "").lower()
    acodec = (meta.get("audio_codec") or "").lower()
    video_ok = vcodec in ("h264", "avc1")
    audio_ok = (not meta.get("has_audio")) or acodec in ("aac", "mp4a")
    return video_ok and audio_ok


_SUB_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
)
_CUE_RANGE_RE = re.compile(
    r"((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})"
)
_INLINE_TAG_RE = re.compile(r"<((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})>")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _parse_ts(ts: str) -> float:
    m = _SUB_TIME_RE.match(ts.strip())
    if not m:
        return 0.0
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2))
    seconds = int(m.group(3))
    ms = int(m.group(4))
    return hours * 3600.0 + minutes * 60.0 + seconds + ms / 1000.0


def download_platform_subtitles(
    url: str,
    out_dir: Path,
    preferred_langs: Optional[list[str]] = None,
) -> Optional[Path]:
    """Download platform manual or auto subtitles (VTT/SRT, KB-sized) without downloading video.

    Returns the best downloaded subtitle file path, or None if unavailable.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    langs = preferred_langs or ["en.*", "en", "hi.*", "hi"]
    sub_template = str(out_dir / "subs.%(ext)s")

    # Clean stale subtitle files if any
    for old in out_dir.glob("subs.*"):
        old.unlink(missing_ok=True)

    # First try manual subtitles (higher accuracy than auto-generated), then fall back to auto subs
    for is_auto in (False, True):
        opts = {
            "skip_download": True,
            "writesubtitles": not is_auto,
            "writeautomaticsub": is_auto,
            "subtitleslangs": langs,
            "subtitlesformat": "vtt/srt/best",
            "outtmpl": sub_template,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "no_color": True,
            "socket_timeout": 15,
            "retries": 2,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url, download=True)
        except Exception:
            continue

        candidates = sorted(
            p for p in out_dir.glob("subs.*")
            if p.suffix.lower() in (".vtt", ".srt") and p.stat().st_size > 0
        )
        if candidates:
            # Prefer English or Hindi exact matches if multiple languages downloaded
            for pref in (".en.", ".en-orig.", ".hi."):
                for p in candidates:
                    if pref in p.name.lower():
                        return p
            return candidates[0]

    return None


def parse_subtitle_file_to_words(sub_path: Path) -> list[WordToken]:
    """Parse a WebVTT or SRT file into absolute-time WordTokens.

    Handles YouTube's inline word-level timestamps (`<00:00:01.200><c> word</c>`)
    and deduplicates rolling duplicate lines emitted by auto-captions.
    """
    if not sub_path.exists():
        return []
    raw = sub_path.read_text(encoding="utf-8", errors="ignore")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")

    blocks = re.split(r"\n\s*\n", raw)
    words: list[WordToken] = []
    last_line_text = ""

    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue

        range_idx = -1
        range_match = None
        for idx, ln in enumerate(lines):
            m = _CUE_RANGE_RE.search(ln)
            if m:
                range_idx = idx
                range_match = m
                break
        if range_idx < 0 or range_match is None:
            continue

        cue_start = _parse_ts(range_match.group(1))
        cue_end = _parse_ts(range_match.group(2))
        if cue_end <= cue_start:
            continue

        text_lines = lines[range_idx + 1 :]
        if not text_lines:
            continue

        joined_raw = " ".join(text_lines)

        # Case 1: Inline word-level timestamps (YouTube auto-captions VTT)
        if _INLINE_TAG_RE.search(joined_raw):
            # YouTube rolling VTT often puts the previous line without inline tags first,
            # followed by the new line with inline `<timestamp><c> word</c>` tags.
            tagged_line = next((ln for ln in text_lines if _INLINE_TAG_RE.search(ln)), joined_raw)
            parts = _INLINE_TAG_RE.split(tagged_line)
            # parts alternates: [text0, ts1, text1, ts2, text2, ...]
            timed_chunks: list[tuple[float, str]] = []
            cur_ts = cue_start
            for i in range(0, len(parts), 2):
                chunk_txt = html.unescape(_HTML_TAG_RE.sub("", parts[i])).strip()
                if chunk_txt:
                    timed_chunks.append((cur_ts, chunk_txt))
                if i + 1 < len(parts):
                    cur_ts = max(cur_ts, _parse_ts(parts[i + 1]))

            if timed_chunks:
                for idx, (t_start, chunk_txt) in enumerate(timed_chunks):
                    t_end = timed_chunks[idx + 1][0] if idx + 1 < len(timed_chunks) else cue_end
                    t_end = max(t_start + 0.08, t_end)
                    toks = [t for t in chunk_txt.split() if t]
                    if not toks:
                        continue
                    step = (t_end - t_start) / len(toks)
                    for j, tok in enumerate(toks):
                        w_s = t_start + j * step
                        w_e = max(w_s + 0.04, t_start + (j + 1) * step)
                        # Skip immediate duplicate word with identical timing
                        if words and words[-1].word.lower() == tok.lower() and abs(words[-1].start - w_s) < 0.25:
                            continue
                        words.append(WordToken(word=tok, start=w_s, end=w_e))
                last_line_text = " ".join(c[1] for c in timed_chunks).strip().lower()
                continue

        # Case 2: Standard cue-level SRT/VTT (no inline word timestamps)
        clean_text = html.unescape(_HTML_TAG_RE.sub("", joined_raw))
        clean_text = re.sub(r"\s+", " ", clean_text).strip()
        if not clean_text:
            continue
        low = clean_text.lower()
        # Skip exact duplicate rolling cues
        if low == last_line_text:
            continue
        if last_line_text and low.startswith(last_line_text) and len(low) > len(last_line_text):
            clean_text = clean_text[len(last_line_text) :].strip()
            low = clean_text.lower()
            if not clean_text:
                continue
        last_line_text = low

        toks = [t for t in clean_text.split() if t]
        if not toks:
            continue
        step = (cue_end - cue_start) / len(toks)
        for i, tok in enumerate(toks):
            w_s = cue_start + i * step
            w_e = max(w_s + 0.04, cue_start + (i + 1) * step)
            words.append(WordToken(word=tok, start=w_s, end=w_e))

    words.sort(key=lambda w: w.start)
    return words


def slice_subtitle_words(
    all_words: list[WordToken],
    start: float,
    end: float,
) -> tuple[str, list[WordToken]]:
    """Extract normalized, non-overlapping clip-relative words from source-level subtitles."""
    if not all_words or end <= start:
        return "", []
    duration = max(0.5, end - start)
    sliced: list[WordToken] = []
    for w in all_words:
        if w.end <= start:
            continue
        if w.start >= end:
            break
        rel_s = max(0.0, w.start - start)
        rel_e = min(duration, max(rel_s + 0.04, w.end - start))
        if rel_s >= duration:
            continue
        sliced.append(WordToken(word=w.word, start=rel_s, end=rel_e))
    if not sliced:
        return "", []
    safe_words = normalize_word_timings(sliced, max_duration=duration)
    transcript = " ".join(w.word for w in safe_words).strip()
    return transcript, safe_words


def ingest_from_url(
    url: str,
    streamer_name: Optional[str] = None,
    max_duration_sec: int = 600,
    quality_mode: str = "1080p",
    progress_callback: Optional[Callable[[dict], None]] = None,
    project_id: Optional[str] = None,
) -> SourceMetadata:
    """Download a live stream snippet or VOD (>720p preferred) using turbo yt-dlp / aria2c."""
    project_id = project_id or uuid.uuid4().hex[:10]
    proj_dir = PROJECTS_DIR / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)
    out_template = str(proj_dir / "source.%(ext)s")

    aria2_ready = is_aria2_available()
    active_engine = "aria2c 16×" if aria2_ready else "yt-dlp 16× chunked"

    def _emit(payload: dict) -> None:
        if progress_callback:
            try:
                progress_callback({"engine": active_engine, **payload})
            except Exception:
                pass

    stream_progress: dict[str, tuple[float, float, float]] = {}

    def _make_progress_hook(engine_label: str) -> Callable[[dict], None]:
        def _hook(d: dict) -> None:
            status = d.get("status")
            fname = str(d.get("filename") or "main")
            if status == "downloading":
                downloaded = float(d.get("downloaded_bytes") or 0.0)
                total = float(d.get("total_bytes") or d.get("total_bytes_estimate") or 0.0)
                speed = float(d.get("speed") or 0.0)
                eta = d.get("eta")
                stream_progress[fname] = (downloaded, total, speed)

                sum_dl = sum(v[0] for v in stream_progress.values())
                sum_tot = sum(v[1] for v in stream_progress.values())
                pct = round(min(99.0, (sum_dl / sum_tot) * 100.0), 1) if sum_tot > 0 else 0.0
                mb_s = round(speed / (1024 * 1024), 2) if speed > 0 else 0.0
                mbps = round((speed * 8) / 1_000_000, 1) if speed > 0 else 0.0
                _emit({
                    "phase": "downloading",
                    "engine": engine_label,
                    "percent": pct,
                    "speed_bytes_per_sec": round(speed, 1),
                    "speed_mb_s": mb_s,
                    "speed_mbps": mbps,
                    "downloaded_mb": round(sum_dl / (1024 * 1024), 2),
                    "total_mb": round(sum_tot / (1024 * 1024), 2) if sum_tot > 0 else 0.0,
                    "eta_sec": int(eta) if isinstance(eta, (int, float)) else None,
                    "message": (
                        f"Downloading ({engine_label}): {mb_s:.2f} MB/s ({mbps:.1f} Mbps)"
                        if mb_s > 0
                        else f"Downloading ({engine_label})..."
                    ),
                })
            elif status == "finished":
                downloaded = float(d.get("downloaded_bytes") or d.get("total_bytes") or 0.0)
                stream_progress[fname] = (downloaded, downloaded, 0.0)
                _emit({
                    "phase": "merging",
                    "engine": engine_label,
                    "percent": 95.0,
                    "message": "Download finished — preparing video...",
                })
        return _hook

    def _attempt_download(extra_opts: dict, fmt: Optional[str], use_aria2: bool) -> dict:
        nonlocal active_engine
        engine_label = "aria2c 16×" if use_aria2 else "yt-dlp 16× chunked"
        active_engine = engine_label
        stream_progress.clear()
        _emit({
            "phase": "resolving",
            "percent": 2.0,
            "message": f"Resolving >720p stream ({engine_label})...",
        })
        ydl_opts = build_turbo_ydl_opts(
            out_template=out_template,
            fmt=fmt,
            use_aria2=use_aria2,
            progress_hook=_make_progress_hook(engine_label),
            extra_opts=extra_opts,
        )
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return ydl.extract_info(url, download=True)

    # IMPORTANT:
    # 1. Do NOT pass download_ranges to yt-dlp for VOD/video links — it makes FFmpeg pull
    #    signed URLs directly and frequently fails with HTTP 403 (exit code 3436169992).
    # 2. Do NOT set max_filesize — long VODs exceed it and trigger "Requested format is not available".
    # 3. Strictly prefer >720p across all client fallbacks (1080p default, or max HD up to 4K).
    primary_fmt = build_format_selector(quality_mode)
    high_hd_fmt = build_format_selector("max_hd")
    attempts: list[tuple[str, dict, Optional[str]]] = [
        ("default", {}, primary_fmt),
        ("visionos", {"extractor_args": {"youtube": {"player_client": ["visionos"]}}}, primary_fmt),
        ("android_vr", {"extractor_args": {"youtube": {"player_client": ["android_vr"]}}}, primary_fmt),
        ("auto", {"extractor_args": {"youtube": {"player_client": ["tv", "web"]}}}, high_hd_fmt),
    ]
    info = None
    errors: list[str] = []
    for label, extra, fmt in attempts:
        # Try aria2c first if installed; automatically retry same attempt with native 16x if it fails
        engine_modes = [True, False] if aria2_ready else [False]
        for use_aria2 in engine_modes:
            for old in proj_dir.glob("source.*"):
                old.unlink(missing_ok=True)
            try:
                info = _attempt_download(extra, fmt, use_aria2)
                break
            except Exception as exc:
                mode_tag = "aria2c" if use_aria2 else "native"
                errors.append(f"[{label}/{mode_tag}] {_strip_ansi(str(exc))}")
        if info is not None:
            break

    if info is None:
        combined = " | ".join(errors) if errors else "Download failed"
        hint = (
            " — Try updating yt-dlp (`run.bat` updates automatically, or run `.venv\\Scripts\\pip install -U yt-dlp`), "
            "or download the video and use Upload Local Video."
        )
        raise RuntimeError(f"{errors[0] if errors else combined}{hint}")

    # Locate downloaded file
    candidates = [p for p in sorted(proj_dir.glob("source.*")) if p.suffix.lower() not in (".part", ".ytdl")]
    if not candidates:
        raise RuntimeError("Failed to locate downloaded media file.")
    downloaded = candidates[0]
    final_path = proj_dir / "source.mp4"

    # Trim / remux locally with FFmpeg — use instant stream copy when codecs are already H.264/AAC!
    raw_meta = probe_video(downloaded)
    needs_trim = max_duration_sec > 0 and raw_meta["duration"] > max_duration_sec + 1.0
    if downloaded != final_path or needs_trim:
        temp_out = proj_dir / "source_trimmed.mp4"
        can_copy = _can_stream_copy_mp4(raw_meta)
        _emit({
            "phase": "remuxing",
            "percent": 96.0,
            "message": (
                "Fast stream-copy remux (<1s)..."
                if can_copy
                else "Optimizing video codec to MP4 (H.264)..."
            ),
        })
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(downloaded)]
        if needs_trim:
            cmd += ["-t", str(max_duration_sec)]
        if can_copy:
            cmd += ["-c", "copy", "-movflags", "+faststart", str(temp_out)]
        else:
            cmd += [
                "-c:v", "libx264", "-preset", "ultrafast", "-threads", "0",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart",
                str(temp_out),
            ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 and can_copy:
            # Rare container edge case: fall back to fast H.264 re-encode
            fallback_cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(downloaded)]
            if needs_trim:
                fallback_cmd += ["-t", str(max_duration_sec)]
            fallback_cmd += [
                "-c:v", "libx264", "-preset", "ultrafast", "-threads", "0",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart",
                str(temp_out),
            ]
            subprocess.run(fallback_cmd, check=True)
        elif proc.returncode != 0:
            raise RuntimeError(f"FFmpeg processing failed: {proc.stderr.strip()[:400]}")
        downloaded.unlink(missing_ok=True)
        temp_out.replace(final_path)

    _emit({
        "phase": "analyzing",
        "percent": 98.0,
        "message": "Extracting audio waveform & detecting highlights...",
    })
    meta = probe_video(final_path)
    wf_bins = min(900, max(160, int(round(meta["duration"] / 2.0))))
    waveform = extract_waveform(final_path, bins=wf_bins)
    detected_streamer = sanitize_streamer_name(
        streamer_name or info.get("uploader") or info.get("channel") or info.get("creator"),
        "Featured Streamer",
    )
    from .copywriter import detect_language
    title_str = str(info.get("title") or "Live Stream Recording")[:120]
    detected_lang = detect_language(
        f"{title_str} {info.get('description') or ''}"[:400],
        hint=info.get("language"),
    )
    return SourceMetadata(
        project_id=project_id,
        source_type="url",
        source_url=url,
        title=title_str,
        streamer_name=detected_streamer,
        platform=detect_platform(url),
        filename=final_path.name,
        video_url=f"/api/projects/{project_id}/source",
        duration=meta["duration"],
        width=meta["width"],
        height=meta["height"],
        fps=meta["fps"],
        has_audio=meta["has_audio"],
        detected_language=detected_lang,
        waveform=waveform,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def ingest_from_upload(
    saved_path: Path,
    original_filename: str,
    streamer_name: Optional[str] = None,
    title: Optional[str] = None,
) -> SourceMetadata:
    """Register an uploaded local video file into a project directory."""
    project_id = uuid.uuid4().hex[:10]
    proj_dir = PROJECTS_DIR / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)
    final_path = proj_dir / "source.mp4"

    if saved_path.suffix.lower() == ".mp4":
        saved_path.replace(final_path)
    else:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(saved_path),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(final_path),
            ],
            check=True,
        )
        saved_path.unlink(missing_ok=True)

    meta = probe_video(final_path)
    wf_bins = min(900, max(160, int(round(meta["duration"] / 2.0))))
    waveform = extract_waveform(final_path, bins=wf_bins)
    clean_title = (title or Path(original_filename).stem.replace("_", " ").replace("-", " ")).strip()
    from .copywriter import detect_language
    detected_lang = detect_language(clean_title)
    return SourceMetadata(
        project_id=project_id,
        source_type="upload",
        source_url=None,
        title=clean_title[:120] or "Uploaded Stream Clip",
        streamer_name=sanitize_streamer_name(streamer_name, "Featured Streamer"),
        platform="Uploaded VOD",
        filename=final_path.name,
        video_url=f"/api/projects/{project_id}/source",
        duration=meta["duration"],
        width=meta["width"],
        height=meta["height"],
        fps=meta["fps"],
        has_audio=meta["has_audio"],
        detected_language=detected_lang,
        waveform=waveform,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
