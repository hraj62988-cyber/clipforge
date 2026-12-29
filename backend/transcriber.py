"""Free local speech-to-text transcription using faster-whisper with word-level timestamps."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from .captions import normalize_word_timings
from .config import DATA_DIR, PROJECTS_DIR
from .models import ClipSegment, SourceMetadata, WordToken

WHISPER_CACHE_DIR = DATA_DIR / "whisper_models"
WHISPER_CACHE_DIR.mkdir(parents=True, exist_ok=True)

AVAILABLE_MODELS: list[dict[str, str]] = [
    {"id": "tiny", "label": "Tiny (Fastest · ~75 MB)", "hint": "Quick drafts, lowest RAM"},
    {"id": "base", "label": "Base (Recommended · ~145 MB)", "hint": "Best speed & accuracy balance"},
    {"id": "small", "label": "Small (Accurate · ~465 MB)", "hint": "Great for accents & Hindi/Hinglish"},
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
    env_model = (os.getenv("WHISPER_MODEL") or "base").strip().lower()
    return env_model if env_model in VALID_MODEL_IDS else "base"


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


def install_whisper_runtime() -> dict:
    """One-click install of faster-whisper (100% free & local) via pip."""
    if is_whisper_installed():
        return {"ok": True, "already_installed": True, **get_whisper_status()}

    with _INSTALL_LOCK:
        if _INSTALL_STATE["installing"]:
            return {"ok": False, "message": "Installation already in progress...", **get_whisper_status()}
        _INSTALL_STATE["installing"] = True
        _INSTALL_STATE["error"] = None

    try:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "faster-whisper"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "pip install failed").strip()[-600:]
            with _INSTALL_LOCK:
                _INSTALL_STATE["error"] = err
            return {"ok": False, "message": f"Failed to install faster-whisper: {err}", **get_whisper_status()}
        return {"ok": True, "message": "Whisper installed! Ready for free local auto-captions.", **get_whisper_status()}
    except Exception as exc:
        with _INSTALL_LOCK:
            _INSTALL_STATE["error"] = str(exc)
        return {"ok": False, "message": f"Whisper install error: {exc}", **get_whisper_status()}
    finally:
        with _INSTALL_LOCK:
            _INSTALL_STATE["installing"] = False


def _get_whisper_model(model_size: str):
    """Lazily load and cache a WhisperModel instance for fast repeated transcriptions."""
    size = (model_size or get_default_model()).strip().lower()
    if size not in VALID_MODEL_IDS:
        size = "base"

    with _MODEL_LOCK:
        cached = _MODEL_CACHE.get(size)
        if cached is not None:
            return cached, size

        from faster_whisper import WhisperModel  # type: ignore[import-not-found]

        # Prefer CPU int8 for maximum reliability across Windows/Linux/macOS without requiring cuDNN
        model = WhisperModel(
            size,
            device="cpu",
            compute_type="int8",
            download_root=str(WHISPER_CACHE_DIR),
        )
        _MODEL_CACHE[size] = model
        return model, size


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
    res = subprocess.run(cmd, capture_output=True, text=True)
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
            beam_size=5,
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
        clip.rendered_url = None
        if source.detected_language in ("", "auto", "en") and detected_lang:
            source.detected_language = detected_lang
    return meta
