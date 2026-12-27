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


LANGUAGE_LABELS: dict[str, str] = {
    "en": "English",
    "hi": "Hindi",
    "hinglish": "Hinglish (Hindi in Roman script mixed with natural English)",
    "es": "Spanish",
    "fr": "French",
    "pt": "Portuguese",
    "de": "German",
    "ar": "Arabic",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "id": "Indonesian",
}

HINGLISH_MARKERS = {
    "kya", "hai", "hain", "nhi", "nahi", "bhai", "yaar", "bro", "ka", "ki", "ke",
    "mein", "par", "liye", "wala", "wali", "bahut", "kaise", "dekho", "sunno",
    "arre", "op", "mast", "gaya", "gayi", "kardiya", "kar", "raha", "rahi", "tha",
    "thi", "hum", "tum", "mera", "tera", "uska", "sab", "ek", "bhi", "toh",
}

HINGLISH_TEMPLATES: dict[CopyTone, dict] = {
    "hype": {
        "hooks": [
            "Kisi ne nahi socha tha {streamer} ye kar dega!",
            "Last 3 second dekho — {streamer} ne sabko hila diya!",
            "Chat poori tarah pagal ho gayi is {category} moment pe!",
        ],
        "titles": [
            "{streamer} Ne Ye Kya Kar Diya?! {category} #Shorts",
            "Chat Pagal Ho Gayi — {streamer} OP Moment #Shorts",
            "End Tak Dekho! {streamer} Ka Craziest Clip #Shorts",
        ],
    },
    "story": {
        "hooks": [
            "Ek second mein poora game palat gaya {streamer} ke stream pe",
            "Sabne mana kiya tha {streamer} ko... phir ye hua",
        ],
        "titles": [
            "Wo Ek Second Jab Sab Badal Gaya | {streamer} #Shorts",
            "Har Koi Is {streamer} Clip Ki Baat Kar Raha Hai #Shorts",
        ],
    },
    "debate": {
        "hooks": [
            "Kya {streamer} yahan sahi tha ya galat?",
            "Chat 50/50 split hai — tumhara kya opinion hai?",
        ],
        "titles": [
            "Kya {streamer} Ne Zyada Bol Diya? #Shorts",
            "Sahi Ya Galat? {streamer} Hot Take #Shorts",
        ],
    },
    "funny": {
        "hooks": [
            "{streamer} ka ye reaction dekh ke hasi nahi rukegi",
            "Bro ko laga tha jeet gaya... phir twist dekho",
        ],
        "titles": [
            "{streamer} Ka Funniest Fail Ever #Shorts",
            "Hasi Rok Ke Dikhao — {streamer} Clip #Shorts",
        ],
    },
    "informative": {
        "hooks": [
            "Ye choti si trick notice karo jo {streamer} ne use ki",
            "3 second ki timing jisne ye clip viral bana diya",
        ],
        "titles": [
            "{streamer} Ne Ye {category} Kaise Nikala? #Shorts",
            "Wo Smart Move Jo Tumne Miss Kiya #Shorts",
        ],
    },
}

HINDI_TEMPLATES: dict[CopyTone, dict] = {
    "hype": {
        "hooks": [
            "किसी ने नहीं सोचा था {streamer} ये कर देगा!",
            "आख़िर तक देखो — {streamer} का सबसे खतरनाक {category} मोमेंट!",
        ],
        "titles": [
            "{streamer} ने ये क्या कर दिया?! {category} #Shorts",
            "चैट पागल हो गई — {streamer} वायरल क्लिप #Shorts",
        ],
    },
    "funny": {
        "hooks": [
            "{streamer} का ये रिएक्शन देख कर हंसी नहीं रुकेगी!",
        ],
        "titles": [
            "{streamer} का सबसे मज़ेदार मोमेंट #Shorts",
        ],
    },
}


def detect_language(text: str, hint: Optional[str] = None) -> str:
    """Detect video language from yt-dlp hint or Unicode/lexical cues."""
    if hint:
        cleaned = hint.strip().lower().split("-")[0].split("_")[0]
        if cleaned in LANGUAGE_LABELS:
            return cleaned
        if cleaned in ("eng", "english"):
            return "en"
        if cleaned in ("hin", "hindi"):
            return "hi"
        if cleaned in ("spa", "spanish"):
            return "es"
        if cleaned in ("por", "portuguese"):
            return "pt"
        if cleaned in ("fra", "french"):
            return "fr"

    sample = (text or "").strip()
    if not sample:
        return "en"

    # Script checks (fast, accurate)
    if re.search(r"[\u0900-\u097F]", sample):
        return "hi"
    if re.search(r"[\u3040-\u30FF]", sample):
        return "ja"
    if re.search(r"[\uAC00-\uD7AF]", sample):
        return "ko"
    if re.search(r"[\u0600-\u06FF]", sample):
        return "ar"
    if re.search(r"[\u0400-\u04FF]", sample):
        return "ru"

    # Hinglish heuristic (require at least 2 distinct markers to avoid false positives on English)
    words = {w for w in re.findall(r"[a-zA-Z]+", sample.lower()) if len(w) >= 2}
    if len(words & HINGLISH_MARKERS) >= 2:
        return "hinglish"

    # Simple Romance cues
    if len(words & {"que", "para", "con", "pero", "como", "muy", "este", "esta"}) >= 2:
        return "es"
    if len(words & {"avec", "pour", "dans", "mais", "cest", "vous", "nous"}) >= 2:
        return "fr"
    if len(words & {"voce", "nao", "para", "como", "muito", "isso", "aqui"}) >= 2:
        return "pt"

    return "en"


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
    language: Optional[str] = None,
) -> ViralCopy:
    """Fast, algorithm-optimized, language-matched viral metadata generator."""
    lang = (
        language.strip().lower()
        if language and language.strip().lower() not in ("", "auto")
        else detect_language(f"{source_title} {transcript}")
    )
    if lang == "hinglish":
        template = HINGLISH_TEMPLATES.get(tone, HINGLISH_TEMPLATES["hype"])
    elif lang == "hi":
        template = HINDI_TEMPLATES.get(tone, HINDI_TEMPLATES["hype"])
    else:
        template = TONE_TEMPLATES.get(tone, TONE_TEMPLATES["hype"])

    streamer = streamer_name.strip() or "Featured Streamer"
    s_tag = _slug_tag(streamer)

    hooks = [
        h.format(streamer=streamer, category=category.lower())
        for h in template["hooks"]
    ]
    if custom_angle:
        hooks.insert(0, custom_angle.strip())
    while len(hooks) < 3:
        hooks.append(TONE_TEMPLATES["hype"]["hooks"][len(hooks) % 3].format(streamer=streamer, category=category.lower()))

    raw_title = template["titles"][0].format(streamer=streamer, category=category)
    if custom_angle and len(custom_angle.strip()) <= 72:
        raw_title = f"{custom_angle.strip()} #Shorts"
    if "#shorts" not in raw_title.lower():
        raw_title = f"{raw_title.rstrip()} #Shorts"
    if len(raw_title) > 100:
        raw_title = raw_title[:92].rstrip() + " #Shorts"

    snippet = _extract_snippet(transcript, 14)
    credit = f"Original stream credit: {streamer}"
    if source_title:
        credit += f" — \"{source_title[:70]}\""

    transformative_note = (
        "Edited highlight with 3s hook teaser, dynamic pacing, captions, visual framing, "
        "and commentary context for entertainment purposes."
    )

    cat_tags = CATEGORY_TAGS.get(category, CATEGORY_TAGS["Peak Moment"])
    lang_tags = ["#hindi", "#indiancreator"] if lang in ("hi", "hinglish") else []
    hashtags = [
        f"#{s_tag}",
        "#shorts",
        "#reels",
        f"#{cat_tags[0]}",
        f"#{cat_tags[1]}",
        *lang_tags,
        "#twitchclips",
        "#livestream",
        "#viral",
    ]
    seen: set[str] = set()
    unique_hashtags: list[str] = []
    for tag in hashtags:
        low = tag.lower()
        if low not in seen:
            seen.add(low)
            unique_hashtags.append(tag)

    # Algorithm CTA matched to language
    if lang == "hi":
        cta_yt = "आपको ये मोमेंट कैसा लगा? कमेंट में ज़रूर बताओ और सब्सक्राइब करो!"
        cta_ig = "1–10 में रेट करो 👇 और दोस्त को शेयर करो!"
    elif lang == "hinglish":
        cta_yt = "Tumhe ye moment kaisa laga? Comment mein batao aur aise clips ke liye subscribe karo!"
        cta_ig = "1–10 mein rate karo 👇 Share karo apne squad ke saath!"
    else:
        cta_yt = "What would you have done here? Drop your take in the comments and subscribe for daily highlights."
        cta_ig = "Rate this moment 1–10 below 👇 Save & send to a friend!"

    # Put curiosity-gap hook in first 125 chars for Shorts/Search snippet preview
    yt_desc = (
        f"{hooks[0]}\n\n"
        f"Highlight line: \"{snippet}\"\n\n"
        f"{cta_yt}\n\n"
        f"—\n"
        f"{credit}\n"
        f"{transformative_note}\n\n"
        f"{' '.join(unique_hashtags[:6])}"
    )

    # Instagram Reels algorithm sweet spot: strong opening line + CTA + <=5 focused hashtags
    ig_hashtags = [f"#{s_tag}", f"#{cat_tags[0]}", "#reels", "#viralclips"]
    if lang in ("hi", "hinglish"):
        ig_hashtags.append("#indianreels")
    else:
        ig_hashtags.append("#livestream")
    ig_caption = (
        f"{hooks[0]}\n\n"
        f"\"{snippet}\"\n\n"
        f"{cta_ig}\n\n"
        f"Credit: {streamer} (edited highlight w/ hook & captions)\n\n"
        f"{' '.join(ig_hashtags[:5])}"
    )

    yt_tags = [
        streamer,
        f"{streamer} clips",
        f"{streamer} highlights",
        category.lower(),
        "shorts",
        "viral clips",
        "live stream highlights",
        *cat_tags[:3],
    ]
    if lang in ("hi", "hinglish"):
        yt_tags.extend(["hindi clips", "hinglish"])

    return ViralCopy(
        tone=tone,
        hook_text=hooks[0],
        hook_options=hooks[:4],
        youtube_title=raw_title,
        youtube_description=yt_desc[:4900],
        youtube_tags=yt_tags[:14],
        instagram_caption=ig_caption[:2150],
        hashtags=unique_hashtags[:8],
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
    language: Optional[str] = None,
) -> ViralCopy:
    """Generate algorithm-optimized viral copy matching the video language via Gemini/OpenAI or local AI."""
    lang = (
        language.strip().lower()
        if language and language.strip().lower() not in ("", "auto")
        else detect_language(f"{source_title} {transcript}")
    )
    lang_label = LANGUAGE_LABELS.get(lang, lang or "same language as the source video")

    base = generate_local_copy(
        streamer_name=streamer_name,
        category=category,
        transcript=transcript,
        source_title=source_title,
        tone=tone,
        custom_angle=custom_angle,
        language=lang,
    )

    gemini_key = os.getenv("GEMINI_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")

    prompt = (
        "You are a viral YouTube Shorts & Instagram Reels growth strategist.\n"
        f"IMPORTANT LANGUAGE RULE: Write ALL generated text (hook_text, hook_options, youtube_title, "
        f"youtube_description, instagram_caption) in **{lang_label}**, auto-matching the source video language.\n"
        "Algorithm optimization rules:\n"
        "1. First 3 words of youtube_title must spark curiosity/emotion; keep <=95 chars and end with #Shorts.\n"
        "2. First line of youtube_description and instagram_caption must be a scroll-stopping retention hook (<125 chars).\n"
        "3. Include a comment-triggering question CTA to boost watch-time loops & comments.\n"
        "4. Include original streamer credit and brief transformative-edit note.\n"
        "5. Instagram caption: concise, punchy, <=1500 chars, EXACTLY 4-5 focused niche hashtags.\n"
        "6. youtube_tags: 10-12 searchable keywords matching the video topic & language.\n"
        "7. Avoid fake clickbait lies, profanity, or copyright-violating claims.\n\n"
        "Return STRICT JSON with keys: hook_text, hook_options (array of 4), youtube_title, "
        "youtube_description, instagram_caption, hashtags (array of 6-8), youtube_tags (array of 10-12).\n"
        f"Streamer: {streamer_name}\nCategory: {category}\nTone: {tone}\n"
        f"Custom angle: {custom_angle or 'none'}\nSource title: {source_title}\n"
        f"Transcript: {transcript[:1400]}"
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
