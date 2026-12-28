"""Persistent project library, atomic saves, and orphaned-video recovery for ClipForge.

Maintains a central `data/projects_index.json` manifest alongside `data/projects/<id>/project.json`
and readable video copies/hardlinks inside `data/videos/` so downloaded videos and projects are
never forgotten across restarts, crashes, or interrupted analysis.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import (
    EXPORTS_DIR,
    PROJECTS_DIR,
    PROJECTS_INDEX_PATH,
    VIDEOS_DIR,
    atomic_write_text,
)
from .models import ProjectState, SourceMetadata

_INDEX_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(text: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "video").strip()).strip("_").lower()
    return (cleaned or "video")[:max_len]


def _load_index() -> dict[str, dict]:
    with _INDEX_LOCK:
        if not PROJECTS_INDEX_PATH.exists():
            return {}
        try:
            data = json.loads(PROJECTS_INDEX_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_index(index: dict[str, dict]) -> None:
    with _INDEX_LOCK:
        atomic_write_text(PROJECTS_INDEX_PATH, json.dumps(index, indent=2))


def sync_video_to_library(source_path: Path, project_id: str, title: str) -> Optional[Path]:
    """Keep a human-readable hardlink (or copy) of the downloaded video inside `data/videos/`."""
    if not source_path.exists() or project_id == "demo_stream_01":
        return None
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    ext = source_path.suffix.lower() or ".mp4"
    dest = VIDEOS_DIR / f"{_slugify(title)}_{project_id}{ext}"
    if dest.exists():
        return dest
    try:
        os.link(source_path, dest)
    except OSError:
        try:
            shutil.copy2(source_path, dest)
        except Exception:
            return None
    return dest


def _summary_from_state(state: ProjectState, proj_json_path: Path) -> dict:
    top_virality = max((c.virality_score for c in state.clips), default=0)
    rendered_count = sum(1 for c in state.clips if c.rendered_url)
    source_path = proj_json_path.parent / state.source.filename
    has_source = source_path.exists()
    video_size_mb = round(source_path.stat().st_size / (1024 * 1024), 2) if has_source else 0.0
    updated_at = (
        datetime.fromtimestamp(proj_json_path.stat().st_mtime, tz=timezone.utc).isoformat()
        if proj_json_path.exists()
        else _now_iso()
    )
    return {
        "project_id": state.source.project_id,
        "title": state.source.title,
        "streamer_name": state.source.streamer_name,
        "platform": state.source.platform,
        "source_type": state.source.source_type,
        "source_url": state.source.source_url,
        "duration": state.source.duration,
        "width": state.source.width,
        "height": state.source.height,
        "filename": state.source.filename,
        "clip_count": len(state.clips),
        "rendered_count": rendered_count,
        "top_virality": top_virality,
        "has_source": has_source,
        "video_size_mb": video_size_mb,
        "created_at": state.source.created_at,
        "updated_at": updated_at,
    }


def save_project_atomic(state: ProjectState) -> None:
    """Atomically save `project.json` AND update `data/projects_index.json` + `data/videos/`."""
    pid = state.source.project_id
    proj_dir = PROJECTS_DIR / pid
    proj_json = proj_dir / "project.json"
    atomic_write_text(proj_json, state.model_dump_json(indent=2))

    source_path = proj_dir / state.source.filename
    if source_path.exists():
        sync_video_to_library(source_path, pid, state.source.title)

    with _INDEX_LOCK:
        index = _load_index()
        index[pid] = _summary_from_state(state, proj_json)
        _save_index(index)


def remove_project_from_index(project_id: str) -> None:
    """Remove a deleted project from `data/projects_index.json` and clean its `data/videos/` link."""
    with _INDEX_LOCK:
        index = _load_index()
        index.pop(project_id, None)
        _save_index(index)
    for f in VIDEOS_DIR.glob(f"*_{project_id}.*"):
        try:
            f.unlink(missing_ok=True)
        except Exception:
            pass


def _find_source_video(proj_dir: Path) -> Optional[Path]:
    for name in ("source.mp4", "source.mkv", "source.webm", "source.mov", "source.avi"):
        cand = proj_dir / name
        if cand.exists() and cand.stat().st_size > 0:
            return cand
    for cand in sorted(proj_dir.glob("source.*")):
        if cand.is_file() and cand.suffix.lower() not in (".part", ".ytdl", ".tmp", ".json") and cand.stat().st_size > 0:
            return cand
    return None


def recover_orphaned_projects() -> int:
    """Rebuild missing/corrupted `project.json` for any downloaded video found in `data/projects/`."""
    from .ingest import probe_video

    recovered = 0
    if not PROJECTS_DIR.exists():
        return 0

    index = _load_index()
    for proj_dir in sorted(PROJECTS_DIR.iterdir()):
        if not proj_dir.is_dir():
            continue
        pid = proj_dir.name
        if pid == "demo_stream_01":
            continue
        proj_json = proj_dir / "project.json"
        if proj_json.exists():
            try:
                ProjectState.model_validate_json(proj_json.read_text(encoding="utf-8"))
                continue
            except Exception:
                # Corrupted JSON — recover below!
                pass

        source_path = _find_source_video(proj_dir)
        if not source_path:
            continue

        try:
            meta = probe_video(source_path)
        except Exception:
            meta = {"width": 1280, "height": 720, "fps": 30.0, "duration": 0.0, "has_audio": True}

        prior = index.get(pid) if isinstance(index.get(pid), dict) else {}
        title = str(prior.get("title") or f"Recovered Video ({pid})")
        streamer = str(prior.get("streamer_name") or "Featured Streamer")
        platform = str(prior.get("platform") or "Recovered VOD")
        source_url = prior.get("source_url")
        created_at = str(
            prior.get("created_at")
            or datetime.fromtimestamp(source_path.stat().st_mtime, tz=timezone.utc).isoformat()
        )

        source_meta = SourceMetadata(
            project_id=pid,
            source_type="url" if source_url else "upload",
            source_url=source_url,
            title=title,
            streamer_name=streamer,
            platform=platform,
            filename=source_path.name,
            video_url=f"/api/projects/{pid}/source",
            duration=float(meta.get("duration") or 0.0),
            width=int(meta.get("width") or 1280),
            height=int(meta.get("height") or 720),
            fps=float(meta.get("fps") or 30.0),
            has_audio=bool(meta.get("has_audio", True)),
            waveform=[0.25] * 160,
            created_at=created_at,
        )
        recovered_state = ProjectState(source=source_meta, clips=[], ai_mode="local")
        save_project_atomic(recovered_state)
        recovered += 1

    return recovered


def list_all_projects(auto_recover: bool = True) -> list[dict]:
    """Return every saved project from disk, keeping `data/projects_index.json` in sync."""
    if auto_recover:
        try:
            recover_orphaned_projects()
        except Exception:
            pass

    items: list[dict] = []
    new_index: dict[str, dict] = {}
    for p in sorted(PROJECTS_DIR.glob("*/project.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            st = ProjectState.model_validate_json(p.read_text(encoding="utf-8"))
            summary = _summary_from_state(st, p)
            items.append(summary)
            new_index[st.source.project_id] = summary
            source_path = p.parent / st.source.filename
            if source_path.exists():
                sync_video_to_library(source_path, st.source.project_id, st.source.title)
        except Exception:
            continue

    # Sort real projects first (most recently updated on top), demo project last
    items.sort(
        key=lambda x: (
            0 if x.get("source_type") != "demo" else 1,
            -(datetime.fromisoformat(str(x["updated_at"]).replace("Z", "+00:00")).timestamp() if x.get("updated_at") else 0),
        )
    )
    _save_index(new_index)
    return items


def delete_project_files(project_id: str) -> bool:
    proj_dir = PROJECTS_DIR / project_id
    exp_dir = EXPORTS_DIR / project_id
    existed = proj_dir.exists() or exp_dir.exists()
    if proj_dir.exists():
        shutil.rmtree(proj_dir, ignore_errors=True)
    if exp_dir.exists():
        shutil.rmtree(exp_dir, ignore_errors=True)
    remove_project_from_index(project_id)
    return existed
