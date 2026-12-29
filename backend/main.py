"""FastAPI backend for ClipForge AI Live Stream Clipper."""

from __future__ import annotations

import asyncio
import html
import io
import json
import os
import shutil
import threading
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .analyzer import detect_highlights, find_best_hook_window
from .captions import (
    build_words_from_transcript,
    generate_ass,
    generate_srt,
    list_presets,
    normalize_word_timings,
    parse_style_prompt,
)
from .compliance import auto_fix_clip_compliance, evaluate_compliance
from .config import (
    EXPORTS_DIR,
    PROJECTS_DIR,
    PROJECTS_INDEX_PATH,
    STATIC_DIR,
    UPLOADS_DIR,
    VIDEOS_DIR,
    get_runtime_settings,
    update_env_values,
)
from .storage import (
    delete_project_files,
    list_all_projects,
    recover_orphaned_projects,
    save_project_atomic,
)
from .copywriter import generate_viral_copy
from .ingest import (
    download_platform_subtitles,
    generate_demo_stream,
    ingest_from_upload,
    ingest_from_url,
    is_aria2_available,
    parse_subtitle_file_to_words,
    slice_subtitle_words,
)
from .models import (
    CamCropConfig,
    ClipSegment,
    ClipUpdateRequest,
    CopyRegenerateRequest,
    HookConfig,
    IngestUrlRequest,
    LayoutMode,
    ProjectState,
    PublishRequest,
    ScheduleCreateRequest,
    SettingsUpdateRequest,
    StylePromptRequest,
    TranscribeRequest,
    WatermarkConfig,
)
from .browser_connector import (
    disconnect_browser_session,
    get_browser_connector_status,
    install_playwright_runtime,
    start_browser_connect,
)
from .publisher import (
    build_youtube_oauth_url,
    exchange_youtube_oauth_code,
    fetch_connected_accounts,
    publish_to_instagram,
    publish_to_youtube,
)
from .renderer import render_vertical_clip
from .scheduler import cancel_post, enqueue_posts, execute_post, list_posts, start_scheduler, stop_scheduler
from .transcriber import (
    get_default_model,
    get_whisper_status,
    install_whisper_runtime,
    prepare_whisper_model,
    transcribe_clip,
)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(title="ClipForge AI Stream Clipper", version="1.1.0", lifespan=_lifespan)


def _project_json_path(project_id: str) -> Path:
    return PROJECTS_DIR / project_id / "project.json"


def _save_project(state: ProjectState) -> None:
    save_project_atomic(state)


def _load_project(project_id: str) -> ProjectState:
    pid = _safe_project_id(project_id)
    p = _project_json_path(pid)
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


def _safe_project_id(project_id: str) -> str:
    cleaned = (project_id or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise HTTPException(status_code=400, detail="Invalid project_id")
    return cleaned


@app.get("/api/projects")
def list_projects() -> dict:
    items = list_all_projects(auto_recover=True)
    return {
        "projects": items,
        "storage_dir": str(PROJECTS_DIR),
        "videos_dir": str(VIDEOS_DIR),
        "index_file": str(PROJECTS_INDEX_PATH),
    }


@app.post("/api/projects/recover")
def recover_projects() -> dict:
    recovered = recover_orphaned_projects()
    items = list_all_projects(auto_recover=False)
    return {
        "recovered": recovered,
        "projects": items,
        "videos_dir": str(VIDEOS_DIR),
        "index_file": str(PROJECTS_INDEX_PATH),
    }


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> ProjectState:
    return _load_project(_safe_project_id(project_id))


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str) -> dict:
    pid = _safe_project_id(project_id)
    if not delete_project_files(pid):
        raise HTTPException(status_code=404, detail="Project not found")
    return {"ok": True, "project_id": pid}


@app.post("/api/ingest/demo")
async def ingest_demo() -> ProjectState:
    """Create or refresh a realistic FFmpeg demo live-stream project with AI-detected clips."""
    project_id = "demo_stream_01"
    existing_json = _project_json_path(project_id)
    source_mp4 = PROJECTS_DIR / project_id / "source.mp4"

    if existing_json.exists() and source_mp4.exists():
        try:
            return _load_project(project_id)
        except Exception:
            pass

    source = generate_demo_stream(project_id)
    clips = await detect_highlights(source, clip_count=None, layout="split")
    settings = get_runtime_settings()
    state = ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"]))
    _save_project(state)
    return state


_INGEST_JOBS: dict[str, dict] = {}
_INGEST_JOBS_LOCK = threading.Lock()


def _update_ingest_job(job_id: str, **fields) -> None:
    with _INGEST_JOBS_LOCK:
        job = _INGEST_JOBS.get(job_id)
        if job is not None:
            job.update(fields)


def _prune_ingest_jobs(max_keep: int = 25) -> None:
    with _INGEST_JOBS_LOCK:
        if len(_INGEST_JOBS) <= max_keep:
            return
        keys = list(_INGEST_JOBS.keys())[:-max_keep]
        for k in keys:
            if _INGEST_JOBS.get(k, {}).get("status") in ("done", "error"):
                _INGEST_JOBS.pop(k, None)


def _run_ingest_job(job_id: str, req: IngestUrlRequest) -> None:
    try:
        url = req.url.strip()
        project_id = uuid.uuid4().hex[:10]
        proj_dir = PROJECTS_DIR / project_id
        proj_dir.mkdir(parents=True, exist_ok=True)
        whisper_model = (req.whisper_model or get_default_model()).strip().lower()

        def _recalc_combined_percent() -> None:
            with _INGEST_JOBS_LOCK:
                job = _INGEST_JOBS.get(job_id)
                if job is None:
                    return
                phase = job.get("phase")
                if phase in ("done", "error", "analyzing", "captioning"):
                    return
                v_pct = float(job.get("video_percent") or 0.0)
                if not req.auto_caption:
                    combined = v_pct * 0.94
                else:
                    w_pct = float(job.get("whisper_percent") or 0.0)
                    if req.prefer_subtitles:
                        s_pct = float(job.get("subs_percent") or 0.0)
                        combined = (v_pct * 0.60) + (w_pct * 0.28) + (s_pct * 0.06)
                    else:
                        combined = (v_pct * 0.64) + (w_pct * 0.30)
                prev = float(job.get("percent") or 0.0)
                job["percent"] = round(max(prev, min(94.0, combined)), 1)

        def _on_progress(data: dict) -> None:
            payload = dict(data)
            if "percent" in payload:
                payload["video_percent"] = float(payload.pop("percent") or 0.0)
            _update_ingest_job(job_id, **payload)
            _recalc_combined_percent()

        # Parallel Thread B: install faster-whisper (if needed) + download/warm model
        whisper_result: dict[str, object] = {"ok": False, "detail": ""}
        whisper_thread: Optional[threading.Thread] = None
        if req.auto_caption:
            _update_ingest_job(
                job_id,
                whisper_phase="starting",
                whisper_model=whisper_model,
                whisper_percent=1.0,
                whisper_message=f"Preparing Whisper '{whisper_model}' in parallel...",
            )

            def _whisper_worker() -> None:
                def _w_prog(phase: str, msg: str) -> None:
                    _update_ingest_job(
                        job_id,
                        whisper_phase=phase,
                        whisper_message=msg,
                    )

                def _w_pct(pct: float, dl_mb: float, tot_mb: float) -> None:
                    _update_ingest_job(
                        job_id,
                        whisper_percent=pct,
                        whisper_downloaded_mb=dl_mb,
                        whisper_total_mb=tot_mb,
                    )
                    _recalc_combined_percent()

                ok, detail = prepare_whisper_model(
                    model_size=whisper_model,
                    progress_callback=_w_prog,
                    percent_callback=_w_pct,
                )
                whisper_result["ok"] = ok
                whisper_result["detail"] = detail
                _update_ingest_job(job_id, whisper_percent=100.0)
                _recalc_combined_percent()

            whisper_thread = threading.Thread(target=_whisper_worker, daemon=True)
            whisper_thread.start()

        # Parallel Thread C: grab lightweight platform subtitles (VTT/SRT, ~0 MB)
        subs_result: dict[str, object] = {"path": None}
        subs_thread: Optional[threading.Thread] = None
        if req.auto_caption and req.prefer_subtitles:
            _update_ingest_job(
                job_id,
                subs_status="downloading",
                subs_percent=10.0,
                subs_message="Checking platform subtitles in parallel...",
            )

            def _subs_worker() -> None:
                sub_path = download_platform_subtitles(url, proj_dir)
                subs_result["path"] = sub_path
                if sub_path:
                    _update_ingest_job(
                        job_id,
                        subs_status="found",
                        subs_percent=100.0,
                        subs_message=f"Subtitles ready ({sub_path.name})",
                    )
                else:
                    _update_ingest_job(
                        job_id,
                        subs_status="none",
                        subs_percent=100.0,
                        subs_message=f"No subtitles found — will use Whisper '{whisper_model}'",
                    )
                _recalc_combined_percent()

            subs_thread = threading.Thread(target=_subs_worker, daemon=True)
            subs_thread.start()

        # Main thread: turbo >720p video download runs concurrently with Whisper & subtitles
        source = ingest_from_url(
            url=url,
            streamer_name=req.streamer_name,
            max_duration_sec=req.max_duration_sec,
            quality_mode=req.quality_mode,
            progress_callback=_on_progress,
            project_id=project_id,
        )
        _update_ingest_job(job_id, video_percent=100.0)
        _recalc_combined_percent()

        # Immediately persist downloaded video so it is never lost if analysis is interrupted
        settings = get_runtime_settings()
        _save_project(ProjectState(source=source, clips=[], ai_mode=str(settings["ai_provider"])))

        _update_ingest_job(
            job_id,
            phase="analyzing",
            percent=94.0,
            message=f"Downloaded {source.width}×{source.height} — detecting top highlights...",
        )
        clips = asyncio.run(
            detect_highlights(
                source,
                clip_count=req.clip_count,
                min_clip_sec=req.min_clip_sec,
                max_clip_sec=req.max_clip_sec,
                layout=req.layout,
                auto_transcribe=False,
            )
        )

        # Save clips right away before captioning
        state = ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"]))
        _save_project(state)

        sub_captioned = 0
        whisper_captioned = 0
        caption_note = ""

        if req.auto_caption and clips:
            clips_needing_whisper: list[ClipSegment] = []

            # Step 1: Use instant platform subtitles first (~0 MB) when available
            if subs_thread is not None:
                subs_thread.join(timeout=20.0)
            sub_path = subs_result.get("path")
            if isinstance(sub_path, Path) and sub_path.exists():
                try:
                    all_words = parse_subtitle_file_to_words(sub_path)
                except Exception:
                    all_words = []
                if all_words:
                    for clip in clips:
                        txt, clip_words = slice_subtitle_words(all_words, clip.start, clip.end)
                        if clip_words and txt:
                            clip.transcript = txt
                            clip.words = clip_words
                            clip.caption_source = "subtitles"
                            clip.rendered_url = None
                            clip.compliance = evaluate_compliance(clip, source)
                            sub_captioned += 1
                        else:
                            clips_needing_whisper.append(clip)
                else:
                    clips_needing_whisper = list(clips)
            else:
                clips_needing_whisper = list(clips)

            # Step 2: Run Whisper on any clips without platform subtitles (model already prepared in parallel!)
            if clips_needing_whisper and whisper_thread is not None:
                if whisper_thread.is_alive():
                    _update_ingest_job(
                        job_id,
                        phase="captioning",
                        percent=96.0,
                        message=f"Finishing parallel Whisper '{whisper_model}' setup...",
                    )
                    whisper_thread.join()

                if whisper_result.get("ok") and source.has_audio:
                    total_w = len(clips_needing_whisper)
                    for idx, clip in enumerate(clips_needing_whisper, start=1):
                        _update_ingest_job(
                            job_id,
                            phase="captioning",
                            percent=round(96.0 + (idx / max(1, total_w)) * 3.5, 1),
                            whisper_phase="transcribing",
                            whisper_message=f"Whisper '{whisper_model}' captioning clip {idx}/{total_w}...",
                            message=f"Captioning clip {idx}/{total_w} with Whisper ({whisper_model})...",
                        )
                        try:
                            transcribe_clip(clip, source, model_size=whisper_model, language="auto")
                            clip.compliance = evaluate_compliance(clip, source)
                            whisper_captioned += 1
                            _save_project(ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"])))
                        except Exception as w_exc:
                            _update_ingest_job(
                                job_id,
                                whisper_message=f"Clip {idx}/{total_w} caption skipped: {str(w_exc)[:120]}",
                            )
                    _update_ingest_job(
                        job_id,
                        whisper_phase="done",
                        whisper_message=f"Whisper ({whisper_model}) captioned {whisper_captioned}/{total_w} clips",
                    )
                elif not whisper_result.get("ok"):
                    _update_ingest_job(
                        job_id,
                        whisper_phase="error",
                        whisper_message=str(whisper_result.get("detail") or "Whisper unavailable"),
                    )

            state = ProjectState(source=source, clips=clips, ai_mode=str(settings["ai_provider"]))
            _save_project(state)

            parts = []
            if sub_captioned:
                parts.append(f"{sub_captioned} from subtitles")
            if whisper_captioned:
                parts.append(f"{whisper_captioned} from Whisper {whisper_model}")
            if parts:
                caption_note = f" · Captions: {', '.join(parts)}"

        _update_ingest_job(
            job_id,
            status="done",
            phase="done",
            percent=100.0,
            resolution=f"{source.width}×{source.height}",
            captioned_subtitles=sub_captioned,
            captioned_whisper=whisper_captioned,
            message=f"Ready! {source.width}×{source.height} auto-cut into {len(clips)} highlights{caption_note}.",
            project=state.model_dump(),
        )
    except Exception as exc:
        _update_ingest_job(
            job_id,
            status="error",
            phase="error",
            error=f"Stream ingest failed: {exc}",
            message=f"Stream ingest failed: {exc}",
        )


@app.post("/api/ingest/url/start")
def start_ingest_url(req: IngestUrlRequest) -> dict:
    """Start a turbo >720p URL download in parallel with subtitles + Whisper setup."""
    _prune_ingest_jobs()
    job_id = uuid.uuid4().hex[:12]
    engine = "aria2c 16×" if is_aria2_available() else "yt-dlp 16× chunked"
    whisper_model = (req.whisper_model or get_default_model()).strip().lower()
    with _INGEST_JOBS_LOCK:
        _INGEST_JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "phase": "resolving",
            "engine": engine,
            "percent": 1.0,
            "video_percent": 0.0,
            "speed_bytes_per_sec": 0.0,
            "speed_mb_s": 0.0,
            "speed_mbps": 0.0,
            "downloaded_mb": 0.0,
            "total_mb": 0.0,
            "eta_sec": None,
            "resolution": None,
            "message": f"Starting turbo download ({engine})...",
            "whisper_phase": "starting" if req.auto_caption else "disabled",
            "whisper_model": whisper_model,
            "whisper_percent": 0.0 if req.auto_caption else 100.0,
            "whisper_downloaded_mb": 0.0,
            "whisper_total_mb": 0.0,
            "whisper_message": (
                f"Preparing Whisper '{whisper_model}' in parallel..."
                if req.auto_caption
                else "Auto-caption disabled"
            ),
            "subs_status": "downloading" if (req.auto_caption and req.prefer_subtitles) else "skipped",
            "subs_percent": 0.0 if (req.auto_caption and req.prefer_subtitles) else 100.0,
            "subs_message": (
                "Checking platform subtitles in parallel..."
                if (req.auto_caption and req.prefer_subtitles)
                else ""
            ),
            "captioned_subtitles": 0,
            "captioned_whisper": 0,
            "error": None,
            "project": None,
        }
    t = threading.Thread(target=_run_ingest_job, args=(job_id, req), daemon=True)
    t.start()
    return {"job_id": job_id, "engine": engine, "whisper_model": whisper_model}


@app.get("/api/ingest/jobs/{job_id}")
def get_ingest_job(job_id: str) -> dict:
    """Poll live download speed, progress %, and completion state for a background ingest job."""
    with _INGEST_JOBS_LOCK:
        job = _INGEST_JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Ingest job not found")
        return dict(job)


@app.post("/api/ingest/url")
async def ingest_url(req: IngestUrlRequest) -> ProjectState:
    """Download a live stream snippet or VOD (>720p preferred) from Twitch/YouTube/Kick via yt-dlp."""
    try:
        source = ingest_from_url(
            url=req.url.strip(),
            streamer_name=req.streamer_name,
            max_duration_sec=req.max_duration_sec,
            quality_mode=req.quality_mode,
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
    clip_count: Optional[int] = Form(default=None),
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

    resolved_count = None if clip_count is None else max(1, min(60, clip_count))
    clips = await detect_highlights(source, clip_count=resolved_count, layout=layout)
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

    if payload.cam_crop is not None:
        clip.cam_crop = payload.cam_crop
        clip.rendered_url = None

    if payload.transcript is not None:
        clip.transcript = payload.transcript
        if payload.words is None:
            clip.words = build_words_from_transcript(payload.transcript, clip.duration)
        clip.rendered_url = None

    if payload.words is not None:
        clip.words = normalize_word_timings(payload.words, max_duration=clip.duration)
        clip.rendered_url = None

    if payload.style is not None:
        clip.style = payload.style
        clip.rendered_url = None

    if payload.copy_pack is not None:
        clip.copy_pack = payload.copy_pack

    if payload.hook is not None:
        clip.hook = payload.hook
        clip.rendered_url = None

    if payload.watermark is not None:
        clip.watermark = payload.watermark
        clip.rendered_url = None

    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return clip


@app.post("/api/projects/{project_id}/clips/{clip_id}/auto-hook")
def auto_pick_hook(project_id: str, clip_id: str) -> ClipSegment:
    """Re-scan the clip waveform and snap the 3s front hook to the most engaging peak."""
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    offset, dur = find_best_hook_window(
        state.source.waveform, state.source.duration, clip.start, clip.end, clip.hook.duration or 3.0
    )
    clip.hook.enabled = True
    clip.hook.start_offset = offset
    clip.hook.duration = dur
    if not clip.hook.label:
        clip.hook.label = clip.copy_pack.hook_text[:52]
    clip.rendered_url = None
    _save_project(state)
    return clip


@app.post("/api/projects/{project_id}/apply-hook-all")
def apply_hook_all(project_id: str, payload: HookConfig) -> ProjectState:
    """Apply hook toggle/duration/transition settings across all clips in the project."""
    state = _load_project(project_id)
    for clip in state.clips:
        clip.hook.enabled = payload.enabled
        clip.hook.duration = payload.duration
        clip.hook.flash_transition = payload.flash_transition
        clip.rendered_url = None
    _save_project(state)
    return state


@app.post("/api/projects/{project_id}/apply-watermark-all")
def apply_watermark_all(project_id: str, payload: WatermarkConfig) -> ProjectState:
    """Apply bouncing channel watermark settings across all clips in the project."""
    state = _load_project(project_id)
    for clip in state.clips:
        clip.watermark = payload.model_copy(deep=True)
        clip.rendered_url = None
    _save_project(state)
    return state


@app.post("/api/projects/{project_id}/apply-cam-crop-all")
def apply_cam_crop_all(project_id: str, payload: CamCropConfig) -> ProjectState:
    """Apply Split Cam streamer facecam crop position across all clips in the project."""
    state = _load_project(project_id)
    for clip in state.clips:
        clip.cam_crop = payload.model_copy(deep=True)
        clip.rendered_url = None
    _save_project(state)
    return state


@app.post("/api/projects/{project_id}/clips/{clip_id}/apply-style-prompt")
def apply_style_prompt(project_id: str, clip_id: str, payload: StylePromptRequest) -> ClipSegment:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    clip.style = parse_style_prompt(payload.prompt, payload.preset_id)
    clip.rendered_url = None
    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return clip


@app.get("/api/captions/whisper/status")
def whisper_status() -> dict:
    """Check whether free local Whisper (faster-whisper) is installed and ready."""
    return get_whisper_status()


@app.post("/api/captions/whisper/install")
async def whisper_install() -> dict:
    """One-click install of free local faster-whisper into the current Python environment."""
    return await asyncio.to_thread(install_whisper_runtime)


@app.post("/api/projects/{project_id}/clips/{clip_id}/transcribe")
async def transcribe_single_clip(
    project_id: str,
    clip_id: str,
    payload: Optional[TranscribeRequest] = None,
) -> dict:
    """Listen to a single clip's audio with local Whisper and generate non-overlapping captions."""
    state = _load_project(_safe_project_id(project_id))
    clip = _get_clip(state, clip_id)
    req = payload or TranscribeRequest()
    try:
        meta = await asyncio.to_thread(
            transcribe_clip,
            clip,
            state.source,
            req.model_size,
            req.language,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Whisper transcription failed: {exc}")

    clip.compliance = evaluate_compliance(clip, state.source)
    _save_project(state)
    return {"clip": clip, "meta": meta}


@app.post("/api/projects/{project_id}/transcribe-all")
async def transcribe_all_clips(
    project_id: str,
    payload: Optional[TranscribeRequest] = None,
) -> dict:
    """Auto-caption every clip in the project using local Whisper (non-overlapping timings)."""
    state = _load_project(_safe_project_id(project_id))
    req = payload or TranscribeRequest()

    results: list[dict] = []
    errors: list[str] = []
    for clip in state.clips:
        try:
            meta = await asyncio.to_thread(
                transcribe_clip,
                clip,
                state.source,
                req.model_size,
                req.language,
            )
            clip.compliance = evaluate_compliance(clip, state.source)
            results.append({"clip_id": clip.id, **meta})
        except RuntimeError as exc:
            # If Whisper itself isn't installed, abort immediately with a helpful 400
            if "not installed" in str(exc).lower():
                raise HTTPException(status_code=400, detail=str(exc))
            errors.append(f"{clip.id}: {exc}")
        except Exception as exc:
            errors.append(f"{clip.id}: {exc}")

    _save_project(state)
    return {
        "project": state,
        "transcribed_count": len(results),
        "total_clips": len(state.clips),
        "results": results,
        "errors": errors,
    }



@app.post("/api/projects/{project_id}/clips/{clip_id}/regenerate-copy")
async def regenerate_copy(project_id: str, clip_id: str, payload: CopyRegenerateRequest) -> ClipSegment:
    state = _load_project(project_id)
    clip = _get_clip(state, clip_id)
    streamer = payload.streamer_name or state.source.streamer_name
    target_lang = payload.language or state.source.detected_language
    clip.copy_pack = await generate_viral_copy(
        streamer_name=streamer,
        category=clip.category,
        transcript=clip.transcript,
        source_title=state.source.title,
        tone=payload.tone,
        custom_angle=payload.custom_angle,
        language=target_lang,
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
            try:
                result = render_vertical_clip(clip, state.source)
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Failed to render clip: {exc}")
            clip.rendered_url = result["rendered_url"]
            clip.rendered_size_mb = result["rendered_size_mb"]
            clip.last_rendered_at = result["last_rendered_at"]
            _save_project(state)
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

    # Auto-render with 3s hook & bouncing watermark if not rendered yet
    if not mp4_path.exists():
        try:
            render_res = await asyncio.to_thread(render_vertical_clip, clip, state.source)
            clip.rendered_url = render_res["rendered_url"]
            clip.rendered_size_mb = render_res["rendered_size_mb"]
            clip.last_rendered_at = render_res["last_rendered_at"]
            _save_project(state)
        except Exception as exc:
            return {"status": "error", "message": f"Auto-render failed: {exc}"}

    if payload.platform == "youtube":
        return await publish_to_youtube(
            mp4_path,
            clip,
            privacy=payload.privacy,
            publish_at=payload.publish_at,
        )
    return await publish_to_instagram(
        clip,
        public_video_url=payload.public_video_url,
        mp4_path=mp4_path,
    )


@app.get("/api/accounts/status")
async def accounts_status() -> dict:
    return await fetch_connected_accounts()


@app.get("/api/accounts/browser/status")
def browser_accounts_status() -> dict:
    return get_browser_connector_status()


@app.post("/api/accounts/browser/install")
async def browser_plugin_install() -> dict:
    return await asyncio.to_thread(install_playwright_runtime)


@app.post("/api/accounts/browser/{platform}/connect")
def browser_account_connect(platform: str) -> dict:
    if platform not in ("youtube", "instagram"):
        raise HTTPException(status_code=400, detail="Unsupported platform. Use youtube or instagram.")
    return start_browser_connect(platform)  # type: ignore[arg-type]


@app.post("/api/accounts/browser/{platform}/disconnect")
def browser_account_disconnect(platform: str) -> dict:
    if platform not in ("youtube", "instagram"):
        raise HTTPException(status_code=400, detail="Unsupported platform. Use youtube or instagram.")
    return disconnect_browser_session(platform)  # type: ignore[arg-type]


@app.get("/api/oauth/youtube/start")
def youtube_oauth_start(request: Request) -> RedirectResponse:
    client_id = os.getenv("YOUTUBE_CLIENT_ID")
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET")
    if not (client_id and client_secret):
        raise HTTPException(
            status_code=400,
            detail="Save YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in API Settings first.",
        )
    redirect_uri = str(request.base_url).rstrip("/") + "/api/oauth/youtube/callback"
    return RedirectResponse(build_youtube_oauth_url(client_id, redirect_uri))


@app.get("/api/oauth/youtube/callback")
async def youtube_oauth_callback(request: Request, code: Optional[str] = None, error: Optional[str] = None) -> HTMLResponse:
    if error:
        return HTMLResponse(
            f"<h3>YouTube connection cancelled</h3><p>{html.escape(error)}</p><a href='/'>Back to ClipForge</a>",
            status_code=400,
        )
    if not code:
        return HTMLResponse(
            "<h3>Missing OAuth code</h3><a href='/'>Back to ClipForge</a>",
            status_code=400,
        )
    client_id = os.getenv("YOUTUBE_CLIENT_ID")
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET")
    if not (client_id and client_secret):
        return HTMLResponse(
            "<h3>Missing YouTube Client ID/Secret in .env</h3><a href='/'>Back to ClipForge</a>",
            status_code=400,
        )
    redirect_uri = str(request.base_url).rstrip("/") + "/api/oauth/youtube/callback"
    try:
        tokens = await exchange_youtube_oauth_code(client_id, client_secret, code, redirect_uri)
        refresh = tokens.get("refresh_token")
        if not refresh:
            return HTMLResponse(
                "<h3>Connected, but Google did not return a refresh token.</h3>"
                "<p>Remove ClipForge access at myaccount.google.com/permissions and try again.</p>"
                "<a href='/'>Back to ClipForge</a>",
                status_code=400,
            )
        update_env_values({"YOUTUBE_REFRESH_TOKEN": refresh})
        return HTMLResponse(
            "<!doctype html><html><body style='font-family:sans-serif;background:#0b0e14;color:#fff;padding:40px;text-align:center'>"
            "<h2>YouTube Connected!</h2>"
            "<p>Your refresh token was saved securely to local <code>.env</code>.</p>"
            "<a href='/' style='color:#fb7185;font-weight:bold'>Return to ClipForge</a>"
            "<script>setTimeout(()=>{window.opener && window.opener.location.reload();}, 600);</script>"
            "</body></html>"
        )
    except Exception as exc:
        return HTMLResponse(
            f"<h3>YouTube OAuth Error</h3><p>{html.escape(str(exc))}</p><a href='/'>Back to ClipForge</a>",
            status_code=500,
        )


@app.get("/api/schedule")
def get_schedule() -> dict:
    return {"items": [item.model_dump() for item in list_posts()]}


@app.post("/api/schedule")
async def create_schedule(req: ScheduleCreateRequest) -> dict:
    if not req.clip_ids:
        raise HTTPException(status_code=400, detail="Select at least one clip to schedule.")
    if not req.platforms:
        raise HTTPException(status_code=400, detail="Select YouTube, Instagram, or both.")
    try:
        created = await enqueue_posts(req)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"created": [item.model_dump() for item in created], "items": [item.model_dump() for item in list_posts()]}


@app.delete("/api/schedule/{post_id}")
def delete_schedule_item(post_id: str) -> dict:
    updated = cancel_post(post_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Scheduled job not found.")
    return {"item": updated.model_dump()}


@app.post("/api/schedule/{post_id}/retry")
async def retry_schedule_item(post_id: str) -> dict:
    updated = await execute_post(post_id, is_native_schedule=False)
    if not updated:
        raise HTTPException(status_code=404, detail="Scheduled job not found.")
    return {"item": updated.model_dump()}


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
