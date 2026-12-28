"""Zero-config Playwright Browser Connector Plugin for YouTube Shorts & Instagram Reels.

Allows users to click 'Connect YouTube' or 'Connect Instagram', sign in directly in a real
Chromium window once (no Client ID / Client Secret / Meta Developer App required), save the
browser session locally under `data/browser_sessions/`, and automatically upload scheduled
9:16 MP4 clips through YouTube Studio and Instagram Web.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from .config import DATA_DIR
from .models import ClipSegment

Platform = Literal["youtube", "instagram"]

BROWSER_SESSIONS_DIR = DATA_DIR / "browser_sessions"
META_FILE = BROWSER_SESSIONS_DIR / "sessions_meta.json"
BROWSER_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

_LOCK = threading.RLock()
_CONNECT_IN_PROGRESS: dict[str, bool] = {"youtube": False, "instagram": False}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_playwright_installed() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False


def _profile_dir(platform: Platform) -> Path:
    return BROWSER_SESSIONS_DIR / platform


def _load_meta() -> dict:
    with _LOCK:
        if not META_FILE.exists():
            return {}
        try:
            data = json.loads(META_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_meta(meta: dict) -> None:
    with _LOCK:
        BROWSER_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        META_FILE.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _update_platform_meta(platform: Platform, **fields) -> None:
    with _LOCK:
        meta = _load_meta()
        cur = meta.get(platform) if isinstance(meta.get(platform), dict) else {}
        cur.update(fields)
        meta[platform] = cur
        _save_meta(meta)


def is_browser_connected(platform: Platform) -> bool:
    meta = _load_meta()
    info = meta.get(platform) or {}
    return bool(info.get("connected")) and _profile_dir(platform).exists()


def get_browser_connector_status() -> dict:
    meta = _load_meta()
    pw_ok = is_playwright_installed()
    out: dict = {
        "playwright_installed": pw_ok,
        "youtube": {
            "connected": False,
            "name": None,
            "connected_at": None,
            "connecting": bool(_CONNECT_IN_PROGRESS.get("youtube")),
            "error": None,
        },
        "instagram": {
            "connected": False,
            "name": None,
            "connected_at": None,
            "connecting": bool(_CONNECT_IN_PROGRESS.get("instagram")),
            "error": None,
        },
    }
    for plat in ("youtube", "instagram"):
        info = meta.get(plat) or {}
        has_dir = _profile_dir(plat).exists()
        connected = bool(info.get("connected")) and has_dir
        out[plat] = {
            "connected": connected,
            "name": info.get("name") if connected else None,
            "connected_at": info.get("connected_at") if connected else None,
            "connecting": bool(_CONNECT_IN_PROGRESS.get(plat)),
            "error": info.get("error"),
        }
    return out


def disconnect_browser_session(platform: Platform) -> dict:
    pdir = _profile_dir(platform)
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)
    _update_platform_meta(
        platform,
        connected=False,
        name=None,
        connected_at=None,
        error=None,
    )
    return get_browser_connector_status()


def install_playwright_runtime() -> dict:
    """Install playwright Python package + Chromium browser binary for direct logins."""
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "playwright"],
            check=True,
            capture_output=True,
            text=True,
            timeout=300,
        )
        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            check=True,
            capture_output=True,
            text=True,
            timeout=600,
        )
        return {"ok": True, "playwright_installed": True, "message": "Browser plugin ready!"}
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or str(exc))[:400]
        return {"ok": False, "playwright_installed": is_playwright_installed(), "message": err}
    except Exception as exc:
        return {"ok": False, "playwright_installed": is_playwright_installed(), "message": str(exc)[:400]}


def _has_auth_cookie(cookies: list[dict], platform: Platform) -> bool:
    names = {c.get("name", "") for c in cookies}
    if platform == "youtube":
        return any(n in names for n in ("SID", "HSID", "SSID", "SAPISID", "__Secure-3PSID"))
    # Instagram
    return "sessionid" in names and bool(
        next((c.get("value") for c in cookies if c.get("name") == "sessionid"), "")
    )


def _connect_worker(platform: Platform, timeout_sec: int = 300) -> None:
    """Open a real Chromium window so the user can sign in once and grant access."""
    _CONNECT_IN_PROGRESS[platform] = True
    _update_platform_meta(platform, error=None)
    pdir = _profile_dir(platform)
    pdir.mkdir(parents=True, exist_ok=True)

    try:
        from playwright.sync_api import sync_playwright

        start_url = (
            "https://studio.youtube.com/"
            if platform == "youtube"
            else "https://www.instagram.com/accounts/login/"
        )

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(pdir),
                headless=False,
                viewport={"width": 1180, "height": 820},
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(start_url, wait_until="domcontentloaded", timeout=60000)

            logged_in = False
            account_name = "YouTube Channel" if platform == "youtube" else "Instagram Account"
            elapsed = 0
            poll_sec = 2

            while elapsed < timeout_sec:
                # If the user closed the browser manually, check cookies one last time
                try:
                    if not context.pages:
                        break
                    cookies = context.cookies()
                    cur_url = (context.pages[0].url or "").lower()
                except Exception:
                    break

                if _has_auth_cookie(cookies, platform):
                    if platform == "youtube" and "studio.youtube.com/channel/" in cur_url:
                        logged_in = True
                        try:
                            title_el = context.pages[0].locator("#entity-name").first
                            if title_el.is_visible(timeout=1000):
                                txt = (title_el.inner_text() or "").strip()
                                if txt:
                                    account_name = txt
                        except Exception:
                            pass
                        break
                    if platform == "instagram" and "accounts/login" not in cur_url and "challenge" not in cur_url:
                        logged_in = True
                        try:
                            profile_link = context.pages[0].locator('a[href^="/"] img[alt*="profile picture" i]').first
                            if profile_link.is_visible(timeout=1500):
                                alt = profile_link.get_attribute("alt") or ""
                                if "'s profile picture" in alt:
                                    handle = alt.replace("'s profile picture", "").strip()
                                    if handle:
                                        account_name = f"@{handle}"
                        except Exception:
                            pass
                        break

                page.wait_for_timeout(poll_sec * 1000)
                elapsed += poll_sec

            if logged_in:
                # Give cookies/storage a moment to flush to disk
                try:
                    page.wait_for_timeout(1500)
                except Exception:
                    pass
                _update_platform_meta(
                    platform,
                    connected=True,
                    name=account_name,
                    connected_at=_now_iso(),
                    error=None,
                )
            else:
                _update_platform_meta(
                    platform,
                    connected=False,
                    name=None,
                    error="Sign-in window closed or timed out before login completed.",
                )

            try:
                context.close()
            except Exception:
                pass
    except Exception as exc:
        _update_platform_meta(
            platform,
            connected=False,
            name=None,
            error=f"Browser connect error: {str(exc)[:300]}",
        )
    finally:
        _CONNECT_IN_PROGRESS[platform] = False


def start_browser_connect(platform: Platform) -> dict:
    """Start the interactive Chromium login window in a background thread."""
    if not is_playwright_installed():
        return {
            "started": False,
            "error": (
                "Browser plugin is not installed yet. Click 'Install Browser Plugin' in Connect Accounts "
                "or run: pip install playwright && playwright install chromium"
            ),
        }
    if _CONNECT_IN_PROGRESS.get(platform):
        return {"started": True, "already_running": True, "status": get_browser_connector_status()}

    t = threading.Thread(target=_connect_worker, args=(platform,), daemon=True)
    t.start()
    return {"started": True, "status": get_browser_connector_status()}


def _format_yt_schedule_local(publish_at: str) -> tuple[str, str, str]:
    """Convert UTC ISO timestamp to local (date_str, time_str, display_label) rounded to 15-min slot."""
    from datetime import timedelta

    s = publish_at.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local_dt = dt.astimezone()

    # YouTube Studio requires 15-minute increments in the future
    rem = local_dt.minute % 15
    if rem != 0 or local_dt.second > 0:
        local_dt = local_dt.replace(second=0, microsecond=0) + timedelta(minutes=(15 - rem))
    else:
        local_dt = local_dt.replace(second=0, microsecond=0)

    min_future = datetime.now().astimezone() + timedelta(minutes=15)
    if local_dt < min_future:
        r2 = min_future.minute % 15
        local_dt = min_future.replace(second=0, microsecond=0) + timedelta(minutes=(15 - r2) if r2 else 0)

    date_str = local_dt.strftime("%b %d, %Y")  # e.g. Dec 28, 2026
    hour_12 = local_dt.hour % 12 or 12
    ampm = "AM" if local_dt.hour < 12 else "PM"
    time_str = f"{hour_12}:{local_dt.minute:02d} {ampm}"  # e.g. 9:30 AM
    label = f"{date_str} at {time_str}"
    return date_str, time_str, label


def _apply_youtube_studio_schedule(page, publish_at: str) -> str:
    """Open YouTube Studio's native Schedule picker and set date + time so YouTube publishes offline."""
    date_str, time_str, label = _format_yt_schedule_local(publish_at)

    # Expand the "Schedule" section on the Visibility step
    sched_radio = page.locator(
        "#schedule-radio-button, tp-yt-paper-radio-button[name='SCHEDULE'], #second-container-expand-button"
    ).first
    sched_radio.wait_for(state="visible", timeout=15000)
    sched_radio.click()
    page.wait_for_timeout(800)

    # Fill date picker (YouTube Studio displays a button/text field like "Dec 28, 2026")
    date_trigger = page.locator("#datepicker-trigger, ytcp-date-picker #datepicker-trigger").first
    if date_trigger.is_visible(timeout=8000):
        date_trigger.click()
        page.wait_for_timeout(500)
        date_input = page.locator("tp-yt-paper-dialog input, ytcp-date-picker input, iron-input input").first
        date_input.wait_for(state="visible", timeout=8000)
        date_input.click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Meta+A")
        page.keyboard.type(date_str)
        page.keyboard.press("Enter")
        page.wait_for_timeout(600)

    # Fill time picker (accepts "9:30 AM" / "21:30")
    time_input = page.locator("#time-of-day-container input, ytcp-form-input-container#time-of-day-container input").first
    if time_input.is_visible(timeout=8000):
        time_input.click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Meta+A")
        page.keyboard.type(time_str)
        page.keyboard.press("Enter")
        page.wait_for_timeout(600)

    return label


def _wait_for_youtube_upload_complete(page, timeout_sec: int = 300) -> None:
    """Wait until YouTube Studio finishes transferring the video bytes before clicking Schedule/Done."""
    elapsed = 0
    while elapsed < timeout_sec:
        try:
            prog = page.locator("span.progress-label.ytcp-video-upload-progress").first
            if prog.is_visible(timeout=1500):
                txt = (prog.inner_text() or "").lower()
                if "uploading" not in txt:
                    return
            else:
                return
        except Exception:
            return
        page.wait_for_timeout(2000)
        elapsed += 2


def _upload_youtube_sync(
    mp4_path: Path,
    clip: ClipSegment,
    privacy: str = "public",
    publish_at: Optional[str] = None,
) -> dict:
    """Upload a vertical Short via saved YouTube Studio browser session."""
    if not is_playwright_installed():
        return {"status": "error", "message": "Playwright not installed. Click 'Install Browser Plugin' first."}
    pdir = _profile_dir("youtube")
    if not pdir.exists():
        return {"status": "not_configured", "message": "YouTube not connected. Click 'Connect YouTube' first."}

    from playwright.sync_api import sync_playwright

    title = (clip.copy_pack.youtube_title or clip.title or "ClipForge Short").strip()[:100]
    description = (clip.copy_pack.youtube_description or "").strip()[:5000]

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(pdir),
            headless=True,
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("https://studio.youtube.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            if "accounts.google.com" in (page.url or "").lower():
                _update_platform_meta("youtube", connected=False, error="Session expired — reconnect YouTube.")
                return {
                    "status": "error",
                    "message": "Your YouTube session expired. Click 'Connect YouTube' to sign in again.",
                }

            # Open Create -> Upload videos dialog
            create_btn = page.locator("#create-icon, ytcp-button#create-icon, button[aria-label*='Create' i]").first
            create_btn.click(timeout=20000)
            page.wait_for_timeout(800)

            upload_item = page.locator("tp-yt-paper-item#text-item-0, tp-yt-paper-item:has-text('Upload videos')").first
            upload_item.click(timeout=15000)
            page.wait_for_timeout(1200)

            # Attach MP4 file
            file_input = page.locator("input[type='file']").first
            file_input.set_input_files(str(mp4_path.resolve()), timeout=20000)
            page.wait_for_timeout(4000)

            # Fill title & description
            title_box = page.locator("#title-textarea #textbox, div#textbox[aria-label*='title' i]").first
            title_box.wait_for(state="visible", timeout=25000)
            title_box.click()
            page.keyboard.press("Control+A")
            page.keyboard.press("Meta+A")
            page.keyboard.type(title)

            if description:
                desc_box = page.locator("#description-textarea #textbox, div#textbox[aria-label*='tell viewers' i]").first
                if desc_box.is_visible(timeout=5000):
                    desc_box.click()
                    page.keyboard.press("Control+A")
                    page.keyboard.press("Meta+A")
                    page.keyboard.type(description)

            # Select "No, it's not made for kids"
            not_kids = page.locator("tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']").first
            if not_kids.is_visible(timeout=8000):
                not_kids.click()

            # Step through Next -> Next -> Next to Visibility
            next_btn = page.locator("#next-button").first
            for _ in range(3):
                if next_btn.is_visible(timeout=6000):
                    next_btn.click()
                    page.wait_for_timeout(1000)

            # Visibility selection: native YouTube Studio Schedule (works even if laptop is off!)
            # vs immediate Private / Unlisted / Public
            scheduled_label: Optional[str] = None
            if publish_at:
                scheduled_label = _apply_youtube_studio_schedule(page, publish_at)
            else:
                vis_map = {"private": "PRIVATE", "unlisted": "UNLISTED", "public": "PUBLIC"}
                radio_name = vis_map.get(privacy, "PUBLIC")
                vis_radio = page.locator(f"tp-yt-paper-radio-button[name='{radio_name}']").first
                if vis_radio.is_visible(timeout=8000):
                    vis_radio.click()
                    page.wait_for_timeout(600)

            # Capture Short URL if shown in the dialog
            result_url = None
            try:
                link_el = page.locator("a.ytcp-video-info[href*='youtu']").first
                if link_el.is_visible(timeout=3000):
                    result_url = link_el.get_attribute("href")
            except Exception:
                pass

            # Wait for video bytes to finish uploading so shutting off the laptop won't cancel it
            _wait_for_youtube_upload_complete(page, timeout_sec=300)

            done_btn = page.locator("#done-button").first
            done_btn.wait_for(state="visible", timeout=20000)
            done_btn.click()
            page.wait_for_timeout(5000)

            return {
                "status": "published",
                "platform": "youtube",
                "video_id": "",
                "url": result_url,
                "scheduled_at": publish_at if scheduled_label else None,
                "via": "browser",
                "message": (
                    f"Scheduled natively on YouTube for {scheduled_label} — safe to turn off your laptop!"
                    if scheduled_label
                    else "Published directly to YouTube Shorts via your connected account!"
                ),
            }
        except Exception as exc:
            return {
                "status": "error",
                "message": f"YouTube browser upload failed: {str(exc)[:320]}",
            }
        finally:
            try:
                context.close()
            except Exception:
                pass


def _upload_instagram_sync(mp4_path: Path, clip: ClipSegment) -> dict:
    """Upload a vertical Reel via saved Instagram Web browser session."""
    if not is_playwright_installed():
        return {"status": "error", "message": "Playwright not installed. Click 'Install Browser Plugin' first."}
    pdir = _profile_dir("instagram")
    if not pdir.exists():
        return {"status": "not_configured", "message": "Instagram not connected. Click 'Connect Instagram' first."}

    from playwright.sync_api import sync_playwright

    caption = (clip.copy_pack.instagram_caption or "").strip()[:2200]

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(pdir),
            headless=True,
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)

            if "accounts/login" in (page.url or "").lower():
                _update_platform_meta("instagram", connected=False, error="Session expired — reconnect Instagram.")
                return {
                    "status": "error",
                    "message": "Your Instagram session expired. Click 'Connect Instagram' to sign in again.",
                }

            # Click "Create" button in left sidebar
            create_btn = page.locator(
                "svg[aria-label='New post'], span:text-is('Create'), a:has-text('Create')"
            ).first
            create_btn.click(timeout=20000)
            page.wait_for_timeout(1200)

            # Some layouts show a submenu ("Post")
            post_option = page.locator("span:text-is('Post')").first
            try:
                if post_option.is_visible(timeout=2000):
                    post_option.click()
                    page.wait_for_timeout(800)
            except Exception:
                pass

            # Attach MP4 file
            file_input = page.locator("input[type='file']").first
            file_input.set_input_files(str(mp4_path.resolve()), timeout=20000)
            page.wait_for_timeout(3500)

            # Dismiss optional "Video posts are now shared as reels" popup
            ok_btn = page.locator("button:has-text('OK')").first
            try:
                if ok_btn.is_visible(timeout=2500):
                    ok_btn.click()
                    page.wait_for_timeout(600)
            except Exception:
                pass

            # Click Next (Crop -> Filter/Cover -> Caption)
            for _ in range(2):
                next_btn = page.locator("div[role='button']:text-is('Next'), button:text-is('Next')").first
                next_btn.wait_for(state="visible", timeout=20000)
                next_btn.click()
                page.wait_for_timeout(1500)

            # Enter caption
            if caption:
                cap_box = page.locator(
                    "div[aria-label='Write a caption...'], textarea[aria-label='Write a caption...']"
                ).first
                if cap_box.is_visible(timeout=10000):
                    cap_box.click()
                    page.keyboard.type(caption)
                    page.wait_for_timeout(500)

            # Click Share
            share_btn = page.locator("div[role='button']:text-is('Share'), button:text-is('Share')").first
            share_btn.wait_for(state="visible", timeout=15000)
            share_btn.click()

            # Wait for confirmation dialog ("Your reel has been shared")
            shared = False
            for _ in range(30):
                try:
                    if page.locator("text=/has been shared|Reel shared/i").first.is_visible(timeout=1000):
                        shared = True
                        break
                except Exception:
                    pass
                page.wait_for_timeout(2000)

            if not shared:
                return {
                    "status": "error",
                    "message": "Instagram upload started, but confirmation timed out. Check your profile before retrying.",
                }

            return {
                "status": "published",
                "platform": "instagram",
                "media_id": "",
                "via": "browser",
                "message": "Published directly to Instagram Reels via your connected account!",
            }
        except Exception as exc:
            return {
                "status": "error",
                "message": f"Instagram browser upload failed: {str(exc)[:320]}",
            }
        finally:
            try:
                context.close()
            except Exception:
                pass


async def upload_to_youtube_via_browser(
    mp4_path: Path,
    clip: ClipSegment,
    privacy: str = "public",
    publish_at: Optional[str] = None,
) -> dict:
    return await asyncio.to_thread(_upload_youtube_sync, mp4_path, clip, privacy, publish_at)


async def upload_to_instagram_via_browser(mp4_path: Path, clip: ClipSegment) -> dict:
    return await asyncio.to_thread(_upload_instagram_sync, mp4_path, clip)
