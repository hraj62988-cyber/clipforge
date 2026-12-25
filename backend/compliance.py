"""YouTube Shorts & Instagram Reels compliance validator and auto-fixer."""

from __future__ import annotations

import re
from .models import ClipSegment, ComplianceCheckItem, ComplianceReport, SourceMetadata


PROFANITY_PATTERNS = [
    r"\bfuck\w*\b",
    r"\bshit\w*\b",
    r"\bbitch\w*\b",
    r"\basshole\b",
    r"\bdickhead\b",
    r"\bmotherfuck\w*\b",
]

SPAM_PATTERNS = [
    r"sub\s*4\s*sub",
    r"follow\s*4\s*follow",
    r"free\s*robux",
    r"free\s*vbucks",
    r"link\s*in\s*bio\s*for\s*money",
    r"100%\s*guaranteed",
]


def _extract_hashtags(text: str) -> list[str]:
    return re.findall(r"#[A-Za-z0-9_]+", text or "")


def _find_matches(text: str, patterns: list[str]) -> list[str]:
    found: list[str] = []
    for pat in patterns:
        for m in re.findall(pat, text or "", flags=re.IGNORECASE):
            low = m.lower()
            if low not in found:
                found.append(low)
    return found


def evaluate_compliance(clip: ClipSegment, source: SourceMetadata) -> ComplianceReport:
    """Validate technical specs, UI safe zones, metadata limits, and platform policy checks."""
    checks: list[ComplianceCheckItem] = []

    dur = round(clip.end - clip.start, 2)
    # 1. Technical — Output format
    checks.append(
        ComplianceCheckItem(
            id="output_format",
            platform="both",
            category="technical",
            label="9:16 Vertical Export (1080×1920, H.264/AAC)",
            status="pass",
            detail=f"Renderer outputs 1080×1920 H.264 (yuv420p) + AAC 48kHz audio using '{clip.layout}' framing.",
        )
    )

    # 2. Technical — YouTube Shorts Duration (supports up to 180s since Oct 2024; <=60s optimal)
    if dur <= 60:
        checks.append(
            ComplianceCheckItem(
                id="yt_duration",
                platform="youtube",
                category="technical",
                label="YouTube Shorts Duration",
                status="pass",
                detail=f"{dur:.1f}s — optimal Shorts length (under 60s sweet spot for retention & Content ID).",
            )
        )
    elif dur <= 180:
        checks.append(
            ComplianceCheckItem(
                id="yt_duration",
                platform="youtube",
                category="technical",
                label="YouTube Shorts Duration",
                status="warn",
                detail=f"{dur:.1f}s — allowed (up to 180s), but clips under 60s avoid stricter claimed-music blocks and retain better.",
                auto_fixable=True,
            )
        )
    else:
        checks.append(
            ComplianceCheckItem(
                id="yt_duration",
                platform="youtube",
                category="technical",
                label="YouTube Shorts Duration",
                status="fail",
                detail=f"{dur:.1f}s exceeds YouTube Shorts 3-minute (180s) maximum.",
                auto_fixable=True,
            )
        )

    # 3. Technical — Instagram Reels Duration (<=90s best for non-ad algorithmic reach, up to 180s)
    if dur <= 90:
        checks.append(
            ComplianceCheckItem(
                id="ig_duration",
                platform="instagram",
                category="technical",
                label="Instagram Reels Duration",
                status="pass",
                detail=f"{dur:.1f}s — complies with Instagram Reels discovery & remix limits (≤90s ideal).",
            )
        )
    elif dur <= 180:
        checks.append(
            ComplianceCheckItem(
                id="ig_duration",
                platform="instagram",
                category="technical",
                label="Instagram Reels Duration",
                status="warn",
                detail=f"{dur:.1f}s — exceeds 90s recommendation; shorter Reels typically get stronger non-follower reach.",
                auto_fixable=True,
            )
        )
    else:
        checks.append(
            ComplianceCheckItem(
                id="ig_duration",
                platform="instagram",
                category="technical",
                label="Instagram Reels Duration",
                status="fail",
                detail=f"{dur:.1f}s exceeds Instagram Reels 3-minute (180s) maximum.",
                auto_fixable=True,
            )
        )

    # 4. Technical — Audio presence
    checks.append(
        ComplianceCheckItem(
            id="audio_track",
            platform="both",
            category="technical",
            label="Audio Track & Loudness Target",
            status="pass" if source.has_audio else "warn",
            detail=(
                "Audio stream detected — renderer normalizes loudness to -14 LUFS for Shorts & Reels."
                if source.has_audio
                else "No audio track detected; add commentary or licensed sound before posting."
            ),
        )
    )

    # 5. Safe Zone — Caption vertical placement
    y_pct = clip.style.position_y_pct
    if 20 <= y_pct <= 74:
        checks.append(
            ComplianceCheckItem(
                id="caption_safe_zone",
                platform="both",
                category="safe_zone",
                label="UI Safe Zone Clearance",
                status="pass",
                detail=f"Captions at {y_pct}% height stay clear of top search bars and bottom Shorts/Reels UI overlays.",
            )
        )
    else:
        checks.append(
            ComplianceCheckItem(
                id="caption_safe_zone",
                platform="both",
                category="safe_zone",
                label="UI Safe Zone Clearance",
                status="warn",
                detail=f"Captions at {y_pct}% height may overlap platform buttons/titles. Recommended: 22%–74%.",
                auto_fixable=True,
            )
        )

    # 6. Metadata — YouTube Title
    yt_title = clip.copy_pack.youtube_title.strip()
    if 10 <= len(yt_title) <= 100:
        has_shorts = "#shorts" in yt_title.lower() or "#shorts" in clip.copy_pack.youtube_description.lower()
        checks.append(
            ComplianceCheckItem(
                id="yt_title",
                platform="youtube",
                category="metadata",
                label="YouTube Title Length & #Shorts Tag",
                status="pass" if has_shorts else "warn",
                detail=(
                    f"{len(yt_title)}/100 chars with #Shorts included."
                    if has_shorts
                    else f"{len(yt_title)}/100 chars — add #Shorts in title or description for clear classification."
                ),
                auto_fixable=not has_shorts,
            )
        )
    else:
        checks.append(
            ComplianceCheckItem(
                id="yt_title",
                platform="youtube",
                category="metadata",
                label="YouTube Title Length",
                status="fail" if len(yt_title) > 100 or not yt_title else "warn",
                detail=f"Title is {len(yt_title)} chars (YouTube limit: 1–100 chars).",
                auto_fixable=True,
            )
        )

    # 7. Metadata — YouTube Description
    yt_desc = clip.copy_pack.youtube_description.strip()
    checks.append(
        ComplianceCheckItem(
            id="yt_description",
            platform="youtube",
            category="metadata",
            label="YouTube Description Limit",
            status="pass" if 20 <= len(yt_desc) <= 5000 else ("fail" if len(yt_desc) > 5000 else "warn"),
            detail=f"{len(yt_desc)}/5000 characters.",
            auto_fixable=len(yt_desc) > 5000,
        )
    )

    # 8. Metadata — Instagram Caption & Hashtag Hygiene
    ig_cap = clip.copy_pack.instagram_caption.strip()
    ig_tags = _extract_hashtags(ig_cap)
    if len(ig_cap) <= 2200 and len(ig_tags) <= 5:
        checks.append(
            ComplianceCheckItem(
                id="ig_caption",
                platform="instagram",
                category="metadata",
                label="Instagram Caption & Hashtag Hygiene",
                status="pass",
                detail=f"{len(ig_cap)}/2200 chars, {len(ig_tags)} hashtags (≤5 recommended by Instagram).",
            )
        )
    elif len(ig_cap) > 2200 or len(ig_tags) > 30:
        checks.append(
            ComplianceCheckItem(
                id="ig_caption",
                platform="instagram",
                category="metadata",
                label="Instagram Caption & Hashtags",
                status="fail",
                detail=f"{len(ig_cap)}/2200 chars, {len(ig_tags)} hashtags (max 30 allowed).",
                auto_fixable=True,
            )
        )
    else:
        checks.append(
            ComplianceCheckItem(
                id="ig_caption",
                platform="instagram",
                category="metadata",
                label="Instagram Hashtag Count",
                status="warn",
                detail=f"{len(ig_tags)} hashtags found — trimming to 3–5 relevant tags improves Reels discovery.",
                auto_fixable=True,
            )
        )

    # 9. Policy — Profanity & Advertiser-Friendly Check
    combined_text = f"{clip.transcript} {yt_title} {yt_desc} {ig_cap}"
    profanity = _find_matches(combined_text, PROFANITY_PATTERNS)
    checks.append(
        ComplianceCheckItem(
            id="profanity",
            platform="both",
            category="policy",
            label="Profanity & Monetization Safety",
            status="warn" if profanity else "pass",
            detail=(
                f"Detected sensitive terms ({', '.join(profanity[:4])}). Consider bleeping or censoring captions for monetization."
                if profanity
                else "No flagged profanity detected in transcript or metadata."
            ),
            auto_fixable=bool(profanity),
        )
    )

    # 10. Policy — Spam / Engagement Bait Check
    spam_hits = _find_matches(f"{yt_title} {yt_desc} {ig_cap}", SPAM_PATTERNS)
    checks.append(
        ComplianceCheckItem(
            id="spam_policy",
            platform="both",
            category="policy",
            label="Anti-Spam & Authenticity",
            status="fail" if spam_hits else "pass",
            detail=(
                f"Flagged spam phrase(s): {', '.join(spam_hits)}."
                if spam_hits
                else "No engagement-bait or deceptive spam phrases detected."
            ),
        )
    )

    # 11. Policy — Reused Content / Streamer Attribution Credit
    streamer_low = (source.streamer_name or "").lower()
    has_credit = (
        ("credit" in yt_desc.lower() or "original" in yt_desc.lower() or (streamer_low and streamer_low in yt_desc.lower()))
        and ("credit" in ig_cap.lower() or (streamer_low and streamer_low in ig_cap.lower()))
    )
    checks.append(
        ComplianceCheckItem(
            id="attribution",
            platform="both",
            category="policy",
            label="Creator Credit & Reused Content Policy",
            status="pass" if has_credit else "warn",
            detail=(
                f"Original creator attribution for '{source.streamer_name}' is included on both platforms. "
                "Add original voiceover/reaction & confirm creator clipping permission before monetizing."
                if has_credit
                else f"Add original credit for '{source.streamer_name}' to both YouTube description and Instagram caption."
            ),
            auto_fixable=not has_credit,
        )
    )

    # 12. Policy — Copyright Audio Notice
    checks.append(
        ComplianceCheckItem(
            id="music_copyright",
            platform="both",
            category="policy",
            label="Background Music / DMCA Reminder",
            status="warn",
            detail=(
                "Live streams often play licensed music. Before uploading, mute/replace copyrighted tracks "
                "in YouTube Studio or Instagram Audio to avoid claims or blocks."
            ),
        )
    )

    def score_for(platform: str) -> tuple[int, bool]:
        relevant = [c for c in checks if c.platform in (platform, "both")]
        total_pts = 0
        has_fail = False
        for c in relevant:
            if c.status == "pass":
                total_pts += 100
            elif c.status == "warn":
                total_pts += 72
            else:
                total_pts += 25
                has_fail = True
        score = int(round(total_pts / max(1, len(relevant))))
        return score, (not has_fail and score >= 70)

    yt_score, yt_ready = score_for("youtube")
    ig_score, ig_ready = score_for("instagram")

    return ComplianceReport(
        youtube_score=yt_score,
        instagram_score=ig_score,
        youtube_ready=yt_ready,
        instagram_ready=ig_ready,
        checks=checks,
    )


def auto_fix_clip_compliance(clip: ClipSegment, source: SourceMetadata) -> ClipSegment:
    """Automatically fix common compliance issues (safe zone, duration cap, #Shorts, credit, hashtags, profanity)."""
    # 1. Trim duration to <= 59s optimal sweet spot
    if (clip.end - clip.start) > 59.0:
        clip.end = round(clip.start + 59.0, 2)
        clip.duration = round(clip.end - clip.start, 2)

    # 2. Clamp caption vertical position inside UI safe zone
    if clip.style.position_y_pct < 22:
        clip.style.position_y_pct = 24
    elif clip.style.position_y_pct > 74:
        clip.style.position_y_pct = 70

    # 3. Ensure YouTube title <= 100 chars and includes #Shorts
    title = clip.copy_pack.youtube_title.strip() or f"{source.streamer_name} Highlight #Shorts"
    if "#shorts" not in title.lower():
        if len(title) <= 91:
            title = f"{title} #Shorts"
        else:
            title = f"{title[:91].rstrip()} #Shorts"
    clip.copy_pack.youtube_title = title[:100]

    # 4. Ensure credit in YouTube description and trim to <= 4950 chars
    yt_desc = clip.copy_pack.youtube_description.strip()
    if source.streamer_name.lower() not in yt_desc.lower() or "credit" not in yt_desc.lower():
        yt_desc += (
            f"\n\nOriginal stream credit: {source.streamer_name}\n"
            "Edited highlight with custom captions and framing for commentary & entertainment."
        )
    clip.copy_pack.youtube_description = yt_desc[:4950]

    # 5. Trim Instagram hashtags to 5 max and add credit
    ig_cap = clip.copy_pack.instagram_caption.strip()
    tags = _extract_hashtags(ig_cap)
    if len(tags) > 5:
        keep = set(t.lower() for t in tags[:5])
        for t in tags[5:]:
            ig_cap = ig_cap.replace(t, "")
        ig_cap = re.sub(r"[ \t]{2,}", " ", ig_cap).strip()
        if not keep:
            ig_cap += "\n#shorts #reels"
    if source.streamer_name.lower() not in ig_cap.lower() or "credit" not in ig_cap.lower():
        ig_cap += f"\n\nCredit: {source.streamer_name} (edited highlight)"
    clip.copy_pack.instagram_caption = ig_cap[:2180]

    # 6. Mask profanity in captions/metadata
    def censor(text: str) -> str:
        out = text
        for pat in PROFANITY_PATTERNS:
            out = re.sub(pat, lambda m: m.group(0)[0] + "*" * (len(m.group(0)) - 1), out, flags=re.IGNORECASE)
        return out

    clip.copy_pack.youtube_title = censor(clip.copy_pack.youtube_title)
    clip.copy_pack.youtube_description = censor(clip.copy_pack.youtube_description)
    clip.copy_pack.instagram_caption = censor(clip.copy_pack.instagram_caption)
    clip.transcript = censor(clip.transcript)
    for w in clip.words:
        w.word = censor(w.word)

    clip.compliance = evaluate_compliance(clip, source)
    return clip
