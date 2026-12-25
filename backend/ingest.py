"""Media ingestion: URL download (yt-dlp), local upload, waveform extraction, and real demo stream generator."""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import numpy as np
import yt_dlp

from .config import PROJECTS_DIR, UPLOADS_DIR
from .models import SourceMetadata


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
    return {
        "width": width,
        "height": height,
        "fps": fps if fps > 0 else 30.0,
        "duration": round(duration, 2),
        "has_audio": audio_stream is not None,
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


def ingest_from_url(
    url: str,
    streamer_name: Optional[str] = None,
    max_duration_sec: int = 600,
) -> SourceMetadata:
    """Download a live stream snippet or VOD using yt-dlp into a new project folder."""
    project_id = uuid.uuid4().hex[:10]
    proj_dir = PROJECTS_DIR / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)
    out_template = str(proj_dir / "source.%(ext)s")

    def _attempt_download(extra_opts: dict, fmt: Optional[str]) -> dict:
        ydl_opts = {
            "merge_output_format": "mp4",
            "outtmpl": out_template,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "no_color": True,
            "retries": 5,
            "fragment_retries": 5,
            "concurrent_fragment_downloads": 4,
            "socket_timeout": 25,
            **extra_opts,
        }
        if fmt:
            ydl_opts["format"] = fmt
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return ydl.extract_info(url, download=True)

    # IMPORTANT:
    # 1. Do NOT pass download_ranges to yt-dlp for VOD/video links — it makes FFmpeg pull
    #    signed URLs directly and frequently fails with HTTP 403 (exit code 3436169992).
    # 2. Do NOT set max_filesize — long VODs exceed it and trigger "Requested format is not available".
    # 3. Include bestvideo+bestaudio on fallbacks so YouTube DASH-only streams download cleanly.
    h264_1080 = (
        "bestvideo[vcodec^=avc1][height<=1080][ext=mp4]+bestaudio[ext=m4a]/"
        "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
    )
    h264_720 = (
        "bestvideo[vcodec^=avc1][height<=720][ext=mp4]+bestaudio[ext=m4a]/"
        "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
    )
    attempts: list[tuple[str, dict, Optional[str]]] = [
        ("default", {}, h264_1080),
        ("visionos", {"extractor_args": {"youtube": {"player_client": ["visionos"]}}}, h264_1080),
        ("android_vr", {"extractor_args": {"youtube": {"player_client": ["android_vr"]}}}, h264_720),
        ("auto", {"extractor_args": {"youtube": {"player_client": ["tv", "web"]}}}, None),
    ]
    info = None
    errors: list[str] = []
    for label, extra, fmt in attempts:
        for old in proj_dir.glob("source.*"):
            old.unlink(missing_ok=True)
        try:
            info = _attempt_download(extra, fmt)
            break
        except Exception as exc:
            errors.append(f"[{label}] {_strip_ansi(str(exc))}")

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

    # Trim locally with FFmpeg if longer than max_duration_sec, and ensure mp4 H.264/AAC
    raw_meta = probe_video(downloaded)
    needs_trim = max_duration_sec > 0 and raw_meta["duration"] > max_duration_sec + 1.0
    if downloaded != final_path or needs_trim:
        temp_out = proj_dir / "source_trimmed.mp4"
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(downloaded)]
        if needs_trim:
            cmd += ["-t", str(max_duration_sec)]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(temp_out)]
        subprocess.run(cmd, check=True)
        downloaded.unlink(missing_ok=True)
        temp_out.replace(final_path)

    meta = probe_video(final_path)
    waveform = extract_waveform(final_path, bins=160)
    detected_streamer = sanitize_streamer_name(
        streamer_name or info.get("uploader") or info.get("channel") or info.get("creator"),
        "Featured Streamer",
    )
    return SourceMetadata(
        project_id=project_id,
        source_type="url",
        source_url=url,
        title=str(info.get("title") or "Live Stream Recording")[:120],
        streamer_name=detected_streamer,
        platform=detect_platform(url),
        filename=final_path.name,
        video_url=f"/api/projects/{project_id}/source",
        duration=meta["duration"],
        width=meta["width"],
        height=meta["height"],
        fps=meta["fps"],
        has_audio=meta["has_audio"],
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
    waveform = extract_waveform(final_path, bins=160)
    clean_title = (title or Path(original_filename).stem.replace("_", " ").replace("-", " ")).strip()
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
        waveform=waveform,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
