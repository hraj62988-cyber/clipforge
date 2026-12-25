"""FastAPI backend for ClipForge AI Live Stream Clipper."""

from __future__ import annotations

import io
import json
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .analyzer import detect_highlights
from .captions import build_words_from_transcript, generate_ass, generate_srt, list_presets, parse_style_prompt
from .compliance import auto_fix_clip_compliance, evaluate_compliance
from .config import EXPORTS_DIR, PROJECTS_DIR, STATIC_DIR, UPLOADS_DIR, get_runtime_settings, update_env_values
from .copywriter import generate_viral_copy
from .ingest import generate_demo_stream, ingest_from_upload, ingest_from_url
from .models import (
    ClipSegment,
    ClipUpdateRequest,
    CopyRegenerateRequest,
    IngestUrlRequest,
    LayoutMode,
    ProjectState,
    PublishRequest,
    SettingsUpdateRequest,
    StylePromptRequest,
)
from .publisher import publish_to_instagram, publish_to_youtube
from .renderer import render_vertical_clip

app = FastAPI(title="ClipForge AI Stream Clipper", version="1.0.0")


def _project_json_path(project_id: str) -> Path:
    return PROJECTS_DIR / project_id / "project.json"


def _save_project(state: ProjectState) -> None:
    p = _project_json_path(state.source.project_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(state.model_dump_json(indent=2), encoding="utf-8")


def _load_project(project_id: str) -> ProjectState:
    p = _project_json_path(project_id)
    if not p.exists():
        raise HTTPException(status_code=404, detail="Project not found")
    return ProjectState.model_validate_json(p.read_text(encoding="utf-8"))


def _get_clip(state: ProjectState, clip_id: str) -> ClipSegment:
    for clip in state.clips:
        if clip.id == clip_id:
            return clip
    raise HTTPException(status_code=404, detail="Clip not found")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "settings": get_runtime_settings()}


@app.get("/api/presets")
def get_presets() -> dict:
    return {"presets": list_presets()}


@app.get("/api/settings")
def read_settings() -> dict:
    return get_runtime_settings()


@app.post("/api/settings")
def save_settings(payload: SettingsUpdateRequest) -> dict:
    update_env_values(payload.model_dump())
    return {"ok": True, "settings": get_runtime_settings()}


@app.get("/api/projects")
def list_projects() -> dict:
    items = []
    for p in sorted(PROJECTS_DIR.glob("*/project.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            st = ProjectState.model_validate_json(p.read_text(encoding="utf-8"))
            items.append(
                {
                    "project_id": st.source.project_id,
                    "title": st.source.title,
                    "streamer_name": st.source.streamer_name,
                    "platform": st.source.platform,
                    "source_type": st.source.source_type,
                    "duration": st.source.duration,
                    "clip_count": len(st.clips),
                    "created_at": st.source.created_at,
                }
            )
        except Exception:
            continue
    return {"projects": items}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> ProjectState:
    return _load_project(project_id)


@app.post("/api/ingest/demo")
async def ingest_demo() -> ProjectState:
    """Create or refresh a realistic FFmpeg demo live-stream project with AI-detected clips."""
    project_id = "demo_stream_01"
    existing_json = _project_json_path(project_id)
    source_mp4 = PROJECTS_DIR / project_id / "source.mp4"

    if existing_json.exists() and source_mp4.exists():
        return _load_project(project_id)

    source = generate_demo_stream(project_id)
    clips = await detect_highlights(source, clip_count=4, layout="split")
    settings = get_runtime_settings()
    state = ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"]))
    _save_project(state)
    return state


@app.post("/api/ingest/url")
async def ingest_url(req: IngestUrlRequest) -> ProjectState:
    """Download a live stream snippet or VOD from Twitch/YouTube/Kick via yt-dlp."""
    try:
        source = ingest_from_url(
            url=req.url.strip(),
            streamer_name=req.streamer_name,
            max_duration_sec=req.max_duration_sec,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Stream ingest failed: {exc}")

    clips = await detect_highlights(
        source,
        clip_count=req.clip_count,
        min_clip_sec=req.min_clip_sec,
        max_clip_sec=req.max_clip_sec,
        layout=req.layout,
    )
    settings = get_runtime_settings()
    state = ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"]))
    _save_project(state)
    return state


@app.post("/api/ingest/upload")
async def ingest_upload(
    file: UploadFile = File(...),
    streamer_name: Optional[str] = Form(default=None),
    title: Optional[str] = Form(default=None),
    clip_count: int = Form(default=4),
    layout: LayoutMode = Form(default="split"),
) -> ProjectState:
    """Upload a local video file (.mp4/.mkv/.mov/.webm) and detect highlights."""
    suffix = Path(file.filename or "upload.mp4").suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm", ".avi"}:
        raise HTTPException(status_code=400, detail="Supported formats: MP4, MOV, MKV, WEBM, AVI.")

    temp_path = UPLOADS_DIR / f"{uuid.uuid4().hex}{suffix}"
    with temp_path.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    try:
        source = ingest_from_upload(
            saved_path=temp_path,
            original_filename=file.filename or "stream.mp4",
            streamer_name=streamer_name,
            title=title,
        )
    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Failed to process uploaded video: {exc}")

    clips = await detect_highlights(source, clip_count=max(1, min(10, clip_count)), layout=layout)
    settings = get_runtime_settings()
    state = ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"]))
    _save_project(state)
    return state


def _range_file_response(file_path: Path, request: Request, content_type: str = "video/mp4") -> Response:
    """Serve video with proper HTTP Range support so browser scrubbing is instant."""
    file_size = file_path.stat().st_size
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(file_path, media_type=content_type)

    try:
        units, rng = range_header.split("=", 1)
        if units.strip().lower() != "bytes":
            raise ValueError("Invalid range unit")
        start_str, end_str = rng.split("-", 1)
        start = int(start_str) if start_str else 0
        end = int(end_str) if end_str else file_size - 1
        end = min(end, file_size - 1)
        if start >= file_size or start > end:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
    except Exception:
        return FileResponse(file_path, media_type=content_type)

    chunk_size = (end - start) + 1

    def iter_bytes():
        with file_path.open("rb") as f:
            f.seek(start)
            remaining = chunk_size
            while remaining > 0:
                data = f.read(min(65536, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_size),
    }
    return StreamingResponse(iter_bytes(), status_code=206, media_type=content_type, headers=headers)


@app.get("/api/projects/{project_id}/source")
def stream_source_video(project_id: str, request: Request) -> Response:
    state = _load_project(project_id)
    path = PROJECTS_DIR / project_id / state.source.filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Source video missing")
    return _range_file_response(path, request, "video/mp4")


@app.patch("/api/projects/{project_id}/clips/{clip_id}")
def update_clip(project_id: str, clip_id: str, payload: ClipUpdateRequest) -> ClipSegment:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)

    time_changed = False
    if payload.start is not None:
        clip.start = max(0.0, min(state.source.duration - 2.0, round(payload.start, 2)))
        time_changed = True
    if payload.end is not None:
        clip.end = max(clip.start + 2.0, min(state.source.duration, round(payload.end, 2)))
        time_changed = True
    if time_changed:
        clip.duration = round(clip.end - clip.start, 2)
        clip.rendered_url = None

    if payload.layout is not None:
        clip.layout = payload.layout
        clip.rendered_url = None

    if payload.transcript is not None:
        clip.transcript = payload.transcript
        if payload.words is None:
            clip.words = build_words_from_transcript(payload.transcript, clip.duration)
        clip.rendered_url = None

    if payload.words is not None:
        clip.words = payload.words
        clip.rendered_url = None

    if payload.style is not None:
        clip.style = payload.style
        clip.rendered_url = None

    if payload.copy_pack is not None:
        clip.copy_pack = payload.copy_pack

    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return clip


@app.post("/api/projects/{project_id}/clips/{clip_id}/apply-style-prompt")
def apply_style_prompt(project_id: str, clip_id: str, payload: StylePromptRequest) -> ClipSegment:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    clip.style = parse_style_prompt(payload.prompt, payload.preset_id)
    clip.rendered_url = None
    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return clip


@app.post("/api/projects/{project_id}/clips/{clip_id}/regenerate-copy")
async def regenerate_copy(project_id: str, clip_id: str, payload: CopyRegenerateRequest) -> ClipSegment:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    streamer = payload.streamer_name or state.source.streamer_name
    clip.copy_pack = await generate_viral_copy(
        streamer_name=streamer,
        category=clip.category,
        transcript=clip.transcript,
        source_title=state.source.title,
        tone=payload.tone,
        custom_angle=payload.custom_angle,
    )
    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return clip


@app.post("/api/projects/{project_id}/clips/{clip_id}/auto-fix")
def auto_fix(project_id: str, clip_id: str) -> ClipSegment:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    auto_fix_clip_compliance(clip, state.source)
    clip.rendered_url = None
    _save_project(state)
    return clip


@app.post("/api/projects/{project_id}/clips/{clip_id}/render")
def render_clip(project_id: str, clip_id: str) -> dict:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    try:
        result = render_vertical_clip(clip, state.source)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    clip.rendered_url = result["rendered_url"]
    clip.rendered_size_mb = result["rendered_size_mb"]
    clip.last_rendered_at = result["last_rendered_at"]
    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return {"clip": clip, "render": result}


@app.get("/api/projects/{project_id}/clips/{clip_id}/download/{fmt}")
def download_clip_asset(project_id: str, clip_id: str, fmt: str) -> Response:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    out_dir = EXPORTS_DIR / project_id

    if fmt == "mp4":
        path = out_dir / f"{clip_id}_9x16.mp4"
        if not path.exists():
            render_vertical_clip(clip, state.source)
        return FileResponse(path, media_type="video/mp4", filename=f"{clip_id}_shorts_reels.mp4")

    if fmt == "srt":
        srt = generate_srt(clip.words, clip.style)
        return PlainTextResponse(
            srt,
            headers={"Content-Disposition": f'attachment; filename="{clip_id}.srt"'},
        )

    if fmt == "ass":
        ass = generate_ass(clip.words, clip.style)
        return PlainTextResponse(
            ass,
            headers={"Content-Disposition": f'attachment; filename="{clip_id}.ass"'},
        )

    if fmt == "json":
        pack = {
            "source": {
                "title": state.source.title,
                "streamer_name": state.source.streamer_name,
                "platform": state.source.platform,
                "url": state.source.source_url,
            },
            "clip": {
                "id": clip.id,
                "title": clip.title,
                "category": clip.category,
                "start": clip.start,
                "end": clip.end,
                "duration": clip.duration,
                "layout": clip.layout,
                "virality_score": clip.virality_score,
            },
            "copy_pack": clip.copy_pack.model_dump(),
            "style": clip.style.model_dump(),
            "compliance": clip.compliance.model_dump() if clip.compliance else None,
        }
        return JSONResponse(
            pack,
            headers={"Content-Disposition": f'attachment; filename="{clip_id}_metadata.json"'},
        )

    raise HTTPException(status_code=400, detail="Unsupported format. Use mp4, srt, ass, or json.")


@app.post("/api/projects/{project_id}/clips/{clip_id}/publish")
async def publish_clip(project_id: str, clip_id: str, payload: PublishRequest) -> dict:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    mp4_path = EXPORTS_DIR / project_id / f"{clip_id}_9x16.mp4"

    if payload.platform == "youtube":
        return await publish_to_youtube(mp4_path, clip, privacy=payload.privacy)
    return await publish_to_instagram(clip, public_video_url=payload.public_video_url)


@app.get("/api/projects/{project_id}/export-all")
def export_all_bundle(project_id: str) -> Response:
    """Create a downloadable ZIP containing rendered MP4s (rendering if needed), SRTs, and metadata."""
    state = _load_project(project_id)
    buf = io.BytesIO()
    out_dir = EXPORTS_DIR / project_id
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, clip in enumerate(state.clips, start=1):
            mp4_path = out_dir / f"{clip.id}_9x16.mp4"
            if not mp4_path.exists():
                render_vertical_clip(clip, state.source)
            prefix = f"{idx:02d}_{clip.id}"
            zf.write(mp4_path, f"{prefix}/{prefix}_9x16.mp4")
            zf.writestr(f"{prefix}/{prefix}.srt", generate_srt(clip.words, clip.style))
            zf.writestr(f"{prefix}/{prefix}.ass", generate_ass(clip.words, clip.style))
            zf.writestr(
                f"{prefix}/{prefix}_copy_and_compliance.json",
                json.dumps(
                    {
                        "youtube_title": clip.copy_pack.youtube_title,
                        "youtube_description": clip.copy_pack.youtube_description,
                        "youtube_tags": clip.copy_pack.youtube_tags,
                        "instagram_caption": clip.copy_pack.instagram_caption,
                        "compliance": clip.compliance.model_dump() if clip.compliance else None,
                    },
                    indent=2,
                ),
            )
    buf.seek(0)
    return Response(
        buf.read(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="clipforge_{project_id}_pack.zip"'},
    )


# Serve static frontend UI
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
