"""Pydantic data models for ClipForge."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


LayoutMode = Literal["split", "blur", "center"]
ClipCategory = Literal["Clutch", "Funny", "Reaction", "Hot Take", "Story", "Peak Moment"]
CaptionAnimation = Literal["pop", "karaoke", "fade", "bounce", "static"]
CaptionCasing = Literal["upper", "title", "lower", "original"]
CopyTone = Literal["hype", "story", "debate", "funny", "informative"]
ComplianceLevel = Literal["pass", "warn", "fail"]


class WordToken(BaseModel):
    word: str
    start: float  # seconds relative to clip start
    end: float


class SubtitleStyle(BaseModel):
    preset_id: str = "hormozi_pop"
    style_prompt: str = (
        "Bold uppercase white text with electric yellow active word, "
        "heavy black outline, pop scale animation, 3 words per line, lower-center safe zone"
    )
    font_family: str = "Anton"
    font_size: int = 74
    primary_color: str = "#FFFFFF"
    accent_color: str = "#FACC15"
    outline_color: str = "#000000"
    outline_width: int = 6
    shadow_depth: int = 3
    casing: CaptionCasing = "upper"
    animation: CaptionAnimation = "pop"
    words_per_line: int = Field(default=3, ge=1, le=7)
    position_y_pct: int = Field(default=68, ge=18, le=88)
    box_bg: bool = False
    box_color: str = "#000000"
    box_opacity: float = Field(default=0.65, ge=0.0, le=1.0)
    emphasis_emoji: bool = True


class ViralCopy(BaseModel):
    tone: CopyTone = "hype"
    hook_text: str = ""
    hook_options: list[str] = Field(default_factory=list)
    youtube_title: str = ""
    youtube_description: str = ""
    youtube_tags: list[str] = Field(default_factory=list)
    instagram_caption: str = ""
    hashtags: list[str] = Field(default_factory=list)
    streamer_credit: str = ""
    transformative_note: str = ""


class ComplianceCheckItem(BaseModel):
    id: str
    platform: Literal["youtube", "instagram", "both"]
    category: Literal["technical", "safe_zone", "metadata", "policy"]
    label: str
    status: ComplianceLevel
    detail: str
    auto_fixable: bool = False


class ComplianceReport(BaseModel):
    youtube_score: int = 0
    instagram_score: int = 0
    youtube_ready: bool = False
    instagram_ready: bool = False
    checks: list[ComplianceCheckItem] = Field(default_factory=list)


class ClipSegment(BaseModel):
    id: str
    title: str
    category: ClipCategory = "Peak Moment"
    start: float
    end: float
    duration: float
    virality_score: int = Field(ge=0, le=100)
    hook_strength: int = Field(ge=0, le=100)
    audio_energy: int = Field(ge=0, le=100)
    reason: str = ""
    layout: LayoutMode = "split"
    transcript: str = ""
    words: list[WordToken] = Field(default_factory=list)
    style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    copy_pack: ViralCopy = Field(default_factory=ViralCopy)
    compliance: Optional[ComplianceReport] = None
    rendered_url: Optional[str] = None
    rendered_size_mb: Optional[float] = None
    last_rendered_at: Optional[str] = None


class SourceMetadata(BaseModel):
    project_id: str
    source_type: Literal["url", "upload", "demo"]
    source_url: Optional[str] = None
    title: str
    streamer_name: str = "Featured Streamer"
    platform: str = "Twitch"
    filename: str
    video_url: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    waveform: list[float] = Field(default_factory=list)
    created_at: str


class ProjectState(BaseModel):
    source: SourceMetadata
    clips: list[ClipSegment] = Field(default_factory=list)
    ai_mode: str = "local"


class IngestUrlRequest(BaseModel):
    url: str
    streamer_name: Optional[str] = None
    max_duration_sec: int = Field(default=600, ge=30, le=3600)
    clip_count: int = Field(default=5, ge=1, le=12)
    min_clip_sec: int = Field(default=15, ge=5, le=55)
    max_clip_sec: int = Field(default=42, ge=10, le=90)
    layout: LayoutMode = "split"


class StylePromptRequest(BaseModel):
    prompt: str
    preset_id: Optional[str] = None


class CopyRegenerateRequest(BaseModel):
    tone: CopyTone = "hype"
    streamer_name: Optional[str] = None
    custom_angle: Optional[str] = None


class ClipUpdateRequest(BaseModel):
    start: Optional[float] = None
    end: Optional[float] = None
    layout: Optional[LayoutMode] = None
    transcript: Optional[str] = None
    words: Optional[list[WordToken]] = None
    style: Optional[SubtitleStyle] = None
    copy_pack: Optional[ViralCopy] = None


class SettingsUpdateRequest(BaseModel):
    GEMINI_API_KEY: str = "__KEEP__"
    OPENAI_API_KEY: str = "__KEEP__"
    YOUTUBE_CLIENT_ID: str = "__KEEP__"
    YOUTUBE_CLIENT_SECRET: str = "__KEEP__"
    YOUTUBE_REFRESH_TOKEN: str = "__KEEP__"
    INSTAGRAM_ACCESS_TOKEN: str = "__KEEP__"
    INSTAGRAM_USER_ID: str = "__KEEP__"


class PublishRequest(BaseModel):
    platform: Literal["youtube", "instagram"]
    privacy: Literal["private", "unlisted", "public"] = "private"
    public_video_url: Optional[str] = None
