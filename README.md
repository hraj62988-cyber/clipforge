# ClipForge — AI Live Stream Clipper

Turn famous streamers' live streams and VODs into **vertical 9:16 viral clips** ready for **YouTube Shorts** and **Instagram Reels** — complete with AI highlight detection, natural-language **Subtitle Style Prompts**, viral title/description/hook generation, and built-in **YouTube & Instagram compliance checks**.

## Features

- **Stream Ingest (`yt-dlp` + Upload + Demo VOD)** — Paste a Twitch VOD/clip, YouTube stream/video, or Kick link, upload a local `.mp4/.mov/.mkv/.webm`, or test instantly with the built-in FFmpeg demo stream.
- **AI Highlight Detection** — Extracts the real audio RMS waveform via FFmpeg/NumPy, finds non-overlapping peak moments, and ranks clips with virality, hook strength, and audio energy scores.
- **Live 9:16 Vertical Framing** — Real-time preview and FFmpeg `1080×1920` export supporting:
  - `Split Cam` (top facecam crop + bottom gameplay crop)
  - `Blur Fill` (blurred 9:16 backdrop + crisp 16:9 stream foreground)
  - `Center 9:16` (punch-in vertical crop)
- **Viral Captions & Subtitle Style Prompt** — Type natural-language instructions (e.g., *"Bold uppercase white text with cyan active word, heavy black outline, bounce animation, 3 words per line, lower-center safe zone"*) or choose presets (*Hormozi Pop, Neon Clutch, Beast Lime, Fire Debate, Clean Studio, Karaoke Gold*). Exports styled **ASS** (burned directly into MP4) and **SRT**.
- **Viral Title, Hook & Description Generator** — Generates tone-tailored hooks, YouTube Shorts title (`≤100 chars` + `#Shorts`), description with auto streamer attribution, and Instagram Reels caption (`≤2200 chars`, `≤5` recommended hashtags). Works locally out-of-the-box or upgrades automatically with **Gemini** / **OpenAI** keys.
- **YouTube & Instagram Compliance Audit** — Validates duration sweet spots, output specs (`1080×1920` H.264/AAC, `-14 LUFS`), UI safe-zone clearance, metadata limits, profanity/spam screening, DMCA music reminders, and creator attribution credit — with one-click **Auto-Fix**.
- **Export & Publishing Hub** — Download `.mp4`, `.srt`, `.ass`, metadata `.json`, or a full `.zip` batch pack. Ready-to-connect upload helpers for **YouTube Data API v3** and **Instagram Graph API** (Reels).

## Quick Start

```bash
cd clipforge
pip install -r requirements.txt
./run.sh
```

Open `http://localhost:8080` in your browser.

## Optional API Keys (`.env`)

Copy `.env.example` to `.env` (or use the **API Settings** button in the Studio header):
- `GEMINI_API_KEY` or `OPENAI_API_KEY` — Upgrades viral copywriting with LLM generation.
- `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` — Enables direct YouTube Shorts uploads.
- `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID` — Enables direct Instagram Reels publishing (requires a public HTTPS URL hosting your rendered MP4).

## Platform Compliance Notes

When clipping other creators' streams:
1. Confirm you have permission or participate in the streamer's official clipping program.
2. Add transformative value (custom captions, pacing, reaction/commentary, or editing).
3. Check for copyrighted background music before uploading and mute/replace flagged tracks in YouTube Studio or Instagram Audio.
4. Keep original creator credit in descriptions and captions.
