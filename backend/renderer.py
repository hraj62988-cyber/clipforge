"""Real FFmpeg 9:16 vertical renderer with Split/Blur/Center layouts and burned-in ASS subtitles."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .captions import generate_ass, generate_srt
from .config import EXPORTS_DIR, PROJECTS_DIR
from .models import ClipSegment, SourceMetadata


def _escape_ass_path(path: Path) -> str:
    """Escape path for FFmpeg libass filter on Linux."""
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def render_vertical_clip(clip: ClipSegment, source: SourceMetadata) -> dict:
    """Cut clip segment, convert 16:9 -> 9:16 (1080x1920), normalize audio, and burn styled ASS captions."""
    source_path = PROJECTS_DIR / source.project_id / source.filename
    if not source_path.exists():
        raise FileNotFoundError(f"Source video not found: {source_path}")

    out_dir = EXPORTS_DIR / source.project_id
    out_dir.mkdir(parents=True, exist_ok=True)

    ass_path = out_dir / f"{clip.id}.ass"
    srt_path = out_dir / f"{clip.id}.srt"
    mp4_path = out_dir / f"{clip.id}_9x16.mp4"

    ass_content = generate_ass(clip.words, clip.style, play_res_x=1080, play_res_y=1920)
    srt_content = generate_srt(clip.words, clip.style)
    ass_path.write_text(ass_content, encoding="utf-8")
    srt_path.write_text(srt_content, encoding="utf-8")

    ass_filename = f"{clip.id}.ass"
    duration = max(1.0, round(clip.end - clip.start, 2))

    # Build video filter graph for 1080x1920 vertical output
    # Using a relative ASS filename with cwd=out_dir avoids Windows drive-letter escaping bugs.
    if clip.layout == "split":
        # Top panel (1080x680): zoomed top-right facecam zone of stream
        # Bottom panel (1080x1240): centered gameplay frame
        vf = (
            "[0:v]split=2[cam][game];"
            "[cam]crop=iw*0.36:ih*0.42:iw*0.64:0,scale=1080:680:force_original_aspect_ratio=increase,crop=1080:680[top];"
            "[game]crop=ih*0.87:ih:(iw-ih*0.87)/2:0,scale=1080:1240:force_original_aspect_ratio=increase,crop=1080:1240[bot];"
            "[top][bot]vstack=inputs=2,"
            f"drawbox=x=0:y=676:w=1080:h=8:color=#0f172a@0.95:t=fill,"
            f"ass='{ass_filename}'[vout]"
        )
    elif clip.layout == "blur":
        # Classic viral podcast/stream blur fill: blurred 9:16 backdrop + crisp full-width 16:9 foreground
        vf = (
            "[0:v]split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:6,eq=brightness=-0.12[bgb];"
            "[fg]scale=1080:-2[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2-90,ass='{ass_filename}'[vout]"
        )
    else:
        # Center punch-in 9:16 crop
        vf = (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            f"ass='{ass_filename}'[vout]"
        )

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        f"{clip.start:.2f}",
        "-t",
        f"{duration:.2f}",
        "-i",
        str(source_path),
        "-filter_complex",
        vf,
        "-map",
        "[vout]",
    ]

    if source.has_audio:
        cmd += [
            "-map",
            "0:a?",
            "-af",
            "loudnorm=I=-14:TP=-1.5:LRA=11",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-b:a",
            "128k",
        ]

    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-r",
        "30",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(mp4_path),
    ]

    res = subprocess.run(cmd, cwd=str(out_dir), capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg render failed: {res.stderr.strip()[:600]}")

    size_mb = round(mp4_path.stat().st_size / (1024 * 1024), 2)
    return {
        "rendered_url": f"/api/projects/{source.project_id}/clips/{clip.id}/download/mp4",
        "srt_url": f"/api/projects/{source.project_id}/clips/{clip.id}/download/srt",
        "ass_url": f"/api/projects/{source.project_id}/clips/{clip.id}/download/ass",
        "rendered_size_mb": size_mb,
        "last_rendered_at": datetime.now(timezone.utc).isoformat(),
        "path": str(mp4_path),
    }
