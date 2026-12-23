import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediarchiver.common.external import CommandLoadResult
from mediarchiver.rename.metadata import FileMetadataContext
from mediarchiver.rename.rules.apple.detectors.screenshot import AppleScreenshotDetector
from mediarchiver.rename.service import build_rename_plan


def screenshot_context(path, metadata):
    return FileMetadataContext(
        file_path=str(path),
        exif_result=CommandLoadResult(tool_name="exiftool", data=metadata),
        ffprobe_result=None,
        exif_metadata=metadata,
        ffprobe_metadata=None,
        media_date=None,
        is_image=True,
        is_video=False,
        is_live_photo_video=False,
    )


class AppleScreenshotTests(unittest.TestCase):
    def test_explicit_screenshot_marker_does_not_require_apple_metadata(self):
        for field in ("UserComment", "ImageDescription", "Description"):
            with self.subTest(field=field):
                context = screenshot_context("IMG_9348.PNG", {field: " Screenshot "})
                reasons = AppleScreenshotDetector().match_media(context)
                self.assertEqual(reasons, ("extension=png", f"metadata:{field}=screenshot"))

    def test_apple_metadata_remains_in_match_evidence(self):
        context = screenshot_context("IMG_9348.png", {
            "UserComment": "Screenshot", "Make": "Apple", "Model": "iPhone 14 Pro",
        })
        reasons = AppleScreenshotDetector().match_media(context)
        self.assertIn("metadata:Make=apple", reasons)
        self.assertIn("metadata:Model=apple_device", reasons)

    def test_png_without_screenshot_marker_is_not_matched(self):
        context = screenshot_context("IMG_9348.PNG", {
            "Make": "Apple", "ImageWidth": 1179, "ImageHeight": 2556,
        })
        self.assertEqual(AppleScreenshotDetector().match_media(context), ())

    def test_non_png_with_screenshot_marker_is_not_matched(self):
        context = screenshot_context("IMG_9348.JPG", {
            "UserComment": "Screenshot", "Make": "Apple",
        })
        self.assertEqual(AppleScreenshotDetector().match_media(context), ())

    def test_auto_plan_names_screenshot_without_apple_metadata(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "IMG_9348.PNG"
            path.touch()
            context = screenshot_context(path, {
                "UserComment": "Screenshot",
                "DateTimeOriginal": "2026:12:17 19:28:43",
            })
            with patch(
                "mediarchiver.rename.service.prefetch_file_contexts",
                return_value={str(path): context},
            ):
                plan = build_rename_plan(directory)
            self.assertEqual(len(plan.items), 1)
            item = plan.items[0]
            self.assertEqual(item.status, "ready")
            self.assertEqual(item.details["rule"], "apple:screenshot")
            self.assertEqual(item.details["required"]["device_unit"], "Unknown")
            self.assertEqual(
                Path(item.destination).name, "20261217-192843_Screenshot_9348.PNG"
            )

    def test_auto_plan_keeps_apple_name_when_source_is_known(self):
        for apple_metadata in (
            {"Make": "Apple"},
            {"Model": "iPhone 14 Pro"},
            {"ProfileCreator": "Apple Computer Inc."},
            {"Software": "iOS 27.1"},
        ):
            with self.subTest(metadata=apple_metadata), TemporaryDirectory() as directory:
                path = Path(directory) / "IMG_9348.PNG"
                path.touch()
                context = screenshot_context(path, {
                    "UserComment": "Screenshot",
                    "DateTimeOriginal": "2026:12:17 19:28:43",
                    **apple_metadata,
                })
                with patch(
                    "mediarchiver.rename.service.prefetch_file_contexts",
                    return_value={str(path): context},
                ):
                    plan = build_rename_plan(directory)
                ready_items = [item for item in plan.items if item.status == "ready"]
                self.assertEqual(len(ready_items), 1)
                item = ready_items[0]
                self.assertEqual(item.details["rule"], "apple:screenshot")
                self.assertEqual(item.details["required"]["device_unit"], "Apple")
                self.assertEqual(
                    Path(item.destination).name, "20261217-192843_Apple_Screenshot_9348.PNG"
                )

    def test_screenshot_without_capture_date_remains_invalid(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "IMG_9348.PNG"
            path.touch()
            context = screenshot_context(path, {"UserComment": "Screenshot"})
            with patch(
                "mediarchiver.rename.service.prefetch_file_contexts",
                return_value={str(path): context},
            ):
                plan = build_rename_plan(directory)
            self.assertEqual(len(plan.items), 1)
            self.assertEqual(plan.items[0].status, "invalid")
            self.assertEqual(plan.items[0].reason, "missing_date")


if __name__ == "__main__":
    unittest.main()
