"""Zero-config Playwright Browser Connector Plugin for YouTube Shorts & Instagram Reels.

Allows users to click 'Connect YouTube' or 'Connect Instagram', sign in directly in a real
Chromium window once (no Client ID / Client Secret / Meta Developer App required), save the
browser session locally under `data/browser_sessions/`, and automatically upload scheduled
9:16 MP4 clips through YouTube Studio and Instagram Web.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from .config import DATA_DIR, atomic_write_text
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
        atomic_write_text(META_FILE, json.dumps(meta, indent=2), encoding="utf-8")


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


def _select_all_shortcut() -> str:
    return "Meta+A" if sys.platform == "darwin" else "Control+A"


def _cleanup_stale_locks(profile_dir: Path) -> None:
    """Remove leftover Chromium Singleton lock files from a previous crashed session."""
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        fp = profile_dir / name
        try:
            if fp.exists() or fp.is_symlink():
                fp.unlink(missing_ok=True)
        except Exception:
            pass


def _save_error_screenshot(page, platform: Platform) -> Optional[str]:
    """Save a diagnostic screenshot when an upload fails so the user can see what went wrong."""
    try:
        out = BROWSER_SESSIONS_DIR / f"last_{platform}_error.png"
        page.screenshot(path=str(out), timeout=10000)
        return str(out)
    except Exception:
        return None


def _launch_upload_context(playwright, pdir: Path, width: int = 1280, height: int = 900):
    """Launch persistent Chromium context using --headless=new for modern bot/UI compatibility."""
    _cleanup_stale_locks(pdir)
    base_args = [
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-dev-shm-usage",
    ]
    try:
        return playwright.chromium.launch_persistent_context(
            user_data_dir=str(pdir),
            headless=False,
            viewport={"width": width, "height": height},
            args=["--headless=new", *base_args],
        )
    except Exception:
        return playwright.chromium.launch_persistent_context(
            user_data_dir=str(pdir),
            headless=True,
            viewport={"width": width, "height": height},
            args=base_args,
        )


def _replace_field_text(page, locator, text: str) -> None:
    """Replace content inside a contenteditable or input element safely (supports emojis & newlines)."""
    locator.click(timeout=15000)
    page.keyboard.press(_select_all_shortcut())
    page.keyboard.press("Backspace")
    page.wait_for_timeout(150)
    if text:
        # insert_text handles Unicode, emojis, and newlines without pressing Enter/submit
        page.keyboard.insert_text(text)
    page.wait_for_timeout(200)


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
        _replace_field_text(page, date_input, date_str)
        page.keyboard.press("Enter")
        page.wait_for_timeout(600)

    # Fill time picker (accepts "9:30 AM" / "21:30")
    time_input = page.locator("#time-of-day-container input, ytcp-form-input-container#time-of-day-container input").first
    if time_input.is_visible(timeout=8000):
        _replace_field_text(page, time_input, time_str)
        page.keyboard.press("Enter")
        page.wait_for_timeout(600)

    return label


def _wait_for_youtube_upload_complete(page, timeout_sec: int = 300) -> None:
    """Wait until YouTube Studio finishes transferring the video bytes before clicking Schedule/Done."""
    elapsed = 0
    seen_progress_or_ready = 0
    while elapsed < timeout_sec:
        try:
            prog = page.locator(
                "span.progress-label.ytcp-video-upload-progress, ytcp-video-upload-progress span"
            ).first
            if prog.is_visible(timeout=1500):
                txt = (prog.inner_text() or "").lower().strip()
                if any(k in txt for k in ("uploading", "remaining")):
                    seen_progress_or_ready = 0
                elif any(k in txt for k in ("complete", "processing", "check", "finished")):
                    return
                elif txt:
                    seen_progress_or_ready += 1
                    if seen_progress_or_ready >= 2:
                        return
            else:
                done_btn = page.locator("#done-button").first
                if done_btn.is_visible(timeout=1000) and done_btn.is_enabled():
                    aria_dis = (done_btn.get_attribute("aria-disabled") or "").lower()
                    if aria_dis != "true":
                        seen_progress_or_ready += 1
                        if seen_progress_or_ready >= 3:
                            return
        except Exception:
            pass
        page.wait_for_timeout(2000)
        elapsed += 2


def _wait_for_button_enabled(page, locator, timeout_sec: int = 30) -> bool:
    """Wait until a Polymer/ARIA button is visible and not disabled."""
    elapsed = 0.0
    while elapsed < timeout_sec:
        try:
            if locator.is_visible(timeout=1000) and locator.is_enabled():
                aria_dis = (locator.get_attribute("aria-disabled") or "").lower()
                if aria_dis != "true":
                    return True
        except Exception:
            pass
        page.wait_for_timeout(500)
        elapsed += 0.5
    return False


def _dismiss_youtube_studio_popups(page) -> None:
    """Dismiss common non-blocking YouTube Studio welcome/info overlays if shown."""
    dismiss_selectors = [
        "ytcp-button#dismiss-button",
        "tp-yt-paper-dialog ytcp-button:has-text('Got it')",
        "tp-yt-paper-dialog ytcp-button:has-text('Dismiss')",
        "tp-yt-paper-dialog ytcp-button:has-text('Close')",
        "tp-yt-paper-dialog ytcp-button:has-text('Skip')",
        "tp-yt-paper-dialog button[aria-label*='Close' i]",
    ]
    for sel in dismiss_selectors:
        try:
            btn = page.locator(sel).first
            if btn.is_visible():
                btn.click(timeout=2000)
                page.wait_for_timeout(400)
        except Exception:
            pass


def _open_youtube_upload_dialog(page) -> None:
    """Open YouTube Studio's Upload Videos dialog using multiple resilient strategies."""
    file_input_sel = (
        "input[type='file'][name='Filedata'], "
        "ytcp-uploads-file-picker input[type='file'], "
        "input[type='file']"
    )

    def _has_file_input(timeout_ms: int = 1500) -> bool:
        try:
            page.locator(file_input_sel).first.wait_for(state="attached", timeout=timeout_ms)
            return True
        except Exception:
            return False

    if _has_file_input(1000):
        return

    _dismiss_youtube_studio_popups(page)

    # Wait briefly for redirect from studio.youtube.com/ -> /channel/UC.../
    channel_id = None
    for _ in range(10):
        cur = page.url or ""
        low = cur.lower()
        if "accounts.google.com" in low or "signin" in low:
            raise RuntimeError("YouTube session expired (redirected to sign-in). Click 'Connect YouTube' again.")
        if "consent.youtube.com" in low:
            raise RuntimeError("YouTube is showing a consent screen. Open 'Connect YouTube' and accept it first.")
        m = re.search(r"/channel/([^/?#]+)", cur)
        if m:
            channel_id = m.group(1)
            break
        page.wait_for_timeout(600)

    # Strategy 1: Direct YouTube Studio upload URL (works regardless of Create button UI / language)
    if channel_id:
        upload_url = f"https://studio.youtube.com/channel/{channel_id}/videos/upload?d=ud"
        try:
            page.goto(upload_url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            _dismiss_youtube_studio_popups(page)
            if _has_file_input(8000):
                return
        except Exception:
            pass

    # Strategy 2: Direct Upload button on Studio dashboard / header
    direct_upload_selectors = (
        "#upload-icon, ytcp-button#upload-icon, ytcp-icon-button#upload-icon, "
        "a#upload-icon, a[test-id='upload-icon-url'], "
        "button[aria-label*='Upload videos' i], button[aria-label*='Upload video' i], "
        "ytcp-button:has-text('Upload videos'), ytcp-button:has-text('Upload video')"
    )
    try:
        direct_btn = page.locator(direct_upload_selectors).first
        direct_btn.wait_for(state="visible", timeout=6000)
        direct_btn.click(timeout=10000)
        page.wait_for_timeout(1200)
        if _has_file_input(6000):
            return
    except Exception:
        pass

    # Strategy 3: Create button -> Upload videos menu item (expanded selectors for newer Studio UI)
    create_selectors = (
        "#create-icon, ytcp-button#create-icon, "
        "ytcp-button-shape button[aria-label*='Create' i], "
        "button[aria-label='Create'], button[aria-label*='Create' i], "
        "ytcp-button:has-text('Create'), button:has-text('Create')"
    )
    try:
        _dismiss_youtube_studio_popups(page)
        create_btn = page.locator(create_selectors).first
        create_btn.wait_for(state="visible", timeout=15000)
        create_btn.click(timeout=12000)
        page.wait_for_timeout(1000)

        upload_item = page.locator(
            "tp-yt-paper-item#text-item-0, "
            "tp-yt-paper-item:has-text('Upload videos'), "
            "tp-yt-paper-item:has-text('Upload video'), "
            "ytd-compact-link-renderer:has-text('Upload video')"
        ).first
        upload_item.wait_for(state="visible", timeout=15000)
        upload_item.click(timeout=12000)
        page.wait_for_timeout(1200)
        if _has_file_input(8000):
            return
    except Exception as exc:
        cur_url = page.url or "unknown"
        raise RuntimeError(
            f"Could not open YouTube Studio upload dialog on {cur_url}. "
            f"Make sure your account has a YouTube channel created and is still signed in. ({exc})"
        )

    raise RuntimeError(f"Upload dialog opened on {page.url or 'unknown'}, but file picker was not found.")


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
    if not mp4_path.exists():
        return {"status": "error", "message": f"Rendered video not found: {mp4_path}"}

    from playwright.sync_api import sync_playwright

    title = (clip.copy_pack.youtube_title or clip.title or "ClipForge Short").strip()[:100]
    description = (clip.copy_pack.youtube_description or "").strip()[:5000]
    step = "starting_browser"

    with sync_playwright() as p:
        context = _launch_upload_context(p, pdir, width=1280, height=900)
        page = None
        try:
            page = context.pages[0] if context.pages else context.new_page()
            step = "opening_studio"
            page.goto("https://studio.youtube.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)

            cur_url = (page.url or "").lower()
            if "accounts.google.com" in cur_url or "signin" in cur_url:
                _update_platform_meta("youtube", connected=False, error="Session expired — reconnect YouTube.")
                return {
                    "status": "error",
                    "message": "Your YouTube session expired. Click 'Connect YouTube' to sign in again.",
                }

            # Open Upload dialog (direct URL first, then dashboard/Create button fallbacks)
            step = "opening_upload_dialog"
            _open_youtube_upload_dialog(page)

            # Attach MP4 file
            step = "attaching_mp4"
            file_input = page.locator(
                "input[type='file'][name='Filedata'], ytcp-uploads-file-picker input[type='file'], input[type='file']"
            ).first
            file_input.wait_for(state="attached", timeout=20000)
            file_input.set_input_files(str(mp4_path.resolve()), timeout=30000)
            page.wait_for_timeout(4000)

            # Fill title & description (emoji/newline safe)
            step = "filling_metadata"
            title_box = page.locator(
                "#title-textarea #textbox, div#textbox[aria-label*='Add a title' i], div#textbox[aria-label*='title' i]"
            ).first
            title_box.wait_for(state="visible", timeout=30000)
            _replace_field_text(page, title_box, title)

            if description:
                desc_box = page.locator(
                    "#description-textarea #textbox, div#textbox[aria-label*='tell viewers' i], "
                    "div#textbox[aria-label*='description' i]"
                ).first
                if desc_box.is_visible(timeout=5000):
                    _replace_field_text(page, desc_box, description)

            # Select "No, it's not made for kids"
            step = "audience_selection"
            not_kids = page.locator(
                "tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']"
            ).first
            if not_kids.is_visible(timeout=8000):
                not_kids.click()
                page.wait_for_timeout(400)

            # Step through Details -> Elements -> Checks -> Visibility (stop as soon as Visibility appears)
            step = "advancing_to_visibility"
            next_btn = page.locator("#next-button").first
            vis_marker = page.locator(
                "tp-yt-paper-radio-button[name='PUBLIC'], #schedule-radio-button, tp-yt-paper-radio-button[name='PRIVATE']"
            ).first
            for _ in range(5):
                if vis_marker.is_visible(timeout=1200):
                    break
                if _wait_for_button_enabled(page, next_btn, timeout_sec=15):
                    next_btn.click()
                    page.wait_for_timeout(1200)
                else:
                    break

            # Visibility selection: native YouTube Studio Schedule vs immediate visibility
            step = "setting_visibility"
            scheduled_label: Optional[str] = None
            if publish_at:
                scheduled_label = _apply_youtube_studio_schedule(page, publish_at)
            else:
                vis_map = {"private": "PRIVATE", "unlisted": "UNLISTED", "public": "PUBLIC"}
                radio_name = vis_map.get(privacy, "PUBLIC")
                vis_radio = page.locator(f"tp-yt-paper-radio-button[name='{radio_name}']").first
                vis_radio.wait_for(state="visible", timeout=15000)
                vis_radio.click()
                page.wait_for_timeout(600)

            # Capture Short URL if shown in the dialog
            result_url = None
            try:
                link_el = page.locator("a.ytcp-video-info[href*='youtu'], a[href*='youtube.com/shorts/']").first
                if link_el.is_visible(timeout=3000):
                    result_url = link_el.get_attribute("href")
            except Exception:
                pass

            # Wait for video bytes to finish uploading before clicking Publish/Schedule
            step = "waiting_for_upload_bytes"
            _wait_for_youtube_upload_complete(page, timeout_sec=300)

            step = "clicking_publish"
            done_btn = page.locator("#done-button").first
            if not _wait_for_button_enabled(page, done_btn, timeout_sec=30):
                raise RuntimeError("Publish/Schedule button stayed disabled (upload/checks may still be blocked).")
            done_btn.click()

            # Wait for confirmation dialog ("Video published" / "Video scheduled")
            step = "waiting_confirmation"
            confirmed = False
            for _ in range(15):
                try:
                    if page.locator(
                        "ytcp-video-share-dialog, text=/Video (published|scheduled)|Share a link/i"
                    ).first.is_visible(timeout=1000):
                        confirmed = True
                        break
                except Exception:
                    pass
                page.wait_for_timeout(1500)

            if not confirmed:
                shot = _save_error_screenshot(page, "youtube")
                return {
                    "status": "error",
                    "message": (
                        "YouTube Publish was clicked, but confirmation did not appear. "
                        "Check YouTube Studio before retrying."
                        + (f" (Screenshot saved: {shot})" if shot else "")
                    ),
                }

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
            shot = _save_error_screenshot(page, "youtube") if page else None
            return {
                "status": "error",
                "message": (
                    f"YouTube upload failed at step '{step}': {str(exc)[:280]}"
                    + (f" (Screenshot: {shot})" if shot else "")
                ),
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
    if not mp4_path.exists():
        return {"status": "error", "message": f"Rendered video not found: {mp4_path}"}

    from playwright.sync_api import sync_playwright

    caption = (clip.copy_pack.instagram_caption or "").strip()[:2200]
    step = "starting_browser"

    with sync_playwright() as p:
        context = _launch_upload_context(p, pdir, width=1280, height=900)
        page = None
        try:
            page = context.pages[0] if context.pages else context.new_page()
            step = "opening_instagram"
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)

            cur_url = (page.url or "").lower()
            if "accounts/login" in cur_url or "challenge" in cur_url:
                _update_platform_meta("instagram", connected=False, error="Session expired — reconnect Instagram.")
                return {
                    "status": "error",
                    "message": "Your Instagram session expired or needs verification. Click 'Connect Instagram' to sign in again.",
                }

            # Dismiss common "Turn on Notifications" / "Save Info" dialogs
            for label in ("Not Now", "Not now"):
                try:
                    btn = page.locator(f"button:has-text('{label}')").first
                    if btn.is_visible(timeout=1500):
                        btn.click()
                        page.wait_for_timeout(500)
                except Exception:
                    pass

            # Click "Create" nav link (click parent link/button, NOT the inner <svg>)
            step = "clicking_create"
            create_btn = page.locator(
                "a:has(svg[aria-label='New post']), div[role='button']:has(svg[aria-label='New post']), "
                "a:has(svg[aria-label='Create']), div[role='button']:has(svg[aria-label='Create']), "
                "span:text-is('Create'), a:has-text('Create')"
            ).first
            create_btn.wait_for(state="visible", timeout=20000)
            create_btn.click(timeout=15000)
            page.wait_for_timeout(1200)

            # Some layouts show a submenu ("Post" / "Create post")
            post_option = page.locator(
                "a:has-text('Post'), div[role='menuitem']:has-text('Post'), span:text-is('Post')"
            ).first
            try:
                if post_option.is_visible(timeout=2000):
                    post_option.click()
                    page.wait_for_timeout(1000)
            except Exception:
                pass

            # Attach MP4 file (handle either direct input[type=file] or 'Select from computer' file chooser)
            step = "attaching_mp4"
            dialog = page.locator("div[role='dialog']").first
            file_input = dialog.locator("input[type='file']").first
            attached = False
            try:
                if file_input.count() > 0:
                    file_input.set_input_files(str(mp4_path.resolve()), timeout=20000)
                    attached = True
            except Exception:
                attached = False

            if not attached:
                select_btn = page.locator("button:has-text('Select from computer'), button:has-text('Select From Computer')").first
                if select_btn.is_visible(timeout=8000):
                    with page.expect_file_chooser(timeout=15000) as fc_info:
                        select_btn.click()
                    fc_info.value.set_files(str(mp4_path.resolve()))
                    attached = True
                else:
                    fallback_input = page.locator("input[type='file']").first
                    fallback_input.set_input_files(str(mp4_path.resolve()), timeout=20000)
                    attached = True

            page.wait_for_timeout(3500)

            # Dismiss optional "Video posts are now shared as reels" popup
            ok_btn = page.locator("button:has-text('OK')").first
            try:
                if ok_btn.is_visible(timeout=2500):
                    ok_btn.click()
                    page.wait_for_timeout(600)
            except Exception:
                pass

            # Keep vertical 9:16 crop (avoid cropping Reels into 1:1 squares)
            step = "setting_aspect_ratio"
            try:
                crop_btn = page.locator(
                    "button:has(svg[aria-label='Select crop']), div[role='button']:has(svg[aria-label='Select crop'])"
                ).first
                if crop_btn.is_visible(timeout=2500):
                    crop_btn.click()
                    page.wait_for_timeout(500)
                    ratio_opt = page.locator(
                        "div[role='button']:has-text('9:16'), span:text-is('9:16'), "
                        "div[role='button']:has-text('Original'), span:text-is('Original')"
                    ).first
                    if ratio_opt.is_visible(timeout=2000):
                        ratio_opt.click()
                        page.wait_for_timeout(500)
            except Exception:
                pass

            # Advance through Crop -> Edit/Cover -> Caption (stop when caption box appears)
            step = "advancing_to_caption"
            cap_box = page.locator(
                "div[role='dialog'] div[aria-label='Write a caption...'], "
                "div[role='dialog'] textarea[aria-label='Write a caption...'], "
                "div[aria-label='Write a caption...'], textarea[aria-label='Write a caption...']"
            ).first
            for _ in range(3):
                if cap_box.is_visible(timeout=1500):
                    break
                next_btn = page.locator(
                    "div[role='dialog'] div[role='button']:text-is('Next'), "
                    "div[role='dialog'] button:text-is('Next'), "
                    "div[role='button']:text-is('Next'), button:text-is('Next')"
                ).first
                if _wait_for_button_enabled(page, next_btn, timeout_sec=20):
                    next_btn.click()
                    page.wait_for_timeout(1500)
                else:
                    break

            # Enter caption (emoji/newline safe)
            step = "filling_caption"
            if caption and cap_box.is_visible(timeout=10000):
                _replace_field_text(page, cap_box, caption)

            # Click Share
            step = "clicking_share"
            share_btn = page.locator(
                "div[role='dialog'] div[role='button']:text-is('Share'), "
                "div[role='dialog'] button:text-is('Share'), "
                "div[role='button']:text-is('Share'), button:text-is('Share')"
            ).first
            if not _wait_for_button_enabled(page, share_btn, timeout_sec=20):
                raise RuntimeError("Instagram Share button not found or stayed disabled.")
            share_btn.click()

            # Wait up to 3 minutes for Reel upload/processing confirmation
            step = "waiting_confirmation"
            shared = False
            for _ in range(90):
                try:
                    if page.locator("text=/has been shared|Reel shared|Post shared|Your reel/i").first.is_visible(timeout=1000):
                        shared = True
                        break
                    if page.locator("text=/couldn't be shared|try again|something went wrong/i").first.is_visible(timeout=500):
                        shot = _save_error_screenshot(page, "instagram")
                        return {
                            "status": "error",
                            "message": (
                                "Instagram rejected the upload (check file format/size or account restrictions)."
                                + (f" (Screenshot: {shot})" if shot else "")
                            ),
                        }
                except Exception:
                    pass
                page.wait_for_timeout(2000)

            if not shared:
                shot = _save_error_screenshot(page, "instagram")
                return {
                    "status": "error",
                    "message": (
                        "Instagram upload started, but confirmation timed out after 3 minutes. "
                        "Check your profile before retrying."
                        + (f" (Screenshot: {shot})" if shot else "")
                    ),
                }

            return {
                "status": "published",
                "platform": "instagram",
                "media_id": "",
                "via": "browser",
                "message": "Published directly to Instagram Reels via your connected account!",
            }
        except Exception as exc:
            shot = _save_error_screenshot(page, "instagram") if page else None
            return {
                "status": "error",
                "message": (
                    f"Instagram upload failed at step '{step}': {str(exc)[:280]}"
                    + (f" (Screenshot: {shot})" if shot else "")
                ),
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
