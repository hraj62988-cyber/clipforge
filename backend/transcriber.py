"""Free local speech-to-text transcription using faster-whisper with word-level timestamps."""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Optional

from .captions import normalize_word_timings
from .config import DATA_DIR, PROJECTS_DIR
from .models import ClipSegment, SourceMetadata, WordToken

WHISPER_CACHE_DIR = DATA_DIR / "whisper_models"
WHISPER_CACHE_DIR.mkdir(parents=True, exist_ok=True)

AVAILABLE_MODELS: list[dict[str, str]] = [
    {"id": "tiny", "label": "Tiny (Smallest · ~75 MB)", "hint": "Fastest download, lowest RAM"},
    {"id": "base", "label": "Base (Light · ~145 MB)", "hint": "Good speed & accuracy balance"},
    {"id": "small", "label": "Small (Default · ~465 MB)", "hint": "High accuracy for accents & Hindi/Hinglish"},
    {"id": "medium", "label": "Medium (Studio · ~1.5 GB)", "hint": "Highest accuracy, slower on CPU"},
]
VALID_MODEL_IDS = {m["id"] for m in AVAILABLE_MODELS}

_INSTALL_LOCK = threading.Lock()
_MODEL_LOCK = threading.Lock()
_MODEL_CACHE: dict[str, object] = {}
_INSTALL_STATE: dict[str, object] = {
    "installing": False,
    "error": None,
}


def is_whisper_installed() -> bool:
    """Return True if faster-whisper is importable in the current Python environment."""
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def get_default_model() -> str:
    env_model = (os.getenv("WHISPER_MODEL") or "small").strip().lower()
    return env_model if env_model in VALID_MODEL_IDS else "small"


def get_whisper_status() -> dict:
    """Return current availability, cached models, and install state for faster-whisper."""
    installed = is_whisper_installed()
    default_model = get_default_model()
    cached_models: list[str] = []
    if WHISPER_CACHE_DIR.exists():
        for entry in WHISPER_CACHE_DIR.iterdir():
            name = entry.name.lower()
            for m_id in VALID_MODEL_IDS:
                if f"faster-whisper-{m_id}" in name and m_id not in cached_models:
                    cached_models.append(m_id)
    with _INSTALL_LOCK:
        installing = bool(_INSTALL_STATE["installing"])
        last_error = _INSTALL_STATE["error"]

    return {
        "installed": installed,
        "engine": "faster-whisper (local, free)" if installed else "not installed",
        "default_model": default_model,
        "available_models": AVAILABLE_MODELS,
        "cached_models": sorted(cached_models),
        "installing": installing,
        "error": last_error,
    }


def install_whisper_runtime(
    progress_callback: Optional[Callable[[str, float], None]] = None,
) -> dict:
    """One-click install of faster-whisper (100% free & local) via pip with live progress."""
    if is_whisper_installed():
        return {"ok": True, "already_installed": True, **get_whisper_status()}

    with _INSTALL_LOCK:
        if _INSTALL_STATE["installing"]:
            return {"ok": False, "message": "Installation already in progress...", **get_whisper_status()}
        _INSTALL_STATE["installing"] = True
        _INSTALL_STATE["error"] = None

    def _emit(msg: str, pct: float) -> None:
        if progress_callback:
            try:
                progress_callback(msg, pct)
            except Exception:
                pass

    proc: Optional[subprocess.Popen] = None
    output_lines: list[str] = []
    try:
        cmd = [
            sys.executable, "-m", "pip", "install",
            "--prefer-binary", "--progress-bar", "off",
            "faster-whisper",
        ]
        _emit("Installing faster-whisper (resolving packages)...", 2.0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        t0 = time.monotonic()
        pct = 2.0
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            output_lines.append(line)
            if len(output_lines) > 40:
                output_lines.pop(0)
            low = line.lower()
            if low.startswith("collecting "):
                pct = min(6.0, pct + 0.3)
                _emit(f"Installing Whisper: {line[:70]}", pct)
            elif low.startswith("downloading "):
                pct = min(8.5, pct + 0.5)
                _emit(f"Installing Whisper: {line[:70]}", pct)
            elif "installing collected packages" in low:
                pct = 9.0
                _emit("Installing Whisper: unpacking packages...", pct)
            elif "successfully installed" in low:
                pct = 10.0
                _emit("Whisper installed! Starting model download...", pct)
            if time.monotonic() - t0 > 300.0:
                proc.kill()
                raise TimeoutError("pip install timed out after 5 minutes")

        returncode = proc.wait(timeout=30)
        if returncode != 0:
            err = "\n".join(output_lines)[-600:] or "pip install failed"
            with _INSTALL_LOCK:
                _INSTALL_STATE["error"] = err
            return {"ok": False, "message": f"Failed to install faster-whisper: {err}", **get_whisper_status()}

        importlib.invalidate_caches()
        return {"ok": True, "message": "Whisper installed! Ready for free local auto-captions.", **get_whisper_status()}
    except Exception as exc:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        tail = "\n".join(output_lines[-4:])
        err_msg = f"{exc}" + (f" ({tail})" if tail else "")
        with _INSTALL_LOCK:
            _INSTALL_STATE["error"] = err_msg
        return {"ok": False, "message": f"Whisper install error: {err_msg}", **get_whisper_status()}
    finally:
        with _INSTALL_LOCK:
            _INSTALL_STATE["installing"] = False


_HF_MODEL_REPOS: dict[str, str] = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
}

_MODEL_REQUIRED_FILES = ("config.json", "tokenizer.json", "vocabulary.txt", "model.bin")

EXPECTED_MODEL_MB: dict[str, float] = {
    "tiny": 75.0,
    "base": 145.0,
    "small": 465.0,
    "medium": 1500.0,
}


def _local_model_dir(model_size: str) -> Path:
    return WHISPER_CACHE_DIR / f"faster-whisper-{model_size}"


def _is_local_model_complete(model_dir: Path) -> bool:
    if not model_dir.exists():
        return False
    for fname in _MODEL_REQUIRED_FILES:
        fp = model_dir / fname
        if not fp.exists() or fp.stat().st_size == 0:
            return False
    # model.bin should be reasonably sized (>10 MB even for tiny)
    return (model_dir / "model.bin").stat().st_size > 10 * 1024 * 1024


def _find_existing_hf_snapshot(model_size: str) -> Optional[Path]:
    """Return an existing HuggingFace Hub snapshot directory if already downloaded."""
    hf_dir = WHISPER_CACHE_DIR / f"models--Systran--faster-whisper-{model_size}" / "snapshots"
    if not hf_dir.exists():
        return None
    for snap in sorted(hf_dir.iterdir(), reverse=True):
        if snap.is_dir() and _is_local_model_complete(snap):
            return snap
    return None


def _get_cached_model_bytes(model_size: str) -> int:
    """Estimate downloaded bytes for a faster-whisper model inside WHISPER_CACHE_DIR."""
    total = 0
    if not WHISPER_CACHE_DIR.exists():
        return 0
    marker = f"faster-whisper-{model_size}".lower()
    try:
        for entry in WHISPER_CACHE_DIR.iterdir():
            if marker not in entry.name.lower():
                continue
            for p in entry.rglob("*"):
                if p.is_file():
                    try:
                        total += p.stat().st_size
                    except OSError:
                        pass
    except OSError:
        pass
    return total


def _turbo_download_model_files(
    model_size: str,
    report_msg: Callable[[str, str], None],
    report_pct: Callable[[float, float, float], None],
) -> Optional[Path]:
    """Download a faster-whisper model using aria2c 16x or 8-thread HTTP Range requests.

    Returns the complete local model directory on success, or None to fall back to HF Hub.
    """
    repo = _HF_MODEL_REPOS.get(model_size)
    if not repo:
        return None

    model_dir = _local_model_dir(model_size)
    if _is_local_model_complete(model_dir):
        sz_mb = (model_dir / "model.bin").stat().st_size / (1024 * 1024)
        report_pct(100.0, sz_mb, sz_mb)
        return model_dir

    existing_snap = _find_existing_hf_snapshot(model_size)
    if existing_snap is not None:
        sz_mb = (existing_snap / "model.bin").stat().st_size / (1024 * 1024)
        report_pct(100.0, sz_mb, sz_mb)
        return existing_snap

    import httpx

    model_dir.mkdir(parents=True, exist_ok=True)
    base_url = f"https://huggingface.co/{repo}/resolve/main"
    expected_mb = EXPECTED_MODEL_MB.get(model_size, 465.0)

    # 1. Fetch tiny metadata files quickly (config, tokenizer, vocabulary)
    try:
        with httpx.Client(follow_redirects=True, timeout=30.0) as client:
            for fname in ("config.json", "tokenizer.json", "vocabulary.txt"):
                dest = model_dir / fname
                if dest.exists() and dest.stat().st_size > 0:
                    continue
                resp = client.get(f"{base_url}/{fname}")
                if resp.status_code == 200 and resp.content:
                    tmp = dest.with_suffix(dest.suffix + ".tmp")
                    tmp.write_bytes(resp.content)
                    tmp.replace(dest)
    except Exception:
        return None

    model_url = f"{base_url}/model.bin"
    final_bin = model_dir / "model.bin"
    part_bin = model_dir / "model.bin.part"

    # Resolve final redirect URL and exact Content-Length
    total_size = 0
    supports_range = False
    direct_url = model_url
    try:
        with httpx.Client(follow_redirects=True, timeout=20.0) as client:
            r = client.head(model_url)
            direct_url = str(r.url)
            total_size = int(r.headers.get("content-length") or 0)
            supports_range = "bytes" in (r.headers.get("accept-ranges") or "").lower()
    except Exception:
        total_size = 0

    total_mb = (total_size / (1024 * 1024)) if total_size > 0 else expected_mb

    # 2a. Fastest path: aria2c 16-connection download (if installed)
    if shutil.which("aria2c"):
        stop_ev = threading.Event()
        t0 = time.monotonic()

        def _poll_aria2() -> None:
            while not stop_ev.is_set():
                if part_bin.exists():
                    try:
                        dl = part_bin.stat().st_size
                    except OSError:
                        dl = 0
                    dl_mb = dl / (1024 * 1024)
                    pct = min(98.0, (dl_mb / max(1.0, total_mb)) * 100.0)
                    elapsed = max(0.1, time.monotonic() - t0)
                    speed = dl_mb / elapsed
                    report_pct(pct, dl_mb, total_mb)
                    report_msg(
                        "downloading_model",
                        f"Whisper '{model_size}' (aria2c 16×): {pct:.0f}% ({dl_mb:.0f}/{total_mb:.0f} MB · {speed:.1f} MB/s)",
                    )
                stop_ev.wait(0.4)

        poller = threading.Thread(target=_poll_aria2, daemon=True)
        poller.start()
        try:
            cmd = [
                "aria2c",
                "-x", "16",
                "-s", "16",
                "-k", "1M",
                "--min-split-size=1M",
                "--max-connection-per-server=16",
                "--file-allocation=none",
                "--continue=true",
                "--allow-overwrite=true",
                "--auto-file-renaming=false",
                "-d", str(model_dir),
                "-o", "model.bin.part",
                direct_url,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            stop_ev.set()
            poller.join(timeout=1.5)
            if res.returncode == 0 and part_bin.exists() and part_bin.stat().st_size > 10 * 1024 * 1024:
                part_bin.replace(final_bin)
                final_mb = final_bin.stat().st_size / (1024 * 1024)
                report_pct(100.0, final_mb, final_mb)
                return model_dir
        except Exception:
            stop_ev.set()
            poller.join(timeout=1.5)

    # 2b. Parallel 8-thread HTTP Range download via httpx (no extra tools required!)
    if total_size > 10 * 1024 * 1024 and supports_range:
        num_workers = 8
        chunk_bytes = 4 * 1024 * 1024  # 4 MB chunks
        ranges: list[tuple[int, int]] = []
        pos = 0
        while pos < total_size:
            end = min(total_size - 1, pos + chunk_bytes - 1)
            ranges.append((pos, end))
            pos = end + 1

        # Pre-size part file for safe random-offset writes
        with part_bin.open("wb") as f:
            f.seek(total_size - 1)
            f.write(b"\0")

        downloaded_bytes = 0
        dl_lock = threading.Lock()
        t0 = time.monotonic()
        last_report = [0.0]

        def _fetch_chunk(start: int, end: int) -> None:
            nonlocal downloaded_bytes
            headers = {"Range": f"bytes={start}-{end}"}
            last_err: Optional[Exception] = None
            for attempt in range(3):
                chunk_written = 0
                try:
                    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
                        with client.stream("GET", direct_url, headers=headers) as resp:
                            if resp.status_code not in (200, 206):
                                raise RuntimeError(f"HTTP {resp.status_code}")
                            offset = start
                            with part_bin.open("r+b") as out_f:
                                out_f.seek(offset)
                                for block in resp.iter_bytes(chunk_size=256 * 1024):
                                    if not block:
                                        continue
                                    out_f.write(block)
                                    chunk_written += len(block)
                                    with dl_lock:
                                        downloaded_bytes += len(block)
                                        now = time.monotonic()
                                        if now - last_report[0] >= 0.35:
                                            last_report[0] = now
                                            dl_mb = downloaded_bytes / (1024 * 1024)
                                            pct = min(99.0, (downloaded_bytes / total_size) * 100.0)
                                            speed = dl_mb / max(0.1, now - t0)
                                            report_pct(pct, dl_mb, total_mb)
                                            report_msg(
                                                "downloading_model",
                                                f"Whisper '{model_size}' (8×): {pct:.0f}% ({dl_mb:.0f}/{total_mb:.0f} MB · {speed:.1f} MB/s)",
                                            )
                            return
                except Exception as exc:
                    last_err = exc
                    with dl_lock:
                        downloaded_bytes = max(0, downloaded_bytes - chunk_written)
                    time.sleep(0.5 * (attempt + 1))
            if last_err:
                raise last_err

        try:
            with ThreadPoolExecutor(max_workers=num_workers) as pool:
                futures = [pool.submit(_fetch_chunk, s, e) for s, e in ranges]
                for fut in as_completed(futures):
                    fut.result()
            if part_bin.exists() and part_bin.stat().st_size == total_size:
                part_bin.replace(final_bin)
                final_mb = final_bin.stat().st_size / (1024 * 1024)
                report_pct(100.0, final_mb, final_mb)
                return model_dir
        except Exception:
            part_bin.unlink(missing_ok=True)
            return None

    return None


def _get_whisper_model(model_size: str, local_dir: Optional[Path] = None):
    """Lazily load and cache a WhisperModel instance for fast repeated transcriptions."""
    size = (model_size or get_default_model()).strip().lower()
    if size not in VALID_MODEL_IDS:
        size = get_default_model()

    with _MODEL_LOCK:
        cached = _MODEL_CACHE.get(size)
        if cached is not None:
            return cached, size

        from faster_whisper import WhisperModel  # type: ignore[import-not-found]

        resolved_dir = local_dir
        if resolved_dir is None:
            cand = _local_model_dir(size)
            if _is_local_model_complete(cand):
                resolved_dir = cand
            else:
                resolved_dir = _find_existing_hf_snapshot(size)

        cpu_threads = max(2, min(8, os.cpu_count() or 4))
        if resolved_dir is not None:
            model = WhisperModel(
                str(resolved_dir),
                device="cpu",
                compute_type="int8",
                cpu_threads=cpu_threads,
                local_files_only=True,
            )
        else:
            # Prefer CPU int8 for smallest download/memory footprint & maximum reliability without cuDNN
            model = WhisperModel(
                size,
                device="cpu",
                compute_type="int8",
                cpu_threads=cpu_threads,
                download_root=str(WHISPER_CACHE_DIR),
            )
        _MODEL_CACHE[size] = model
        return model, size


def prepare_whisper_model(
    model_size: Optional[str] = None,
    progress_callback: Optional[Callable[[str, str], None]] = None,
    percent_callback: Optional[Callable[[float, float, float], None]] = None,
) -> tuple[bool, str]:
    """Ensure faster-whisper is installed and the requested model is downloaded & warmed up.

    Uses turbo multi-connection downloads (aria2c 16× or httpx 8-thread Range) for speed
    and exact live `%` / MB / MB/s progress, with automatic fallback to HuggingFace Hub.
    """
    resolved = (model_size or get_default_model()).strip().lower()
    if resolved not in VALID_MODEL_IDS:
        resolved = get_default_model()
    expected_mb = EXPECTED_MODEL_MB.get(resolved, 465.0)

    def _report(phase: str, msg: str) -> None:
        if progress_callback:
            try:
                progress_callback(phase, msg)
            except Exception:
                pass

    def _report_pct(pct: float, dl_mb: float = 0.0, tot_mb: float = expected_mb) -> None:
        if percent_callback:
            try:
                percent_callback(round(max(0.0, min(100.0, pct)), 1), round(dl_mb, 1), round(tot_mb, 1))
            except Exception:
                pass

    stop_monitor = threading.Event()
    monitor_thread: Optional[threading.Thread] = None

    try:
        if not is_whisper_installed():
            _report("installing", "Installing free local Whisper in parallel...")
            _report_pct(2.0, 0.0, expected_mb)

            def _on_install_progress(msg: str, pct: float) -> None:
                _report("installing", msg)
                _report_pct(pct, 0.0, expected_mb)

            res = install_whisper_runtime(progress_callback=_on_install_progress)
            if not res.get("ok") and not is_whisper_installed():
                # If another thread was installing simultaneously, wait briefly for it
                deadline = time.monotonic() + 180.0
                while not is_whisper_installed() and time.monotonic() < deadline:
                    with _INSTALL_LOCK:
                        still_installing = bool(_INSTALL_STATE["installing"])
                    if not still_installing:
                        break
                    time.sleep(0.5)
            if not is_whisper_installed():
                msg = str(res.get("message") or "Whisper install failed")
                _report("error", msg)
                _report_pct(100.0, 0.0, expected_mb)
                return False, msg
            _report_pct(10.0, 0.0, expected_mb)

        if resolved in _MODEL_CACHE:
            _report("ready", f"Whisper ({resolved}) ready & cached!")
            _report_pct(100.0, expected_mb, expected_mb)
            return True, resolved

        # Turbo multi-connection download first (8x–16x faster than default single-stream HF Hub)
        _report("downloading_model", f"Turbo-downloading Whisper '{resolved}' (~{expected_mb:.0f} MB)...")
        local_dir = _turbo_download_model_files(resolved, _report, _report_pct)

        if local_dir is None:
            # Fallback to default HuggingFace Hub download with cache-size polling
            _report("downloading_model", f"Downloading Whisper '{resolved}' via HuggingFace...")
            def _monitor_download() -> None:
                while not stop_monitor.is_set():
                    cur_bytes = _get_cached_model_bytes(resolved)
                    dl_mb = cur_bytes / (1024 * 1024)
                    ratio = min(0.95, dl_mb / max(1.0, expected_mb))
                    pct = max(8.0, min(96.0, ratio * 100.0))
                    _report_pct(pct, dl_mb, expected_mb)
                    _report(
                        "downloading_model",
                        (
                            f"Whisper '{resolved}': {pct:.0f}% ({dl_mb:.0f} / ~{expected_mb:.0f} MB)"
                            if dl_mb >= 1.0
                            else f"Downloading Whisper '{resolved}' (~{expected_mb:.0f} MB)..."
                        ),
                    )
                    stop_monitor.wait(0.6)

            monitor_thread = threading.Thread(target=_monitor_download, daemon=True)
            monitor_thread.start()

        _get_whisper_model(resolved, local_dir=local_dir)
        stop_monitor.set()
        if monitor_thread is not None:
            monitor_thread.join(timeout=1.5)

        final_mb = max(expected_mb, _get_cached_model_bytes(resolved) / (1024 * 1024))
        _report_pct(100.0, final_mb, final_mb)
        _report("ready", f"Whisper ({resolved}) ready!")
        return True, resolved
    except Exception as exc:
        stop_monitor.set()
        if monitor_thread is not None:
            monitor_thread.join(timeout=1.5)
        msg = f"Whisper setup skipped: {exc}"
        _report_pct(100.0, 0.0, expected_mb)
        _report("error", msg)
        return False, msg


def _extract_clip_audio_wav(source_path: Path, start: float, duration: float, out_wav: Path) -> None:
    """Extract a 16kHz mono PCM WAV slice from the source video for Whisper."""
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{max(0.0, start):.3f}",
        "-t", f"{max(0.5, duration):.3f}",
        "-i", str(source_path),
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        str(out_wav),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        err = (res.stderr or "FFmpeg audio extraction failed").strip()[:400]
        raise RuntimeError(f"Could not extract audio for transcription: {err}")


def _load_wav_as_float32(wav_path: Path):
    """Read a 16kHz mono PCM16 WAV into a float32 NumPy array in [-1.0, 1.0].

    Passing a NumPy array directly to faster-whisper bypasses PyAV's av.open(),
    avoiding the `open() got an unexpected keyword argument 'metadata_errors'`
    crash caused by older PyAV versions.
    """
    import wave
    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        raw_bytes = wf.readframes(wf.getnframes())
    if not raw_bytes:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe_audio_slice(
    source_path: Path,
    start: float,
    duration: float,
    model_size: Optional[str] = None,
    language: Optional[str] = None,
) -> tuple[str, list[WordToken], str, dict]:
    """Listen to a video slice and return accurate transcript + strictly non-overlapping words."""
    if not is_whisper_installed():
        raise RuntimeError(
            "Whisper is not installed yet. Click 'Install Free Whisper' in the Captions tab to enable auto-captions."
        )
    if not source_path.exists():
        raise FileNotFoundError(f"Source video not found: {source_path}")

    t0 = time.monotonic()
    lang_arg: Optional[str] = None
    if language and language.strip().lower() not in ("auto", "", "hinglish"):
        lang_arg = language.strip().lower()

    with tempfile.TemporaryDirectory(prefix="clipforge_whisper_") as tmpdir:
        wav_path = Path(tmpdir) / "slice.wav"
        _extract_clip_audio_wav(source_path, start, duration, wav_path)
        audio_np = _load_wav_as_float32(wav_path)
        if audio_np.size == 0:
            return "", [], lang_arg or "en", {
                "model_size": model_size or get_default_model(),
                "detected_language": lang_arg or "en",
                "word_count": 0,
                "elapsed_sec": round(time.monotonic() - t0, 2),
            }

        model, resolved_size = _get_whisper_model(model_size or get_default_model())
        segments, info = model.transcribe(
            audio_np,
            language=lang_arg,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400},
            beam_size=1,
            best_of=1,
            condition_on_previous_text=False,
        )

        raw_words: list[WordToken] = []
        text_parts: list[str] = []
        for seg in segments:
            seg_text = (seg.text or "").strip()
            if seg_text:
                text_parts.append(seg_text)
            if getattr(seg, "words", None):
                for w in seg.words:
                    tok_text = (w.word or "").strip()
                    if not tok_text:
                        continue
                    w_start = max(0.0, float(w.start))
                    w_end = max(w_start + 0.04, float(w.end))
                    raw_words.append(WordToken(word=tok_text, start=w_start, end=w_end))
            elif seg_text:
                # Fallback if a segment lacks word-level timestamps
                seg_tokens = seg_text.split()
                seg_start = max(0.0, float(seg.start))
                seg_end = max(seg_start + 0.2, float(seg.end))
                step = (seg_end - seg_start) / max(1, len(seg_tokens))
                for i, tok_text in enumerate(seg_tokens):
                    raw_words.append(
                        WordToken(
                            word=tok_text,
                            start=seg_start + i * step,
                            end=seg_start + (i + 1) * step,
                        )
                    )

    # Guarantee strictly non-overlapping timestamps within the clip duration
    safe_words = normalize_word_timings(raw_words, max_duration=duration)
    transcript = " ".join(w.word for w in safe_words).strip() or " ".join(text_parts).strip()
    detected_lang = getattr(info, "language", None) or lang_arg or "en"
    elapsed = round(time.monotonic() - t0, 2)

    meta = {
        "model_size": resolved_size,
        "detected_language": detected_lang,
        "word_count": len(safe_words),
        "elapsed_sec": elapsed,
    }
    return transcript, safe_words, detected_lang, meta


def transcribe_clip(
    clip: ClipSegment,
    source: SourceMetadata,
    model_size: Optional[str] = None,
    language: Optional[str] = None,
) -> dict:
    """Transcribe a single ClipSegment in-place using local Whisper."""
    source_path = PROJECTS_DIR / source.project_id / source.filename
    if not source.has_audio:
        raise RuntimeError("This source video has no audio track to transcribe.")

    clip_dur = max(0.5, float(clip.end) - float(clip.start))
    transcript, words, detected_lang, meta = transcribe_audio_slice(
        source_path=source_path,
        start=clip.start,
        duration=clip_dur,
        model_size=model_size,
        language=language,
    )
    if transcript:
        clip.transcript = transcript
        clip.words = words
        clip.caption_source = "whisper"
        clip.rendered_url = None
        if source.detected_language in ("", "auto", "en") and detected_lang:
            source.detected_language = detected_lang
    return meta
