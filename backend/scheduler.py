"""Persistent scheduled auto-upload queue for YouTube Shorts & Instagram Reels."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .config import EXPORTS_DIR, PROJECTS_DIR, SCHEDULE_QUEUE_PATH
from .copywriter import generate_viral_copy
from .models import ClipSegment, ProjectState, ScheduleCreateRequest, ScheduledPost
from .browser_connector import is_browser_connected
from .publisher import has_official_youtube_api, publish_to_instagram, publish_to_youtube
from .renderer import render_vertical_clip

_QUEUE_LOCK = threading.RLock()
_SCHEDULER_TASK: Optional[asyncio.Task] = None


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc_iso(raw: Optional[str]) -> str:
    if not raw or not raw.strip():
        return (_now_utc() + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(iso_str: str) -> datetime:
    s = iso_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _load_queue() -> list[ScheduledPost]:
    with _QUEUE_LOCK:
        if not SCHEDULE_QUEUE_PATH.exists():
            return []
        try:
            raw = json.loads(SCHEDULE_QUEUE_PATH.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            return [ScheduledPost.model_validate(item) for item in raw]
        except Exception:
            return []


def _save_queue(items: list[ScheduledPost]) -> None:
    with _QUEUE_LOCK:
        SCHEDULE_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCHEDULE_QUEUE_PATH.write_text(
            json.dumps([item.model_dump() for item in items], indent=2),
            encoding="utf-8",
        )


def list_posts() -> list[ScheduledPost]:
    items = _load_queue()
    items.sort(key=lambda p: p.scheduled_at, reverse=False)
    return items


def _load_project_state(project_id: str) -> ProjectState:
    p = PROJECTS_DIR / project_id / "project.json"
    if not p.exists():
        raise FileNotFoundError(f"Project {project_id} not found")
    return ProjectState.model_validate_json(p.read_text(encoding="utf-8"))


def _save_project_state(state: ProjectState) -> None:
    p = PROJECTS_DIR / state.source.project_id / "project.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(state.model_dump_json(indent=2), encoding="utf-8")


def _find_clip(state: ProjectState, clip_id: str) -> Optional[ClipSegment]:
    return next((c for c in state.clips if c.id == clip_id), None)


def compute_schedule_times(
    clip_ids: list[str],
    mode: str = "interval",
    start_at: Optional[str] = None,
    interval_hours: float = 4.0,
    exact_times: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """Compute UTC ISO-8601 scheduled timestamps for each clip ID."""
    result: dict[str, str] = {}
    exact = exact_times or {}
    base = _parse_utc(_to_utc_iso(start_at))
    step = timedelta(hours=max(0.05, float(interval_hours)))

    for idx, cid in enumerate(clip_ids):
        if mode == "exact" and exact.get(cid):
            result[cid] = _to_utc_iso(exact[cid])
        else:
            result[cid] = (base + step * idx).strftime("%Y-%m-%dT%H:%M:%SZ")
    return result


async def enqueue_posts(req: ScheduleCreateRequest) -> list[ScheduledPost]:
    """Add selected clips to the persistent schedule queue (and optionally upload native YT schedules immediately)."""
    state = _load_project_state(req.project_id)
    times = compute_schedule_times(
        clip_ids=req.clip_ids,
        mode=req.mode,
        start_at=req.start_at,
        interval_hours=req.interval_hours,
        exact_times=req.exact_times,
    )
    now_iso = _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
    created: list[ScheduledPost] = []

    with _QUEUE_LOCK:
        queue = _load_queue()
        for cid in req.clip_ids:
            clip = _find_clip(state, cid)
            if not clip:
                continue
            if req.auto_generate_copy:
                clip.copy_pack = await generate_viral_copy(
                    streamer_name=state.source.streamer_name,
                    category=clip.category,
                    transcript=clip.transcript,
                    source_title=state.source.title,
                    tone=clip.copy_pack.tone,
                    language=state.source.detected_language,
                )
            sched_iso = times[cid]
            for platform in req.platforms:
                post = ScheduledPost(
                    id=f"job_{uuid.uuid4().hex[:8]}",
                    project_id=req.project_id,
                    clip_id=clip.id,
                    clip_title=clip.title,
                    platform=platform,
                    scheduled_at=sched_iso,
                    privacy=req.privacy,
                    use_native_yt_schedule=(platform == "youtube" and req.use_native_yt_schedule),
                    public_video_url=req.public_video_url,
                    status="scheduled",
                    created_at=now_iso,
                    updated_at=now_iso,
                )
                queue.append(post)
                created.append(post)
        if req.auto_generate_copy:
            _save_project_state(state)
        _save_queue(queue)

    # For YouTube native scheduling on future timestamps (works with BOTH official API and
    # Quick Connect browser plugin!), upload immediately so YouTube itself publishes the video
    # at the set time — even if the user's laptop is completely turned off!
    now = _now_utc()
    if has_official_youtube_api() or is_browser_connected("youtube"):
        for post in created:
            if post.platform == "youtube" and post.use_native_yt_schedule:
                if _parse_utc(post.scheduled_at) > now + timedelta(seconds=90):
                    await execute_post(post.id, is_native_schedule=True)

    # Refresh returned items with latest status
    latest = {p.id: p for p in _load_queue()}
    return [latest.get(p.id, p) for p in created]


def _update_post(post_id: str, **fields) -> Optional[ScheduledPost]:
    with _QUEUE_LOCK:
        queue = _load_queue()
        updated: Optional[ScheduledPost] = None
        for item in queue:
            if item.id == post_id:
                for k, v in fields.items():
                    setattr(item, k, v)
                item.updated_at = _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
                updated = item
                break
        if updated is not None:
            _save_queue(queue)
        return updated


def cancel_post(post_id: str) -> Optional[ScheduledPost]:
    return _update_post(post_id, status="cancelled")


async def execute_post(post_id: str, is_native_schedule: bool = False) -> Optional[ScheduledPost]:
    """Render MP4 if missing and publish/schedule one queued post."""
    queue = _load_queue()
    post = next((p for p in queue if p.id == post_id), None)
    if not post or post.status in ("cancelled", "published"):
        return post

    _update_post(post_id, status="uploading", attempts=post.attempts + 1, error=None)

    try:
        state = _load_project_state(post.project_id)
        clip = _find_clip(state, post.clip_id)
        if not clip:
            return _update_post(post_id, status="failed", error="Clip no longer exists in project.")

        mp4_path: Path = EXPORTS_DIR / post.project_id / f"{clip.id}_9x16.mp4"
        if not mp4_path.exists():
            render_res = await asyncio.to_thread(render_vertical_clip, clip, state.source)
            clip.rendered_url = render_res["rendered_url"]
            clip.rendered_size_mb = render_res["rendered_size_mb"]
            clip.last_rendered_at = render_res["last_rendered_at"]
            _save_project_state(state)

        if post.platform == "youtube":
            publish_at = post.scheduled_at if is_native_schedule else None
            res = await publish_to_youtube(
                mp4_path=mp4_path,
                clip=clip,
                privacy=post.privacy,
                publish_at=publish_at,
            )
        else:
            res = await publish_to_instagram(
                clip=clip,
                public_video_url=post.public_video_url,
                mp4_path=mp4_path,
            )

        status = str(res.get("status") or "error")
        if status == "published":
            return _update_post(
                post_id,
                status="published",
                remote_id=str(res.get("video_id") or res.get("media_id") or ""),
                result_url=res.get("url"),
                error=None,
            )
        return _update_post(
            post_id,
            status="failed",
            error=str(res.get("message") or f"Upload returned status={status}"),
        )
    except Exception as exc:
        return _update_post(post_id, status="failed", error=str(exc)[:400])


async def process_due_posts() -> int:
    """Check persistent queue and publish any posts whose scheduled_at has arrived."""
    now = _now_utc()
    queue = _load_queue()
    due_ids = [
        p.id
        for p in queue
        if p.status == "scheduled"
        and _parse_utc(p.scheduled_at) <= now
    ]
    for pid in due_ids:
        await execute_post(pid, is_native_schedule=False)
    return len(due_ids)


async def _scheduler_loop(poll_seconds: int = 20) -> None:
    while True:
        try:
            await process_due_posts()
        except Exception:
            pass
        await asyncio.sleep(poll_seconds)


def start_scheduler() -> None:
    global _SCHEDULER_TASK
    if _SCHEDULER_TASK is None or _SCHEDULER_TASK.done():
        _SCHEDULER_TASK = asyncio.create_task(_scheduler_loop(20))


def stop_scheduler() -> None:
    global _SCHEDULER_TASK
    if _SCHEDULER_TASK and not _SCHEDULER_TASK.done():
        _SCHEDULER_TASK.cancel()
        _SCHEDULER_TASK = None
