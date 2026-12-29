"""Real FFmpeg 9:16 vertical renderer with 3s front hook, bouncing watermark, layouts & ASS subtitles."""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .captions import generate_ass, generate_srt
from .config import EXPORTS_DIR, PROJECTS_DIR
from .models import ClipSegment, SourceMetadata


def _escape_ass_path(path: Path) -> str:
    """Escape path for FFmpeg libass filter on Linux."""
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _find_bold_font_arg() -> str:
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


def _hex_to_ffmpeg_color(hex_color: str, alpha: float = 1.0) -> str:
    cleaned = (hex_color or "#FFFFFF").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        cleaned = "FFFFFF"
    a = max(0.05, min(1.0, float(alpha)))
    return f"0x{cleaned.upper()}@{a:.2f}"


def _wrap_hook_banner(text: str, width: int = 24, max_lines: int = 2) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return ""
    lines = textwrap.wrap(cleaned, width=width)[:max_lines]
    if len(lines) == max_lines and len(cleaned) > len(" ".join(lines)):
        lines[-1] = lines[-1][: max(1, width - 1)].rstrip() + "…"
    return "\n".join(lines).upper()


def _layout_filter_chain(
    layout: str,
    in_label: str,
    out_label: str,
    uid: str,
    cam_crop: Optional[object] = None,
) -> str:
    """Build unique-label 16:9 -> 9:16 (1080x1920) FFmpeg layout graph."""
    if layout == "split":
        cam = f"cam_{uid}"
        game = f"game_{uid}"
        top = f"top_{uid}"
        bot = f"bot_{uid}"
        cx = float(getattr(cam_crop, "x", 0.64) if cam_crop is not None else 0.64)
        cy = float(getattr(cam_crop, "y", 0.0) if cam_crop is not None else 0.0)
        cw = float(getattr(cam_crop, "w", 0.36) if cam_crop is not None else 0.36)
        ch = float(getattr(cam_crop, "h", 0.40) if cam_crop is not None else 0.40)
        cw = max(0.10, min(1.0, cw))
        ch = max(0.10, min(1.0, ch))
        cx = max(0.0, min(1.0 - cw, cx))
        cy = max(0.0, min(1.0 - ch, cy))
        # Upper 30% (1080x576) streamer camera POV | Lower 70% (1080x1344) gameplay POV
        return (
            f"[{in_label}]split=2[{cam}][{game}];"
            f"[{cam}]crop=iw*{cw:.4f}:ih*{ch:.4f}:iw*{cx:.4f}:ih*{cy:.4f},"
            f"scale=1080:576:force_original_aspect_ratio=increase,crop=1080:576[{top}];"
            f"[{game}]crop=min(iw\\,ih*0.8036):ih:(iw-min(iw\\,ih*0.8036))/2:0,"
            f"scale=1080:1344:force_original_aspect_ratio=increase,crop=1080:1344[{bot}];"
            f"[{top}][{bot}]vstack=inputs=2,"
            f"drawbox=x=0:y=572:w=1080:h=8:color=#0f172a@0.95:t=fill[{out_label}]"
        )
    if layout == "blur":
        bg = f"bg_{uid}"
        fg = f"fg_{uid}"
        bgb = f"bgb_{uid}"
        fgs = f"fgs_{uid}"
        return (
            f"[{in_label}]split=2[{bg}][{fg}];"
            f"[{bg}]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:6,eq=brightness=-0.12[{bgb}];"
            f"[{fg}]scale=1080:-2[{fgs}];"
            f"[{bgb}][{fgs}]overlay=(W-w)/2:(H-h)/2-90[{out_label}]"
        )
    return (
        f"[{in_label}]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920[{out_label}]"
    )


def _resolve_watermark_text(clip: ClipSegment) -> str:
    txt = (clip.watermark.text if clip.watermark else "") or os.getenv("WATERMARK_CHANNEL_NAME", "")
    return txt.strip()[:48]


def _build_bouncing_watermark_filter(
    wm_filename: str,
    font_arg: str,
    color_hex: str,
    opacity: float,
    font_size: int,
    speed: float,
) -> str:
    """Create a smooth DVD-style triangle-wave bouncing drawtext filter across 1080x1920."""
    spd = max(0.2, min(4.0, float(speed)))
    vx = max(25, round(145 * spd))
    vy = max(20, round(98 * spd))
    fc = _hex_to_ffmpeg_color(color_hex, opacity)
    sc = f"black@{min(0.9, opacity):.2f}"
    bg = f"black@{max(0.10, opacity * 0.35):.2f}"
    # Lowercase w, h, tw, th are the documented FFmpeg drawtext variables; commas inside mod() are escaped.
    x_expr = f"abs(mod(t*{vx}+40\\,2*(w-tw-24))-(w-tw-24))+12"
    y_expr = f"abs(mod(t*{vy}+160\\,2*(h-th-24))-(h-th-24))+12"
    return (
        f"drawtext={font_arg}textfile='{wm_filename}':reload=0:"
        f"fontsize={int(max(18, min(84, font_size)))}:fontcolor={fc}:"
        f"shadowcolor={sc}:shadowx=2:shadowy=2:"
        f"box=1:boxcolor={bg}:boxborderw=8:"
        f"x='{x_expr}':y='{y_expr}'"
    )


def build_render_command(
    clip: ClipSegment,
    source: SourceMetadata,
    source_path: Path,
    mp4_path: Path,
    ass_filename: str,
    hook_txt_filename: Optional[str] = None,
    wm_txt_filename: Optional[str] = None,
    font_arg: Optional[str] = None,
) -> tuple[list[str], dict]:
    """Construct the FFmpeg command and summary metadata (separated for easy testing)."""
    f_arg = _find_bold_font_arg() if font_arg is None else font_arg
    clip_dur = max(1.0, round(clip.end - clip.start, 2))

    use_hook = bool(clip.hook and clip.hook.enabled and clip_dur >= 4.0)
    hook_dur = 0.0
    hook_abs_start = clip.start
    if use_hook:
        hook_dur = round(min(max(1.0, float(clip.hook.duration)), clip_dur * 0.5), 2)
        hook_abs_start = round(
            max(clip.start, min(clip.end - hook_dur, clip.start + float(clip.hook.start_offset))),
            2,
        )

    wm_text = _resolve_watermark_text(clip)
    use_wm = bool(clip.watermark and clip.watermark.enabled and wm_text and wm_txt_filename)

    filter_parts: list[str] = []
    cmd: list[str] = ["ffmpeg", "-y", "-v", "error"]

    if use_hook:
        # Input 0: 3s engaging hook teaser | Input 1: full clip
        cmd += [
            "-ss", f"{hook_abs_start:.2f}", "-t", f"{hook_dur:.2f}", "-i", str(source_path),
            "-ss", f"{clip.start:.2f}", "-t", f"{clip_dur:.2f}", "-i", str(source_path),
        ]
        filter_parts.append(_layout_filter_chain(clip.layout, "0:v", "hv0", "h", cam_crop=clip.cam_crop))
        filter_parts.append(_layout_filter_chain(clip.layout, "1:v", "mv0", "m", cam_crop=clip.cam_crop))

        # Hook teaser overlay banner + quick white flash fade-out at transition seam
        hook_fx: list[str] = ["fps=30", "setsar=1"]
        if hook_txt_filename:
            hook_fx.append(
                f"drawtext={f_arg}textfile='{hook_txt_filename}':reload=0:"
                f"fontsize=48:fontcolor=0xFACC15:line_spacing=8:"
                f"shadowcolor=black@0.85:shadowx=3:shadowy=3:"
                f"box=1:boxcolor=black@0.72:boxborderw=20:"
                f"x=(w-text_w)/2:y=250"
            )
        if clip.hook.flash_transition:
            fade_dur = min(0.20, hook_dur * 0.15)
            hook_fx.append(f"fade=t=out:st={max(0.05, hook_dur - fade_dur):.2f}:d={fade_dur:.2f}:color=white")
        filter_parts.append(f"[hv0]{','.join(hook_fx)}[hv]")

        # Main clip: burned ASS captions + quick white flash fade-in from hook seam
        main_fx: list[str] = ["fps=30", "setsar=1", f"ass='{ass_filename}'"]
        if clip.hook.flash_transition:
            main_fx.append("fade=t=in:st=0:d=0.14:color=white")
        filter_parts.append(f"[mv0]{','.join(main_fx)}[mv]")

        if source.has_audio:
            filter_parts.append("[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[ha]")
            filter_parts.append("[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[ma]")
            filter_parts.append("[hv][ha][mv][ma]concat=n=2:v=1:a=1[cv][ca]")
            filter_parts.append("[ca]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
        else:
            filter_parts.append("[hv][mv]concat=n=2:v=1:a=0[cv]")
    else:
        cmd += ["-ss", f"{clip.start:.2f}", "-t", f"{clip_dur:.2f}", "-i", str(source_path)]
        filter_parts.append(_layout_filter_chain(clip.layout, "0:v", "mv0", "m", cam_crop=clip.cam_crop))
        filter_parts.append(f"[mv0]fps=30,setsar=1,ass='{ass_filename}'[cv]")
        if source.has_audio:
            filter_parts.append("[0:a]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")

    # Apply bouncing channel name watermark across the entire rendered video (hook + main clip)
    if use_wm:
        wm_filter = _build_bouncing_watermark_filter(
            wm_filename=wm_txt_filename,  # type: ignore[arg-type]
            font_arg=f_arg,
            color_hex=clip.watermark.color,
            opacity=clip.watermark.opacity,
            font_size=clip.watermark.font_size,
            speed=clip.watermark.speed,
        )
        filter_parts.append(f"[cv]{wm_filter}[vout]")
    else:
        filter_parts.append("[cv]null[vout]")

    cmd += ["-filter_complex", ";".join(filter_parts), "-map", "[vout]"]
    if source.has_audio:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-ar", "48000", "-b:a", "128k"]

    cmd += [
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-maxrate", "5500k",
        "-bufsize", "11000k",
        "-r", "30",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(mp4_path),
    ]

    meta = {
        "hook_applied": use_hook,
        "hook_duration": hook_dur,
        "hook_abs_start": hook_abs_start,
        "watermark_applied": use_wm,
        "watermark_text": wm_text if use_wm else "",
        "output_duration": round(clip_dur + hook_dur, 2),
    }
    return cmd, meta


def render_vertical_clip(clip: ClipSegment, source: SourceMetadata) -> dict:
    """Cut clip, optionally prepend 3s hook teaser, burn captions + bouncing watermark, export 1080x1920 MP4."""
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

    # Write Unicode-safe UTF-8 text files for FFmpeg drawtext (relative filenames avoid Windows escaping bugs)
    hook_txt_filename: Optional[str] = None
    hook_banner_raw = (clip.hook.label or clip.copy_pack.hook_text or "").strip() if clip.hook else ""
    if clip.hook and clip.hook.enabled and hook_banner_raw:
        wrapped = _wrap_hook_banner(hook_banner_raw, width=24, max_lines=2)
        if wrapped:
            hook_txt_filename = f"{clip.id}_hook.txt"
            (out_dir / hook_txt_filename).write_text(wrapped, encoding="utf-8")

    wm_txt_filename: Optional[str] = None
    wm_text = _resolve_watermark_text(clip)
    if clip.watermark and clip.watermark.enabled and wm_text:
        wm_txt_filename = f"{clip.id}_wm.txt"
        (out_dir / wm_txt_filename).write_text(wm_text, encoding="utf-8")

    cmd, meta = build_render_command(
        clip=clip,
        source=source,
        source_path=source_path,
        mp4_path=mp4_path,
        ass_filename=f"{clip.id}.ass",
        hook_txt_filename=hook_txt_filename,
        wm_txt_filename=wm_txt_filename,
    )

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
        **meta,
    }
