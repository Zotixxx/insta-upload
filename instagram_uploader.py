import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".m4v"}
APP_DIR = Path.home() / ".insta-video-uploader"
PROFILE_DIR = APP_DIR / "browser-profile"
STATE_FILE = APP_DIR / "uploaded.json"
FILE_INPUT_TIMEOUT_MS = 120_000
CROP_SCREEN_TIMEOUT_MS = 120_000


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as video:
        for chunk in iter(lambda: video.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def caption_from_filename(path):
    title = re.sub(r"^\d+[_\s.-]+", "", path.stem)
    title, timestamp_removed = re.subn(
        r"^(?:(?:\d+h)?\d+m\d+(?:\.\d+)?s|\d{1,2}:\d{2}(?::\d{2})?)[_\s.-]+",
        "",
        title,
        flags=re.IGNORECASE,
    )
    if timestamp_removed:
        title = re.sub(r"^s\d+[_\s.-]+", "", title, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", title.replace("_", " ").replace("-", " ")).strip()


def load_manifest(path):
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as manifest_file:
        data = json.load(manifest_file)
    if not isinstance(data, dict):
        raise ValueError(f"Upload history must be a JSON object: {path}")
    return data


def save_manifest(path, manifest):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as manifest_file:
            temporary_path = Path(manifest_file.name)
            json.dump(manifest, manifest_file, indent=2)
            manifest_file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def acquire_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as error:
        raise RuntimeError(
            f"Another uploader may be running (lock file exists: {path}). "
            "If no uploader is running, remove that lock file and retry."
        ) from error


def click_text(page, label, timeout=10_000):
    if label == "Create":
        new_post_link = page.locator('a:has(svg[aria-label="New post"])').filter(
            visible=True
        )
        try:
            new_post_link.first.click(timeout=timeout)
            return
        except PlaywrightTimeoutError:
            pass

    candidates = (
        page.get_by_text(label, exact=True),
        page.get_by_role("button", name=label, exact=True),
        page.get_by_role("menuitem", name=label, exact=True),
        page.get_by_role("link", name=label, exact=True),
    )
    last_error = None
    for candidate in candidates:
        try:
            candidate.filter(visible=True).first.click(timeout=timeout)
            return
        except PlaywrightTimeoutError as error:
            last_error = error
    raise RuntimeError(
        f"Could not find a clickable Instagram control labelled {label!r}."
    ) from last_error


def is_login_page(page):
    return "/accounts/login" in page.url or page.locator(
        'input[name="username"]'
    ).count() > 0


def prepare_login(page):
    page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
    if is_login_page(page):
        print(
            "Log in to Instagram in the opened browser, complete any prompts, "
            "then return here."
        )
        input("Press Enter after login is complete: ")
        page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
        if is_login_page(page):
            raise RuntimeError(
                "Instagram still appears to be logged out. Log in and run again."
            )


def find_caption_field(page):
    selectors = (
        'textarea[aria-label*="caption" i]',
        'textarea[placeholder*="caption" i]',
        '[contenteditable="true"][aria-label*="caption" i]',
        '[contenteditable="true"][role="textbox"]',
        '[contenteditable="true"][data-lexical-editor="true"]',
    )
    for selector in selectors:
        field = page.locator(selector).last
        if field.count() and field.is_visible():
            return field
    return None


def wait_for_caption_field(page):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        field = find_caption_field(page)
        if field is not None:
            return field
        next_button = page.get_by_role("button", name="Next", exact=True).last
        if next_button.count() and next_button.is_visible():
            next_button.click()
            page.wait_for_timeout(700)
            continue
        page.wait_for_timeout(300)
    raise RuntimeError(
        "Instagram did not show a caption field after selecting the Reel. "
        "The upload flow may have changed; no upload was marked complete."
    )


def select_reel_crop_ratio(page):
    crop_dialog = page.get_by_role("dialog", name="Crop")
    try:
        crop_dialog.wait_for(state="visible", timeout=CROP_SCREEN_TIMEOUT_MS)
    except PlaywrightTimeoutError as error:
        raise RuntimeError(
            "Instagram did not show the Reel crop screen after selecting the video."
        ) from error

    crop_menu_button = crop_dialog.locator(
        'button:has(svg[aria-label="Select crop"])'
    )
    try:
        crop_menu_button.click(timeout=10_000)
    except PlaywrightTimeoutError as error:
        raise RuntimeError(
            "Could not open Instagram's crop-ratio menu using the Select crop "
            "button."
        ) from error

    ratio_option = crop_dialog.get_by_text("9:16", exact=True).filter(visible=True)
    try:
        ratio_option.first.click(timeout=10_000)
    except PlaywrightTimeoutError as error:
        raise RuntimeError(
            "Instagram's crop-ratio menu opened, but its 9:16 option was not found."
        ) from error


def wait_for_upload_completion(page, video_path):
    success_messages = (
        "Your reel has been shared",
        "Your post has been shared",
        "Reel shared",
    )
    last_notice = time.monotonic()
    while True:
        for message in success_messages:
            if page.get_by_text(re.compile(re.escape(message), re.I)).count():
                return
        if time.monotonic() - last_notice >= 60:
            print(
                f"Still waiting for Instagram to finish uploading {video_path.name!r}; "
                "the browser will remain open."
            )
            last_notice = time.monotonic()
        page.wait_for_timeout(1000)


def dismiss_share_confirmation(page):
    click_text(page, "Done")
    confirmation = page.get_by_text(
        re.compile(r"Your (?:reel|post) has been shared|Reel shared", re.I)
    ).filter(visible=True)
    try:
        confirmation.first.wait_for(state="hidden", timeout=15_000)
    except PlaywrightTimeoutError as error:
        raise RuntimeError(
            "Instagram confirmed the upload, but its share confirmation did not "
            "close. The upload is saved in history; rerun to continue with the "
            "remaining videos."
        ) from error


def upload_reel(page, video_path):
    click_text(page, "Create")
    click_text(page, "Post")

    file_input = page.locator('input[type="file"]').last
    try:
        file_input.wait_for(state="attached", timeout=15_000)
    except PlaywrightTimeoutError as error:
        raise RuntimeError(
            "Instagram did not open the Reel file picker."
        ) from error
    file_input.set_input_files(str(video_path), timeout=FILE_INPUT_TIMEOUT_MS)

    select_reel_crop_ratio(page)
    caption_field = wait_for_caption_field(page)
    caption_field.fill(caption_from_filename(video_path))
    click_text(page, "Share")
    wait_for_upload_completion(page, video_path)


def main():
    parser = argparse.ArgumentParser(
        description="Upload new videos from a folder to Instagram as Reels."
    )
    parser.add_argument("folder", type=Path, help="Folder containing video files")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List videos that would upload without opening Instagram",
    )
    parser.add_argument(
        "--max-uploads",
        type=int,
        help="Upload at most this many new videos in one run",
    )
    args = parser.parse_args()
    if args.max_uploads is not None and args.max_uploads < 1:
        parser.error("--max-uploads must be at least 1")

    folder = args.folder.expanduser().resolve()
    if not folder.is_dir():
        parser.error(f"not a folder: {folder}")

    manifest = load_manifest(STATE_FILE)
    videos = sorted(
        (
            path
            for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
        ),
        key=lambda path: path.name.casefold(),
    )
    pending = []
    for video in videos:
        digest = sha256_file(video)
        if digest in manifest:
            print(f"SKIP (already uploaded): {video.name}")
        else:
            pending.append((video, digest))

    if args.max_uploads is not None:
        pending = pending[: args.max_uploads]

    if not pending:
        print("No new videos to upload.")
        return 0

    if args.dry_run:
        for video, _ in pending:
            print(f"WOULD UPLOAD: {video.name} | Caption: {caption_from_filename(video)}")
        return 0

    APP_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = APP_DIR / "uploader.lock"
    lock_fd = acquire_lock(lock_path)
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR),
                headless=False,
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                prepare_login(page)
                total_to_upload = len(pending)
                uploaded_count = 0
                for video, digest in pending:
                    print(f"Uploading Reel: {video.name}")
                    upload_reel(page, video)
                    manifest[digest] = {
                        "filename": video.name,
                        "uploaded_at": datetime.now(timezone.utc).isoformat(),
                    }
                    save_manifest(STATE_FILE, manifest)
                    uploaded_count += 1
                    print(
                        f"UPLOADED [{uploaded_count}/{total_to_upload}]: "
                        f"{video.name}"
                    )
                    dismiss_share_confirmation(page)
                print(
                    f"Upload count: {uploaded_count}/{total_to_upload} "
                    "new video(s) uploaded this run."
                )
            finally:
                context.close()
    finally:
        os.close(lock_fd)
        lock_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1)
