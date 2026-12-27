"""YouTube Data API v3 (OAuth + native scheduling) & Instagram Graph API direct resumable Reels publishing."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode
import httpx

from .browser_connector import (
    get_browser_connector_status,
    is_browser_connected,
    upload_to_instagram_via_browser,
    upload_to_youtube_via_browser,
)
from .models import ClipSegment


YOUTUBE_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
IG_GRAPH_BASE = "https://graph.facebook.com/v21.0"


def _normalize_iso_utc(raw: Optional[str]) -> Optional[str]:
    if not raw or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_youtube_oauth_url(client_id: str, redirect_uri: str, state: str = "clipforge") -> str:
    """Build Google OAuth 2.0 consent URL requesting offline refresh token for YouTube uploads."""
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"


async def exchange_youtube_oauth_code(
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
) -> dict:
    """Exchange Google OAuth authorization code for access + refresh tokens."""
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(f"YouTube OAuth token exchange failed: {resp.text[:300]}")
        return resp.json()


def build_youtube_metadata(
    clip: ClipSegment,
    privacy: str = "public",
    publish_at: Optional[str] = None,
) -> dict:
    """Build YouTube videos.insert snippet + status payload.

    Per YouTube Data API v3, status.publishAt requires privacyStatus='private'.
    """
    publish_iso = _normalize_iso_utc(publish_at)
    status: dict = {
        "privacyStatus": "private" if publish_iso else privacy,
        "selfDeclaredMadeForKids": False,
    }
    if publish_iso:
        status["publishAt"] = publish_iso

    return {
        "snippet": {
            "title": clip.copy_pack.youtube_title[:100],
            "description": clip.copy_pack.youtube_description[:5000],
            "tags": clip.copy_pack.youtube_tags[:15],
            "categoryId": "20",  # Gaming / Entertainment
        },
        "status": status,
    }


def build_instagram_resumable_headers(access_token: str, file_size: int) -> dict[str, str]:
    """Build exact headers required by Meta rupload.facebook.com resumable upload."""
    return {
        "Authorization": f"OAuth {access_token}",
        "offset": "0",
        "file_size": str(file_size),
        "Content-Length": str(file_size),
        "Content-Type": "application/octet-stream",
    }


async def _refresh_youtube_access_token(
    client: httpx.AsyncClient,
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> tuple[Optional[str], Optional[str]]:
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
        return None, f"YouTube OAuth failed: {tok_resp.text[:300]}"
    return tok_resp.json().get("access_token"), None


async def fetch_connected_accounts() -> dict:
    """Best-effort verification of connected YouTube channel & Instagram account names."""
    result: dict = {
        "youtube": {"connected": False, "name": None, "error": None},
        "instagram": {"connected": False, "name": None, "error": None},
    }
    yt_id = os.getenv("YOUTUBE_CLIENT_ID")
    yt_secret = os.getenv("YOUTUBE_CLIENT_SECRET")
    yt_refresh = os.getenv("YOUTUBE_REFRESH_TOKEN")
    ig_token = os.getenv("INSTAGRAM_ACCESS_TOKEN")
    ig_user_id = os.getenv("INSTAGRAM_USER_ID")

    async with httpx.AsyncClient(timeout=15.0) as client:
        if yt_id and yt_secret and yt_refresh:
            access_token, err = await _refresh_youtube_access_token(client, yt_id, yt_secret, yt_refresh)
            if access_token:
                try:
                    ch_resp = await client.get(
                        "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                    if ch_resp.status_code == 200:
                        items = ch_resp.json().get("items") or []
                        title = items[0]["snippet"]["title"] if items else "Connected Channel"
                        result["youtube"] = {"connected": True, "name": title, "error": None}
                    else:
                        result["youtube"] = {"connected": True, "name": "YouTube Connected", "error": None}
                except Exception as exc:
                    result["youtube"] = {"connected": True, "name": "YouTube Connected", "error": str(exc)[:160]}
            else:
                result["youtube"] = {"connected": False, "name": None, "error": err}

        if ig_token and ig_user_id:
            try:
                ig_resp = await client.get(
                    f"{IG_GRAPH_BASE}/{ig_user_id}",
                    params={"fields": "username,name", "access_token": ig_token},
                )
                if ig_resp.status_code == 200:
                    data = ig_resp.json()
                    handle = data.get("username") or data.get("name") or ig_user_id
                    result["instagram"] = {"connected": True, "name": f"@{handle}", "error": None}
                else:
                    result["instagram"] = {
                        "connected": False,
                        "name": None,
                        "error": f"IG API error: {ig_resp.text[:220]}",
                    }
            except Exception as exc:
                result["instagram"] = {"connected": False, "name": None, "error": str(exc)[:160]}

    browser_status = get_browser_connector_status()
    if not result["youtube"]["connected"] and browser_status["youtube"]["connected"]:
        result["youtube"] = {
            "connected": True,
            "name": browser_status["youtube"]["name"] or "YouTube Channel",
            "via": "browser",
            "error": None,
        }
    elif result["youtube"]["connected"]:
        result["youtube"]["via"] = "api"

    if not result["instagram"]["connected"] and browser_status["instagram"]["connected"]:
        result["instagram"] = {
            "connected": True,
            "name": browser_status["instagram"]["name"] or "Instagram Account",
            "via": "browser",
            "error": None,
        }
    elif result["instagram"]["connected"]:
        result["instagram"]["via"] = "api"

    result["playwright_installed"] = browser_status["playwright_installed"]
    result["browser"] = browser_status
    return result


def has_official_youtube_api() -> bool:
    return bool(
        os.getenv("YOUTUBE_CLIENT_ID")
        and os.getenv("YOUTUBE_CLIENT_SECRET")
        and os.getenv("YOUTUBE_REFRESH_TOKEN")
    )


async def publish_to_youtube(
    mp4_path: Path,
    clip: ClipSegment,
    privacy: str = "public",
    publish_at: Optional[str] = None,
) -> dict:
    """Upload a rendered 9:16 Short via YouTube Data API v3 or connected Browser Plugin."""
    client_id = os.getenv("YOUTUBE_CLIENT_ID")
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.getenv("YOUTUBE_REFRESH_TOKEN")

    if not mp4_path.exists():
        return {"status": "error", "message": "Render the vertical MP4 first before uploading."}

    if not (client_id and client_secret and refresh_token):
        if is_browser_connected("youtube"):
            return await upload_to_youtube_via_browser(
                mp4_path=mp4_path,
                clip=clip,
                privacy=privacy,
                publish_at=publish_at,
            )
        return {
            "status": "not_configured",
            "message": (
                "YouTube is not connected yet. Open Settings and click 'Connect YouTube' "
                "to sign in directly (no Client ID or Secret needed)."
            ),
        }

    metadata = build_youtube_metadata(clip, privacy=privacy, publish_at=publish_at)
    file_bytes = mp4_path.read_bytes()

    async with httpx.AsyncClient(timeout=180.0) as client:
        access_token, err = await _refresh_youtube_access_token(client, client_id, client_secret, refresh_token)
        if not access_token:
            return {"status": "error", "message": err or "YouTube OAuth failed"}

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
        scheduled_iso = metadata["status"].get("publishAt")
        return {
            "status": "published",
            "platform": "youtube",
            "video_id": vid_id,
            "scheduled_at": scheduled_iso,
            "url": f"https://youtube.com/shorts/{vid_id}" if vid_id else None,
            "message": (
                f"Scheduled natively on YouTube for {scheduled_iso}!"
                if scheduled_iso
                else "Published directly to YouTube Shorts!"
            ),
        }


async def _wait_for_ig_container(
    client: httpx.AsyncClient,
    creation_id: str,
    access_token: str,
    max_polls: int = 24,
    delay_sec: float = 5.0,
) -> tuple[bool, Optional[str]]:
    """Poll Meta media container until FINISHED or ERROR."""
    for _ in range(max_polls):
        status_resp = await client.get(
            f"{IG_GRAPH_BASE}/{creation_id}",
            params={"fields": "status_code,status", "access_token": access_token},
        )
        if status_resp.status_code == 200:
            data = status_resp.json()
            code = str(data.get("status_code") or "").upper()
            if code == "FINISHED":
                return True, None
            if code in ("ERROR", "EXPIRED"):
                return False, f"Instagram processing {code}: {data.get('status') or data}"
        await asyncio.sleep(delay_sec)
    return False, "Instagram container is still processing — try publishing again shortly."


async def publish_to_instagram(
    clip: ClipSegment,
    public_video_url: Optional[str] = None,
    mp4_path: Optional[Path] = None,
) -> dict:
    """Publish a Reel directly via Instagram Graph API.

    Uses Meta's official resumable binary upload (upload_type=resumable -> rupload.facebook.com)
    when a local MP4 path is provided and no public HTTPS video_url is given, so no S3/R2 bucket
    is required for Business/Creator apps using Facebook Login for Business.
    """
    token = os.getenv("INSTAGRAM_ACCESS_TOKEN")
    ig_user_id = os.getenv("INSTAGRAM_USER_ID")

    if not (token and ig_user_id):
        if is_browser_connected("instagram") and mp4_path and mp4_path.exists():
            return await upload_to_instagram_via_browser(mp4_path=mp4_path, clip=clip)
        return {
            "status": "not_configured",
            "message": (
                "Instagram is not connected yet. Open Settings and click 'Connect Instagram' "
                "to sign in directly (no Meta token or User ID needed)."
            ),
        }

    use_public_url = bool(public_video_url and public_video_url.startswith("https://"))
    if not use_public_url and (not mp4_path or not mp4_path.exists()):
        return {
            "status": "error",
            "message": "Render the vertical MP4 first (or provide a public HTTPS video URL).",
        }

    caption = clip.copy_pack.instagram_caption[:2200]

    async with httpx.AsyncClient(timeout=180.0) as client:
        if use_public_url:
            create_resp = await client.post(
                f"{IG_GRAPH_BASE}/{ig_user_id}/media",
                params={
                    "media_type": "REELS",
                    "video_url": public_video_url,
                    "caption": caption,
                    "share_to_feed": "true",
                    "access_token": token,
                },
            )
            if create_resp.status_code != 200:
                return {"status": "error", "message": f"Instagram container failed: {create_resp.text[:300]}"}
            creation_id = create_resp.json().get("id")
        else:
            # Direct binary resumable upload from local disk to Meta servers
            create_resp = await client.post(
                f"{IG_GRAPH_BASE}/{ig_user_id}/media",
                params={
                    "media_type": "REELS",
                    "upload_type": "resumable",
                    "caption": caption,
                    "share_to_feed": "true",
                    "access_token": token,
                },
            )
            if create_resp.status_code != 200:
                return {"status": "error", "message": f"Instagram resumable init failed: {create_resp.text[:300]}"}
            init_data = create_resp.json()
            creation_id = init_data.get("id")
            upload_uri = init_data.get("uri") or f"https://rupload.facebook.com/ig-api-upload/v21.0/{creation_id}"

            file_bytes = mp4_path.read_bytes()  # type: ignore[union-attr]
            headers = build_instagram_resumable_headers(token, len(file_bytes))
            up_resp = await client.post(upload_uri, headers=headers, content=file_bytes)
            if up_resp.status_code not in (200, 201):
                return {
                    "status": "error",
                    "message": (
                        f"Instagram direct upload failed ({up_resp.status_code}): {up_resp.text[:300]} — "
                        "Ensure your Meta token has instagram_content_publish permission (Facebook Login for Business), "
                        "or provide an optional public HTTPS MP4 URL."
                    ),
                }

        ready, wait_err = await _wait_for_ig_container(client, str(creation_id), token)
        if not ready:
            return {"status": "processing", "creation_id": creation_id, "message": wait_err}

        pub_resp = await client.post(
            f"{IG_GRAPH_BASE}/{ig_user_id}/media_publish",
            params={"creation_id": creation_id, "access_token": token},
        )
        if pub_resp.status_code != 200:
            return {
                "status": "error",
                "creation_id": creation_id,
                "message": f"Instagram publish failed: {pub_resp.text[:300]}",
            }
        media_id = pub_resp.json().get("id")
        return {
            "status": "published",
            "platform": "instagram",
            "media_id": media_id,
            "message": "Published directly to Instagram Reels!",
        }
