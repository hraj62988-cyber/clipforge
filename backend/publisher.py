"""YouTube Data API v3 & Instagram Graph API Reels publishing helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
import httpx

from .models import ClipSegment


async def publish_to_youtube(
    mp4_path: Path,
    clip: ClipSegment,
    privacy: str = "private",
) -> dict:
    """Upload a rendered 9:16 Short via YouTube Data API v3 using OAuth refresh token."""
    client_id = os.getenv("YOUTUBE_CLIENT_ID")
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.getenv("YOUTUBE_REFRESH_TOKEN")

    if not (client_id and client_secret and refresh_token):
        return {
            "status": "not_configured",
            "message": (
                "YouTube API credentials not configured. Open API Settings to add "
                "YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, and YOUTUBE_REFRESH_TOKEN, "
                "or download the MP4 + copy pack and upload directly in YouTube Studio."
            ),
        }

    if not mp4_path.exists():
        return {"status": "error", "message": "Render the vertical MP4 first before uploading."}

    async with httpx.AsyncClient(timeout=120.0) as client:
        # 1. Exchange refresh token for access token
        tok_resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if tok_resp.status_code != 200:
            return {"status": "error", "message": f"YouTube OAuth failed: {tok_resp.text[:300]}"}
        access_token = tok_resp.json()["access_token"]

        # 2. Initiate resumable upload session
        metadata = {
            "snippet": {
                "title": clip.copy_pack.youtube_title[:100],
                "description": clip.copy_pack.youtube_description[:5000],
                "tags": clip.copy_pack.youtube_tags[:15],
                "categoryId": "20",  # Gaming / Entertainment
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        }
        file_bytes = mp4_path.read_bytes()
        init_resp = await client.post(
            "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(len(file_bytes)),
                "X-Upload-Content-Type": "video/mp4",
            },
            json=metadata,
        )
        if init_resp.status_code not in (200, 201):
            return {"status": "error", "message": f"YouTube upload init failed: {init_resp.text[:300]}"}

        upload_url = init_resp.headers["Location"]
        up_resp = await client.put(
            upload_url,
            headers={"Content-Type": "video/mp4"},
            content=file_bytes,
        )
        if up_resp.status_code not in (200, 201):
            return {"status": "error", "message": f"YouTube upload failed: {up_resp.text[:300]}"}

        vid_id = up_resp.json().get("id")
        return {
            "status": "published",
            "platform": "youtube",
            "video_id": vid_id,
            "url": f"https://youtube.com/shorts/{vid_id}" if vid_id else None,
        }


async def publish_to_instagram(
    clip: ClipSegment,
    public_video_url: Optional[str] = None,
) -> dict:
    """Publish a Reel via Instagram Graph API (requires a publicly accessible HTTPS MP4 URL)."""
    token = os.getenv("INSTAGRAM_ACCESS_TOKEN")
    ig_user_id = os.getenv("INSTAGRAM_USER_ID")

    if not (token and ig_user_id):
        return {
            "status": "not_configured",
            "message": (
                "Instagram Graph API credentials not configured. Open API Settings to add "
                "INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID, or download the MP4 + caption pack "
                "and post directly from Instagram."
            ),
        }

    if not public_video_url or not public_video_url.startswith("https://"):
        return {
            "status": "needs_public_url",
            "message": (
                "Meta's Instagram Graph API requires a public HTTPS URL hosting your rendered MP4 "
                "(e.g. Cloudflare R2 / S3 signed URL) to create a REELS media container."
            ),
        }

    async with httpx.AsyncClient(timeout=60.0) as client:
        create_resp = await client.post(
            f"https://graph.facebook.com/v21.0/{ig_user_id}/media",
            params={
                "media_type": "REELS",
                "video_url": public_video_url,
                "caption": clip.copy_pack.instagram_caption[:2200],
                "share_to_feed": "true",
                "access_token": token,
            },
        )
        if create_resp.status_code != 200:
            return {"status": "error", "message": f"Instagram container failed: {create_resp.text[:300]}"}
        creation_id = create_resp.json().get("id")

        pub_resp = await client.post(
            f"https://graph.facebook.com/v21.0/{ig_user_id}/media_publish",
            params={"creation_id": creation_id, "access_token": token},
        )
        if pub_resp.status_code != 200:
            return {
                "status": "processing",
                "creation_id": creation_id,
                "message": "Reel container created — Meta is still processing the video. Publish shortly.",
            }
        return {
            "status": "published",
            "platform": "instagram",
            "media_id": pub_resp.json().get("id"),
        }
