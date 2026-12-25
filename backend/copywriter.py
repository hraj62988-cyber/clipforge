"""Viral title, hook, description, and hashtag generator for YouTube Shorts & Instagram Reels."""

from __future__ import annotations

import json
import os
import re
from typing import Optional
import httpx

from .models import ClipCategory, CopyTone, ViralCopy


TONE_TEMPLATES: dict[CopyTone, dict] = {
    "hype": {
        "hooks": [
            "NOBODY saw this coming on {streamer}'s stream...",
            "Wait for the ending — {streamer} actually pulled this off!",
            "Chat completely LOST IT at this {category} moment",
            "How is {streamer} even real for this?!",
        ],
        "titles": [
            "{streamer} Couldn't Believe This {category} Moment! #Shorts",
            "Chat Lost It After {streamer} Pulled This Off #Shorts",
            "Wait Until The End of This {streamer} Clip! #Shorts",
        ],
    },
    "story": {
        "hooks": [
            "The exact second everything flipped live on {streamer}'s stream",
            "Everyone told {streamer} not to do it... then this happened",
            "From total silence to absolute chaos in 15 seconds",
        ],
        "titles": [
            "The Moment Everything Changed on {streamer}'s Stream #Shorts",
            "Why Everyone Is Talking About This {streamer} Clip #Shorts",
            "{streamer}'s Wildest Live Moment Yet #Shorts",
        ],
    },
    "debate": {
        "hooks": [
            "Was {streamer} right here or completely out of line?",
            "Chat is split 50/50 on this take — who's right?",
            "Unpopular opinion? {streamer} didn't hold back at all",
        ],
        "titles": [
            "Did {streamer} Go Too Far With This Take? #Shorts",
            "Chat Can't Agree On This {streamer} Moment #Shorts",
            "Was {streamer} Right Or Wrong Here? #Shorts",
        ],
    },
    "funny": {
        "hooks": [
            "I actually can't breathe watching {streamer}'s reaction here",
            "Bro really thought he had it for two full seconds",
            "Peak {streamer} comedy right before everything exploded",
        ],
        "titles": [
            "{streamer}'s Funniest Live Fail Ever #Shorts",
            "This {streamer} Reaction Broke The Entire Chat #Shorts",
            "Try Not To Laugh At This {streamer} Clip #Shorts",
        ],
    },
    "informative": {
        "hooks": [
            "Notice the tiny detail {streamer} used to pull this off",
            "Breakdown: why this live stream play actually worked",
            "3 seconds of timing that turned this clip viral",
        ],
        "titles": [
            "How {streamer} Pulled Off This {category} Play #Shorts",
            "The Smart Move You Missed In {streamer}'s Clip #Shorts",
            "Why This {streamer} Moment Went Viral #Shorts",
        ],
    },
}

CATEGORY_TAGS: dict[str, list[str]] = {
    "Clutch": ["gaming", "clutch", "fps", "proplay", "twitchclips"],
    "Funny": ["funny", "comedy", "fails", "streamfails", "reactions"],
    "Reaction": ["reaction", "viral", "livestream", "trending", "caughtoncam"],
    "Hot Take": ["hottake", "debate", "podcast", "opinion", "commentary"],
    "Story": ["storytime", "irl", "streammoments", "viralclips", "highlights"],
    "Peak Moment": ["highlights", "viral", "livestream", "clips", "trending"],
}


def _slug_tag(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", name).lower() or "streamer"


def _extract_snippet(transcript: str, max_words: int = 12) -> str:
    words = transcript.strip().split()
    if not words:
        return "an unforgettable live moment"
    snippet = " ".join(words[:max_words])
    if len(words) > max_words:
        snippet += "..."
    return snippet


def generate_local_copy(
    streamer_name: str,
    category: ClipCategory,
    transcript: str,
    source_title: str = "",
    tone: CopyTone = "hype",
    custom_angle: Optional[str] = None,
) -> ViralCopy:
    """Fast, deterministic, compliance-ready viral metadata generator."""
    template = TONE_TEMPLATES.get(tone, TONE_TEMPLATES["hype"])
    streamer = streamer_name.strip() or "Featured Streamer"
    s_tag = _slug_tag(streamer)

    hooks = [
        h.format(streamer=streamer, category=category.lower())
        for h in template["hooks"]
    ]
    if custom_angle:
        hooks.insert(0, custom_angle.strip())

    raw_title = template["titles"][0].format(streamer=streamer, category=category)
    if custom_angle and len(custom_angle.strip()) <= 72:
        raw_title = f"{custom_angle.strip()} #Shorts"
    if len(raw_title) > 100:
        raw_title = raw_title[:92].rstrip() + " #Shorts"

    snippet = _extract_snippet(transcript, 14)
    credit = f"Original stream credit: {streamer}"
    if source_title:
        credit += f" — \"{source_title[:70]}\""

    transformative_note = (
        "Edited highlight with custom pacing, dynamic captions, visual framing, "
        "and reaction context for commentary and entertainment purposes."
    )

    cat_tags = CATEGORY_TAGS.get(category, CATEGORY_TAGS["Peak Moment"])
    hashtags = [
        f"#{s_tag}",
        "#shorts",
        "#reels",
        f"#{cat_tags[0]}",
        f"#{cat_tags[1]}",
        "#twitchclips",
        "#livestream",
        "#viral",
    ]
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique_hashtags: list[str] = []
    for tag in hashtags:
        low = tag.lower()
        if low not in seen:
            seen.add(low)
            unique_hashtags.append(tag)

    yt_desc = (
        f"{hooks[0]}\n\n"
        f"Highlight line: \"{snippet}\"\n\n"
        f"What would you have done here? Drop your take in the comments.\n\n"
        f"—\n"
        f"{credit}\n"
        f"{transformative_note}\n\n"
        f"{' '.join(unique_hashtags[:6])}"
    )

    # Instagram Reels recommends concise hook + CTA + up to 5 focused hashtags
    ig_hashtags = [f"#{s_tag}", f"#{cat_tags[0]}", "#reels", "#livestream", "#viralclips"]
    ig_caption = (
        f"{hooks[0]}\n\n"
        f"\"{snippet}\"\n\n"
        f"Rate this moment 1–10 below 👇\n\n"
        f"Credit: {streamer} (edited highlight w/ captions & commentary)\n\n"
        f"{' '.join(ig_hashtags)}"
    )

    yt_tags = [
        streamer,
        f"{streamer} clips",
        f"{streamer} highlights",
        category.lower(),
        "shorts",
        "live stream highlights",
        *cat_tags[:3],
    ]

    return ViralCopy(
        tone=tone,
        hook_text=hooks[0],
        hook_options=hooks[:4],
        youtube_title=raw_title,
        youtube_description=yt_desc[:4900],
        youtube_tags=yt_tags[:12],
        instagram_caption=ig_caption[:2150],
        hashtags=unique_hashtags,
        streamer_credit=credit,
        transformative_note=transformative_note,
    )


async def generate_viral_copy(
    streamer_name: str,
    category: ClipCategory,
    transcript: str,
    source_title: str = "",
    tone: CopyTone = "hype",
    custom_angle: Optional[str] = None,
) -> ViralCopy:
    """Generate viral copy using Gemini/OpenAI if configured, else high-quality local engine."""
    base = generate_local_copy(
        streamer_name=streamer_name,
        category=category,
        transcript=transcript,
        source_title=source_title,
        tone=tone,
        custom_angle=custom_angle,
    )

    gemini_key = os.getenv("GEMINI_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")

    prompt = (
        "You are a viral YouTube Shorts & Instagram Reels producer. "
        "Generate compliant, high-retention metadata for a live stream highlight clip. "
        "Return strict JSON with keys: hook_text, hook_options (array of 4), youtube_title (<=95 chars, include #Shorts), "
        "youtube_description (include original streamer credit and transformative note), "
        "instagram_caption (<=1500 chars, <=5 hashtags, include credit), hashtags (array of 6-8), youtube_tags (array of 8).\n"
        "Avoid clickbait lies, profanity, or copyright-violating claims.\n"
        f"Streamer: {streamer_name}\nCategory: {category}\nTone: {tone}\n"
        f"Custom angle: {custom_angle or 'none'}\nSource title: {source_title}\n"
        f"Transcript: {transcript[:1200]}"
    )

    if gemini_key:
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"gemini-2.0-flash:generateContent?key={gemini_key}"
            )
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    url,
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json"},
                    },
                )
                if resp.status_code == 200:
                    data = resp.json()
                    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = json.loads(raw_text)
                    return ViralCopy(
                        tone=tone,
                        hook_text=str(parsed.get("hook_text", base.hook_text)),
                        hook_options=list(parsed.get("hook_options", base.hook_options))[:4],
                        youtube_title=str(parsed.get("youtube_title", base.youtube_title))[:100],
                        youtube_description=str(parsed.get("youtube_description", base.youtube_description))[:4900],
                        youtube_tags=list(parsed.get("youtube_tags", base.youtube_tags))[:15],
                        instagram_caption=str(parsed.get("instagram_caption", base.instagram_caption))[:2150],
                        hashtags=list(parsed.get("hashtags", base.hashtags))[:12],
                        streamer_credit=base.streamer_credit,
                        transformative_note=base.transformative_note,
                    )
        except Exception:
            pass

    if openai_key:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {openai_key}"},
                    json={
                        "model": "gpt-4o-mini",
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                if resp.status_code == 200:
                    content = resp.json()["choices"][0]["message"]["content"]
                    parsed = json.loads(content)
                    return ViralCopy(
                        tone=tone,
                        hook_text=str(parsed.get("hook_text", base.hook_text)),
                        hook_options=list(parsed.get("hook_options", base.hook_options))[:4],
                        youtube_title=str(parsed.get("youtube_title", base.youtube_title))[:100],
                        youtube_description=str(parsed.get("youtube_description", base.youtube_description))[:4900],
                        youtube_tags=list(parsed.get("youtube_tags", base.youtube_tags))[:15],
                        instagram_caption=str(parsed.get("instagram_caption", base.instagram_caption))[:2150],
                        hashtags=list(parsed.get("hashtags", base.hashtags))[:12],
                        streamer_credit=base.streamer_credit,
                        transformative_note=base.transformative_note,
                    )
        except Exception:
            pass

    return base
