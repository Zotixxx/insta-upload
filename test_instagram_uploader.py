import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from instagram_uploader import (
    caption_from_filename,
    dismiss_share_confirmation,
    load_manifest,
    main,
    save_manifest,
    select_reel_crop_ratio,
    sha256_file,
    wait_for_upload_completion,
)


class UploaderHelpersTests(unittest.TestCase):
    def test_max_uploads_limits_dry_run_to_first_video(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            folder = Path(temporary_directory)
            (folder / "002_second.mp4").write_bytes(b"second")
            (folder / "001_first.mp4").write_bytes(b"first")
            output = io.StringIO()

            with patch.object(
                sys,
                "argv",
                ["instagram_uploader.py", str(folder), "--max-uploads", "1", "--dry-run"],
            ), redirect_stdout(output):
                self.assertEqual(main(), 0)

            self.assertIn("WOULD UPLOAD: 001_first.mp4", output.getvalue())
            self.assertNotIn("WOULD UPLOAD: 002_second.mp4", output.getvalue())

    def test_caption_uses_cleaned_filename(self):
        self.assertEqual(
            caption_from_filename(Path("summer_trip-highlights.mp4")),
            "summer trip highlights",
        )

    def test_caption_removes_sequence_timestamp_and_segment_prefix(self):
        self.assertEqual(
            caption_from_filename(
                Path("001_0h02m31s_s7_Stunt_Jump_FAILS_Then_Cops_ID_Him.mp4")
            ),
            "Stunt Jump FAILS Then Cops ID Him",
        )

    def test_upload_confirmation_waits_beyond_previous_timeout(self):
        class FakeLocator:
            def __init__(self, page):
                self.page = page

            def count(self):
                return int(self.page.elapsed_ms >= 121_000)

        class FakePage:
            def __init__(self):
                self.elapsed_ms = 0

            def get_by_text(self, _message):
                return FakeLocator(self)

            def wait_for_timeout(self, milliseconds):
                self.elapsed_ms += milliseconds

        page = FakePage()
        with redirect_stdout(io.StringIO()):
            wait_for_upload_completion(page, Path("slow-video.mp4"))
        self.assertGreaterEqual(page.elapsed_ms, 121_000)

    def test_share_confirmation_is_dismissed_before_next_upload(self):
        class FakeLocator:
            def __init__(self, page):
                self.page = page

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            def click(self, **_kwargs):
                self.page.done_clicked = True

            def wait_for(self, state, timeout):
                self.page.waited_for_hidden_confirmation = (
                    state == "hidden" and timeout == 15_000
                )

        class FakePage:
            def __init__(self):
                self.done_clicked = False
                self.waited_for_hidden_confirmation = False

            def get_by_text(self, *_args, **_kwargs):
                return FakeLocator(self)

            def get_by_role(self, *_args, **_kwargs):
                return FakeLocator(self)

        page = FakePage()
        dismiss_share_confirmation(page)

        self.assertTrue(page.done_clicked)
        self.assertTrue(page.waited_for_hidden_confirmation)

    def test_selects_vertical_reel_crop_ratio(self):
        class FakeLocator:
            def __init__(self, page, label):
                self.page = page
                self.label = label

            @property
            def first(self):
                return self

            def filter(self, **_kwargs):
                return self

            def wait_for(self, state, timeout):
                self.page.crop_screen_waited_for = (
                    self.label == "dialog"
                    and state == "visible"
                    and timeout == 120_000
                )

            def click(self, **_kwargs):
                self.page.clicked_labels.append(self.label)

            def locator(self, selector):
                self.page.crop_button_selector = selector
                return FakeLocator(self.page, "Select crop")

            def get_by_text(self, label, **_kwargs):
                return FakeLocator(self.page, label)

        class FakePage:
            def __init__(self):
                self.crop_screen_waited_for = False
                self.clicked_labels = []
                self.crop_button_selector = None

            def get_by_role(self, role, name):
                self.crop_dialog = (role, name)
                return FakeLocator(self, "dialog")

        page = FakePage()
        select_reel_crop_ratio(page)

        self.assertTrue(page.crop_screen_waited_for)
        self.assertEqual(page.crop_dialog, ("dialog", "Crop"))
        self.assertEqual(
            page.crop_button_selector,
            'button:has(svg[aria-label="Select crop"])',
        )
        self.assertEqual(page.clicked_labels, ["Select crop", "9:16"])

    def test_hash_is_content_based(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            folder = Path(temporary_directory)
            first = folder / "first.mp4"
            second = folder / "renamed.mov"
            first.write_bytes(b"same video bytes")
            second.write_bytes(b"same video bytes")

            self.assertEqual(sha256_file(first), sha256_file(second))

    def test_manifest_round_trips(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "state" / "uploaded.json"
            expected = {"video-hash": {"filename": "clip.mp4"}}

            save_manifest(manifest_path, expected)

            self.assertEqual(load_manifest(manifest_path), expected)

    def test_missing_manifest_is_empty(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "missing.json"

            self.assertEqual(load_manifest(manifest_path), {})

    def test_non_object_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            manifest_path = Path(temporary_directory) / "uploaded.json"
            manifest_path.write_text(json.dumps([]), encoding="utf-8")

            with self.assertRaises(ValueError):
                load_manifest(manifest_path)


if __name__ == "__main__":
    unittest.main()
