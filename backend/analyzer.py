"""AI highlight detection using real audio energy envelope scoring & transcript generation."""

from __future__ import annotations

import uuid
from typing import Optional
import numpy as np

from .captions import CAPTION_PRESETS, build_words_from_transcript
from .compliance import evaluate_compliance
from .config import get_runtime_settings
from .copywriter import generate_local_copy
from .models import ClipCategory, ClipSegment, HookConfig, LayoutMode, SourceMetadata, WatermarkConfig


def find_best_hook_window(
    waveform: list[float],
    source_duration: float,
    clip_start: float,
    clip_end: float,
    hook_duration: float = 3.0,
) -> tuple[float, float]:
    """Find the most engaging N-second slice inside [clip_start, clip_end].

    Returns (start_offset_relative_to_clip, clamped_hook_duration).
    When the clip is longer than 8s, skips the opening 2s so the teaser pulls
    a genuine peak moment from later in the clip instead of repeating 0-3s.
    """
    clip_dur = max(1.0, float(clip_end) - float(clip_start))
    h_dur = round(min(hook_duration, max(1.0, clip_dur * 0.45)), 2)
    if clip_dur <= h_dur + 0.5 or not waveform or source_duration <= 0:
        return 0.0, h_dur

    n_bins = len(waveform)
    sec_per_bin = source_duration / n_bins
    win_bins = max(1, int(round(h_dur / sec_per_bin)))

    # Avoid picking seconds 0..2 as the teaser if there's plenty of clip left
    min_abs_start = clip_start + (2.0 if clip_dur > 8.0 else 0.0)
    max_abs_start = max(min_abs_start, clip_end - h_dur)

    i_start = max(0, min(n_bins - 1, int(min_abs_start / sec_per_bin)))
    i_end = max(i_start + 1, min(n_bins, int(np.ceil(max_abs_start / sec_per_bin)) + win_bins))

    best_idx = i_start
    best_score = -1.0
    wf = np.array(waveform, dtype=np.float32)

    last_candidate = max(i_start, i_end - win_bins)
    for i in range(i_start, last_candidate + 1):
        seg = wf[i : min(n_bins, i + win_bins)]
        if seg.size == 0:
            continue
        # Favor sharp peak energy + sustained loudness + dynamic punch
        score = 0.55 * float(np.max(seg)) + 0.30 * float(np.mean(seg)) + 0.15 * float(np.std(seg))
        if score > best_score:
            best_score = score
            best_idx = i

    abs_start = best_idx * sec_per_bin
    rel_offset = max(0.0, min(round(clip_dur - h_dur, 2), round(abs_start - clip_start, 2)))
    return rel_offset, h_dur


DEMO_TRANSCRIPTS: list[tuple[str, ClipCategory, str, str]] = [
    (
        "Insane 1v3 Endgame Clutch",
        "Clutch",
        "Strong opening tension, sharp audio surge at 11s, clean payoff inside 18 seconds.",
        "Wait stop everything watch this angle! Two pushing left right now. No way I just hit that! One more on height... BOOM! Chat we actually just won that 1v3!",
    ),
    (
        "Instant Karma Timing Fail",
        "Funny",
        "Confident callout followed by immediate peak reaction laughter — high rewatch loop value.",
        "Bro trust me this is literally free points nobody even checks this corner! Wait wait wait what just happened?! Why did I even jump off the map! Chat clip that immediately!",
    ),
    (
        "Spicy Streamer Hot Take",
        "Hot Take",
        "Polarizing statement in first 2 seconds drives comment debate and saves on Reels & Shorts.",
        "Unpopular opinion and chat might hate me for this. Half the new meta weapons take zero skill right now. Tell me I am wrong in the comments because everyone knows it is true!",
    ),
    (
        "Chat Completely Lost It",
        "Reaction",
        "Highest loudness spike in the stream with rapid pacing ideal for viral vertical hook.",
        "Hold on check the scoreboard right now! Did you actually see what he just pulled off live?! I cannot believe my eyes! Chat is moving so fast right now this is peak content!",
    ),
]

GENERIC_HIGHLIGHT_SCRIPTS: list[tuple[str, ClipCategory, str]] = [
    (
        "Peak Reaction Moment",
        "Reaction",
        "Major audio energy spike detected — strong emotional inflection ideal for first 3-second hook.",
    ),
    (
        "High-Energy Highlight",
        "Clutch",
        "Sustained loudness rise with sharp peak indicating climax or high-stakes action.",
    ),
    (
        "Viral Moment Candidate",
        "Funny",
        "Distinct volume shift & pacing contrast that performs well for loopable Shorts/Reels.",
    ),
    (
        "Debate / Commentary Hook",
        "Hot Take",
        "Energetic vocal cadence window suitable for caption-led storytelling.",
    ),
    (
        "Finale Clip Highlight",
        "Peak Moment",
        "Closing energy surge with strong audience retention potential.",
    ),
]


async def detect_highlights(
    source: SourceMetadata,
    clip_count: Optional[int] = None,
    min_clip_sec: int = 14,
    max_clip_sec: int = 38,
    layout: LayoutMode = "split",
    auto_transcribe: bool = True,
) -> list[ClipSegment]:
    """Detect all top non-overlapping highlight windows with viral potential from the source waveform."""
    duration = max(10.0, source.duration)
    wf = np.array(source.waveform if source.waveform else [0.25] * 120, dtype=np.float32)
    n_bins = len(wf)
    sec_per_bin = duration / n_bins
    default_wm_text = str(get_runtime_settings().get("watermark_channel_name") or "").strip()

    # For very short videos, emit one full highlight clip
    if duration <= max_clip_sec:
        target_dur = round(duration, 2)
        windows = [(0.0, target_dur, 0.92)]
    else:
        if clip_count is None:
            target_dur = float(min(max_clip_sec, max(min_clip_sec, 22.0)))
            if duration < target_dur * 2:
                target_dur = float(max(min_clip_sec, min(target_dur, duration / 2.0)))
        else:
            target_dur = float(min(max_clip_sec, max(min_clip_sec, min(20.0, duration / max(2, clip_count)))))

        if source.source_type == "demo" and duration >= 74:
            # Anchor near our real synthesized audio peaks while still computing real scores
            win_len = 16.5
            centers = [11.0, 30.0, 49.0, 67.0]
            demo_centers = centers if clip_count is None else centers[:clip_count]
            windows = []
            for c in demo_centers:
                s = max(0.0, round(c - win_len * 0.45, 2))
                e = min(duration, round(s + win_len, 2))
                i0 = int(s / sec_per_bin)
                i1 = max(i0 + 1, int(e / sec_per_bin))
                score = float(np.max(wf[i0:i1]))
                windows.append((s, e, score))
        else:
            # General sliding-window peak finder combining mean energy + local spike contrast
            win_bins = max(1, int(round(target_dur / sec_per_bin)))
            scores = np.zeros(max(1, n_bins - win_bins + 1), dtype=np.float32)
            for i in range(len(scores)):
                seg = wf[i : i + win_bins]
                scores[i] = 0.55 * float(np.max(seg)) + 0.35 * float(np.mean(seg)) + 0.10 * float(np.std(seg))

            # Non-maximum suppression across the entire video
            order = np.argsort(scores)[::-1]
            chosen: list[tuple[int, float]] = []
            min_gap_bins = max(1, win_bins) if clip_count is None else max(2, int(win_bins * 0.78))
            peak_score = float(np.max(scores)) if len(scores) else 0.5
            viral_floor = max(0.32, peak_score * 0.50)
            min_guaranteed = min(3, max(1, int(duration // max(target_dur, 1.0))))
            max_auto_clips = 60

            for idx in order:
                if any(abs(int(idx) - c_idx) < min_gap_bins for c_idx, _ in chosen):
                    continue
                sc = float(scores[idx])
                if clip_count is None and len(chosen) >= min_guaranteed and sc < viral_floor:
                    break
                chosen.append((int(idx), sc))
                if clip_count is not None and len(chosen) >= clip_count:
                    break
                if clip_count is None and len(chosen) >= max_auto_clips:
                    break

            chosen.sort(key=lambda x: x[0])
            windows = []
            for idx, sc in chosen:
                s = round(idx * sec_per_bin, 2)
                e = round(min(duration, s + target_dur), 2)
                if e - s < max(5.0, min_clip_sec * 0.6):
                    s = max(0.0, round(e - target_dur, 2))
                windows.append((s, e, sc))

    default_style = CAPTION_PRESETS["hormozi_pop"]["style"].model_copy(deep=True)
    clips: list[ClipSegment] = []

    for idx, (s, e, raw_score) in enumerate(windows):
        dur = round(e - s, 2)
        energy_pct = int(min(99, max(58, round(raw_score * 96))))
        hook_pct = int(min(98, max(64, energy_pct - 2 + (idx % 3) * 3)))
        virality = int(min(99, max(72, round(0.5 * energy_pct + 0.5 * hook_pct + (2 if dur <= 30 else 0)))))

        if source.source_type == "demo" and idx < len(DEMO_TRANSCRIPTS):
            title, category, reason, transcript = DEMO_TRANSCRIPTS[idx]
            words = build_words_from_transcript(transcript, dur)
        else:
            title, category, reason = GENERIC_HIGHLIGHT_SCRIPTS[idx % len(GENERIC_HIGHLIGHT_SCRIPTS)]
            title = f"{title} #{idx + 1}"
            transcript = ""
            words = []
            if auto_transcribe and source.has_audio:
                try:
                    from .config import PROJECTS_DIR
                    from .transcriber import is_whisper_installed, transcribe_audio_slice

                    if is_whisper_installed():
                        src_path = PROJECTS_DIR / source.project_id / source.filename
                        tr_text, tr_words, tr_lang, _ = transcribe_audio_slice(
                            source_path=src_path,
                            start=s,
                            duration=dur,
                        )
                        if tr_text and tr_words:
                            transcript = tr_text
                            words = tr_words
                            if source.detected_language in ("", "auto", "en") and tr_lang:
                                source.detected_language = tr_lang
                except Exception:
                    transcript = ""
                    words = []

            if not transcript:
                transcript = (
                    f"No auto-captions yet — click 'Auto-Caption (Whisper)' in the Captions tab "
                    f"to listen to {source.streamer_name}'s audio automatically, or paste text here."
                )
                words = build_words_from_transcript(transcript, dur)
        copy_pack = generate_local_copy(
            streamer_name=source.streamer_name,
            category=category,
            transcript=transcript,
            source_title=source.title,
            tone="hype" if category in ("Clutch", "Reaction") else ("debate" if category == "Hot Take" else "funny"),
            language=source.detected_language,
        )
        hook_offset, hook_dur = find_best_hook_window(source.waveform, duration, s, e, 3.0)
        hook_cfg = HookConfig(
            enabled=True,
            start_offset=hook_offset,
            duration=hook_dur,
            label=copy_pack.hook_text[:52],
            flash_transition=True,
        )
        wm_cfg = WatermarkConfig(
            enabled=True,
            text=default_wm_text,
        )

        style_copy = default_style.model_copy(deep=True)
        # Vary preset slightly across demo clips to showcase prompt styles immediately
        if source.source_type == "demo":
            preset_cycle = ["hormozi_pop", "fire_drama", "neon_clutch", "mrbeast_green"]
            preset_key = preset_cycle[idx % len(preset_cycle)]
            style_copy = CAPTION_PRESETS[preset_key]["style"].model_copy(deep=True)

        clip = ClipSegment(
            id=f"clip_{uuid.uuid4().hex[:6]}",
            title=title,
            category=category,
            start=s,
            end=e,
            duration=dur,
            virality_score=virality,
            hook_strength=hook_pct,
            audio_energy=energy_pct,
            reason=reason,
            layout=layout,
            transcript=transcript,
            words=words,
            style=style_copy,
            copy_pack=copy_pack,
            hook=hook_cfg,
            watermark=wm_cfg,
        )
        clip.compliance = evaluate_compliance(clip, source)
        clips.append(clip)

    # Sort descending by virality score so best clip is featured first
    clips.sort(key=lambda c: c.virality_score, reverse=True)
    return clips
