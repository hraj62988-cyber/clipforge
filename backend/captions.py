"""Viral caption presets, natural-language style prompt parser, and ASS/SRT exporters."""

from __future__ import annotations

import re
from typing import Optional
from .models import SubtitleStyle, WordToken


CAPTION_PRESETS: dict[str, dict] = {
    "hormozi_pop": {
        "id": "hormozi_pop",
        "name": "Hormozi Pop",
        "description": "Bold uppercase white with electric yellow active word, heavy black stroke, pop scale",
        "style": SubtitleStyle(
            preset_id="hormozi_pop",
            style_prompt=(
                "Bold uppercase white text with electric yellow active word, "
                "heavy black outline, pop scale animation, 3 words per line, lower-center safe zone"
            ),
            font_family="Anton",
            font_size=76,
            primary_color="#FFFFFF",
            accent_color="#FACC15",
            outline_color="#000000",
            outline_width=7,
            shadow_depth=3,
            casing="upper",
            animation="pop",
            words_per_line=3,
            position_y_pct=68,
            box_bg=False,
            emphasis_emoji=True,
        ),
    },
    "neon_clutch": {
        "id": "neon_clutch",
        "name": "Neon Clutch",
        "description": "High-energy gaming captions with cyan active highlight and crisp impact font",
        "style": SubtitleStyle(
            preset_id="neon_clutch",
            style_prompt=(
                "Gaming impact style, uppercase white with neon cyan active word, "
                "thick black border, bounce animation, 3 words per line"
            ),
            font_family="Oswald",
            font_size=74,
            primary_color="#FFFFFF",
            accent_color="#22D3EE",
            outline_color="#0A0A0F",
            outline_width=7,
            shadow_depth=4,
            casing="upper",
            animation="bounce",
            words_per_line=3,
            position_y_pct=66,
            box_bg=False,
            emphasis_emoji=True,
        ),
    },
    "mrbeast_green": {
        "id": "mrbeast_green",
        "name": "Beast Lime",
        "description": "Chunky all-caps with vibrant emerald-lime emphasis for reactions & challenges",
        "style": SubtitleStyle(
            preset_id="mrbeast_green",
            style_prompt=(
                "MrBeast style chunky uppercase white captions with bright lime green active word, "
                "heavy dark outline, fast pop, 2 words per line"
            ),
            font_family="Montserrat",
            font_size=78,
            primary_color="#FFFFFF",
            accent_color="#4ADE80",
            outline_color="#000000",
            outline_width=8,
            shadow_depth=3,
            casing="upper",
            animation="pop",
            words_per_line=2,
            position_y_pct=65,
            box_bg=False,
            emphasis_emoji=True,
        ),
    },
    "fire_drama": {
        "id": "fire_drama",
        "name": "Fire Debate",
        "description": "Hot coral-red keyword punch for spicy takes, debates, and stream drama",
        "style": SubtitleStyle(
            preset_id="fire_drama",
            style_prompt=(
                "Dramatic debate style, bold uppercase with bright red active word, "
                "black pill background, karaoke highlight, 4 words per line"
            ),
            font_family="Bebas Neue",
            font_size=82,
            primary_color="#F8FAFC",
            accent_color="#FB7185",
            outline_color="#000000",
            outline_width=4,
            shadow_depth=2,
            casing="upper",
            animation="karaoke",
            words_per_line=4,
            position_y_pct=67,
            box_bg=True,
            box_color="#09090B",
            box_opacity=0.72,
            emphasis_emoji=False,
        ),
    },
    "clean_studio": {
        "id": "clean_studio",
        "name": "Clean Studio",
        "description": "Sleek title-case captions in a subtle translucent dark bar for story clips",
        "style": SubtitleStyle(
            preset_id="clean_studio",
            style_prompt=(
                "Minimal clean title case captions, soft amber highlight, dark translucent box, "
                "smooth fade animation, 5 words per line, safe zone friendly"
            ),
            font_family="Poppins",
            font_size=56,
            primary_color="#F3F4F6",
            accent_color="#FBBF24",
            outline_color="#111827",
            outline_width=2,
            shadow_depth=1,
            casing="title",
            animation="fade",
            words_per_line=5,
            position_y_pct=70,
            box_bg=True,
            box_color="#0F172A",
            box_opacity=0.68,
            emphasis_emoji=False,
        ),
    },
    "karaoke_gold": {
        "id": "karaoke_gold",
        "name": "Karaoke Gold",
        "description": "Smooth gold word-by-word fill ideal for podcasts, IRL streams, and commentary",
        "style": SubtitleStyle(
            preset_id="karaoke_gold",
            style_prompt=(
                "Smooth karaoke word highlight in warm gold over crisp white text, "
                "medium stroke, 4 words per line, center-lower position"
            ),
            font_family="Poppins",
            font_size=64,
            primary_color="#FFFFFF",
            accent_color="#F59E0B",
            outline_color="#000000",
            outline_width=5,
            shadow_depth=2,
            casing="original",
            animation="karaoke",
            words_per_line=4,
            position_y_pct=68,
            box_bg=False,
            emphasis_emoji=False,
        ),
    },
}

COLOR_MAP = {
    "yellow": "#FACC15",
    "electric yellow": "#FDE047",
    "gold": "#F59E0B",
    "amber": "#FBBF24",
    "red": "#EF4444",
    "coral": "#FB7185",
    "rose": "#F43F5E",
    "crimson": "#DC2626",
    "green": "#22C55E",
    "lime": "#4ADE80",
    "emerald": "#10B981",
    "neon green": "#39FF14",
    "cyan": "#22D3EE",
    "blue": "#38BDF8",
    "ice blue": "#7DD3FC",
    "electric blue": "#00D4FF",
    "orange": "#FB923C",
    "white": "#FFFFFF",
    "black": "#000000",
    "pink": "#F472B6",
    "silver": "#E2E8F0",
    "cream": "#FEF3C7",
}

FONT_KEYWORDS = {
    "anton": "Anton",
    "impact": "Anton",
    "hormozi": "Anton",
    "bebas": "Bebas Neue",
    "oswald": "Oswald",
    "gaming": "Oswald",
    "montserrat": "Montserrat",
    "mrbeast": "Montserrat",
    "chunky": "Montserrat",
    "poppins": "Poppins",
    "clean": "Poppins",
    "minimal": "Poppins",
    "modern": "Poppins",
}

EMOJI_KEYWORDS = {
    "win": "🔥",
    "clutch": "🔥",
    "insane": "🤯",
    "crazy": "🤯",
    "bro": "💀",
    "no way": "😱",
    "unbelievable": "😱",
    "laugh": "😂",
    "funny": "😂",
    "wait": "👀",
    "watch": "👀",
    "money": "💰",
    "chat": "💬",
    "boom": "💥",
    "dead": "💀",
    "king": "👑",
    "goat": "🐐",
}


def list_presets() -> list[dict]:
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "description": p["description"],
            "style": p["style"].model_dump(),
        }
        for p in CAPTION_PRESETS.values()
    ]


def parse_style_prompt(prompt: str, preset_id: Optional[str] = None) -> SubtitleStyle:
    """Convert a natural-language subtitle style prompt into concrete style parameters."""
    if preset_id and preset_id in CAPTION_PRESETS:
        base = CAPTION_PRESETS[preset_id]["style"].model_copy(deep=True)
        base.style_prompt = prompt or base.style_prompt
    else:
        base = CAPTION_PRESETS["hormozi_pop"]["style"].model_copy(deep=True)
        base.style_prompt = prompt.strip() or base.style_prompt
        base.preset_id = "custom"

    text = (prompt or "").lower()
    if not text:
        return base

    # Check preset references inside prompt
    if "hormozi" in text:
        base = CAPTION_PRESETS["hormozi_pop"]["style"].model_copy(deep=True)
    elif "mrbeast" in text or "beast" in text:
        base = CAPTION_PRESETS["mrbeast_green"]["style"].model_copy(deep=True)
    elif "neon" in text and ("cyan" in text or "gaming" in text):
        base = CAPTION_PRESETS["neon_clutch"]["style"].model_copy(deep=True)
    elif "minimal" in text or "clean" in text:
        base = CAPTION_PRESETS["clean_studio"]["style"].model_copy(deep=True)
    elif "karaoke" in text:
        base = CAPTION_PRESETS["karaoke_gold"]["style"].model_copy(deep=True)

    base.style_prompt = prompt.strip()
    if preset_id and preset_id in CAPTION_PRESETS:
        base.preset_id = preset_id
    else:
        base.preset_id = "custom"

    # Font detection
    for kw, font_name in FONT_KEYWORDS.items():
        if kw in text:
            base.font_family = font_name
            break

    # Explicit hex colors if user passed them
    hex_matches = re.findall(r"#[0-9a-fA-F]{6}", prompt)
    if hex_matches:
        base.accent_color = hex_matches[0].upper()
        if len(hex_matches) >= 2:
            base.primary_color = hex_matches[1].upper()
    else:
        # Match longest color phrases first for active/highlight word
        for name in sorted(COLOR_MAP.keys(), key=len, reverse=True):
            if name in ("black", "white"):
                continue
            if name in text:
                base.accent_color = COLOR_MAP[name]
                break

    if "cream text" in text or "cream base" in text:
        base.primary_color = "#FEF3C7"
    elif "yellow text" in text and "active" not in text.split("yellow")[0][-16:]:
        base.primary_color = "#FACC15"
    elif "white text" in text or "white caption" in text:
        base.primary_color = "#FFFFFF"

    # Casing
    if any(k in text for k in ("uppercase", "all caps", "all-caps", "caps")):
        base.casing = "upper"
    elif "lowercase" in text or "lower case" in text:
        base.casing = "lower"
    elif "title case" in text or "capitalize" in text:
        base.casing = "title"
    elif "normal case" in text or "sentence case" in text:
        base.casing = "original"

    # Animation
    if "karaoke" in text:
        base.animation = "karaoke"
    elif "bounce" in text or "jump" in text:
        base.animation = "bounce"
    elif "fade" in text or "smooth" in text or "subtle" in text:
        base.animation = "fade"
    elif "static" in text or "no animation" in text:
        base.animation = "static"
    elif "pop" in text or "punch" in text or "zoom" in text:
        base.animation = "pop"

    # Words per line
    wpl_match = re.search(r"(\d)\s*words?\s*(?:per\s*line|at\s*a\s*time|max)?", text)
    if wpl_match:
        base.words_per_line = max(1, min(7, int(wpl_match.group(1))))
    elif "single word" in text or "one word" in text:
        base.words_per_line = 1
    elif "two word" in text:
        base.words_per_line = 2
    elif "three word" in text:
        base.words_per_line = 3
    elif "four word" in text:
        base.words_per_line = 4

    # Size
    if any(k in text for k in ("huge", "massive", "giant", "extra large", "xl")):
        base.font_size = 86
    elif any(k in text for k in ("big", "large", "bold")):
        base.font_size = max(base.font_size, 74)
    elif any(k in text for k in ("small", "tiny", "compact", "subtle")):
        base.font_size = 52

    # Outline & Box background
    if any(k in text for k in ("no outline", "no stroke", "no border")):
        base.outline_width = 0
    elif any(k in text for k in ("heavy", "thick", "chunky", "strong outline")):
        base.outline_width = 8
    elif any(k in text for k in ("thin outline", "light stroke")):
        base.outline_width = 2

    if any(k in text for k in ("box", "pill", "background bar", "card", "translucent")):
        base.box_bg = True
        base.box_opacity = 0.72
    elif any(k in text for k in ("no box", "transparent bg", "no background")):
        base.box_bg = False

    # Position (use word boundaries so 'uppercase' never triggers 'upper')
    if any(k in text for k in ("above safe", "lower center", "lower-center", "safe zone")):
        base.position_y_pct = 68
    elif re.search(r"\b(?:middle|dead center|center screen)\b", text):
        base.position_y_pct = 50
    elif re.search(r"\b(?:bottom|lower)\b", text):
        base.position_y_pct = 72  # Still clamped inside Reels/Shorts safe zone
    elif re.search(r"\b(?:top|upper)\b", text):
        base.position_y_pct = 24

    # Emojis
    if "no emoji" in text or "without emoji" in text:
        base.emphasis_emoji = False
    elif "emoji" in text:
        base.emphasis_emoji = True

    return base


def apply_casing(text: str, casing: str) -> str:
    if casing == "upper":
        return text.upper()
    if casing == "lower":
        return text.lower()
    if casing == "title":
        return text.title()
    return text


def group_words_into_chunks(words: list[WordToken], words_per_line: int) -> list[list[WordToken]]:
    if not words:
        return []
    chunks: list[list[WordToken]] = []
    current: list[WordToken] = []
    for tok in words:
        current.append(tok)
        ends_sentence = tok.word.endswith(("!", "?", "."))
        if len(current) >= words_per_line or (ends_sentence and len(current) >= 2):
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


def _hex_to_ass_color(hex_color: str, alpha: int = 0) -> str:
    """Convert #RRGGBB to ASS &HAABBGGRR format (alpha 0=opaque, 255=transparent)."""
    c = hex_color.lstrip("#")
    if len(c) != 6:
        c = "FFFFFF"
    r, g, b = c[0:2], c[2:4], c[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _format_ass_time(seconds: float) -> str:
    sec = max(0.0, seconds)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    secs = sec % 60
    cs = int(round((secs - int(secs)) * 100))
    whole_sec = int(secs)
    if cs >= 100:
        cs = 0
        whole_sec += 1
    return f"{hours}:{minutes:02d}:{whole_sec:02d}.{cs:02d}"


def _format_srt_time(seconds: float) -> str:
    sec = max(0.0, seconds)
    hours = int(sec // 3600)
    minutes = int((sec % 3600) // 60)
    secs = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        ms = 0
        secs += 1
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _map_font_for_ffmpeg(font_family: str) -> str:
    """Map web preview font to installed system bold font on Windows, macOS, or Linux."""
    import sys

    if sys.platform == "win32":
        mapping = {
            "Anton": "Impact",
            "Bebas Neue": "Impact",
            "Oswald": "Arial Black",
            "Montserrat": "Arial Black",
            "Poppins": "Arial",
        }
        return mapping.get(font_family, "Impact")
    mapping = {
        "Anton": "DejaVu Sans",
        "Bebas Neue": "Liberation Sans",
        "Oswald": "Liberation Sans",
        "Montserrat": "DejaVu Sans",
        "Poppins": "Liberation Sans",
    }
    return mapping.get(font_family, "DejaVu Sans")


def generate_ass(words: list[WordToken], style: SubtitleStyle, play_res_x: int = 1080, play_res_y: int = 1920) -> str:
    """Generate a styled Advanced SubStation Alpha (.ass) subtitle file for FFmpeg burn-in."""
    primary = _hex_to_ass_color(style.primary_color, 0)
    accent = _hex_to_ass_color(style.accent_color, 0)
    outline = _hex_to_ass_color(style.outline_color, 0)
    if style.box_bg:
        alpha = int(round((1.0 - max(0.0, min(1.0, style.box_opacity))) * 255))
        back = _hex_to_ass_color(style.box_color, alpha)
        border_style = 3
        outline_w = max(8, style.outline_width + 6)
    else:
        back = _hex_to_ass_color("#000000", 128)
        border_style = 1
        outline_w = style.outline_width

    # Clamp position_y to avoid extreme edges; safe margin from top/bottom
    y_px = int(play_res_y * (style.position_y_pct / 100.0))
    font_name = _map_font_for_ffmpeg(style.font_family)
    # Slightly tune size for DejaVu Sans width on 1080px vertical canvas
    ass_font_size = int(round(style.font_size * 0.98))

    header = f"""[Script Info]
Title: ClipForge Viral Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: {play_res_x}
PlayResY: {play_res_y}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Viral,{font_name},{ass_font_size},{primary},{accent},{outline},{back},-1,0,0,0,100,100,1,0,{border_style},{outline_w},{style.shadow_depth},5,90,140,120,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    chunks = group_words_into_chunks(words, style.words_per_line)
    events: list[str] = []

    for chunk in chunks:
        if not chunk:
            continue
        if style.animation == "static":
            text = " ".join(apply_casing(tok.word, style.casing) for tok in chunk)
            text = text.replace("{", "").replace("}", "")
            start_t = _format_ass_time(chunk[0].start)
            end_t = _format_ass_time(max(chunk[-1].end, chunk[0].start + 0.25))
            pos_tag = f"{{\\an5\\pos({int(play_res_x * 0.48)},{y_px})}}"
            events.append(f"Dialogue: 0,{start_t},{end_t},Viral,,0,0,0,,{pos_tag}{text}")
            continue

        # Emit word-by-word active highlight events for crisp viral animation
        for idx, active_tok in enumerate(chunk):
            ev_start = active_tok.start
            ev_end = chunk[idx + 1].start if idx + 1 < len(chunk) else active_tok.end
            ev_end = max(ev_end, ev_start + 0.08)

            parts: list[str] = []
            for j, tok in enumerate(chunk):
                clean = apply_casing(tok.word, style.casing).replace("{", "").replace("}", "")
                if j == idx:
                    if style.animation == "pop":
                        parts.append(
                            f"{{\\c{accent}\\fscx114\\fscy114\\t(0,95,\\fscx103\\fscy103)}}{clean}{{\\c{primary}\\fscx100\\fscy100}}"
                        )
                    elif style.animation == "bounce":
                        parts.append(
                            f"{{\\c{accent}\\fscx116\\fscy116\\t(0,110,\\fscx100\\fscy100)}}{clean}{{\\c{primary}}}"
                        )
                    else:
                        parts.append(f"{{\\c{accent}}}{clean}{{\\c{primary}}}")
                else:
                    parts.append(clean)

            anim_prefix = f"{{\\an5\\pos({int(play_res_x * 0.48)},{y_px})}}"
            if style.animation == "fade" and idx == 0:
                anim_prefix += "{\\fad(120,0)}"
            line = anim_prefix + " ".join(parts)
            events.append(
                f"Dialogue: 0,{_format_ass_time(ev_start)},{_format_ass_time(ev_end)},Viral,,0,0,0,,{line}"
            )

    return header + "\n".join(events) + "\n"


def generate_srt(words: list[WordToken], style: SubtitleStyle) -> str:
    """Generate clean SRT subtitles matching the chunking & casing rules."""
    chunks = group_words_into_chunks(words, max(style.words_per_line, 3))
    lines: list[str] = []
    for i, chunk in enumerate(chunks, start=1):
        start_t = _format_srt_time(chunk[0].start)
        end_t = _format_srt_time(max(chunk[-1].end, chunk[0].start + 0.3))
        text = " ".join(apply_casing(t.word, style.casing) for t in chunk)
        lines.append(f"{i}\n{start_t} --> {end_t}\n{text}\n")
    return "\n".join(lines)


def build_words_from_transcript(transcript: str, duration: float) -> list[WordToken]:
    """Create evenly paced realistic word timestamps when editing transcript manually."""
    raw_words = [w for w in transcript.strip().split() if w]
    if not raw_words:
        return []
    safe_dur = max(1.0, duration - 0.3)
    # Weight longer words slightly more for natural speaking rhythm
    weights = [max(1.0, len(re.sub(r"[^a-zA-Z0-9]", "", w)) * 0.25 + 0.6) for w in raw_words]
    total_w = sum(weights)
    cursor = 0.15
    tokens: list[WordToken] = []
    for w, wt in zip(raw_words, weights):
        span = (wt / total_w) * safe_dur
        tokens.append(WordToken(word=w, start=round(cursor, 2), end=round(cursor + span, 2)))
        cursor += span
    return tokens
