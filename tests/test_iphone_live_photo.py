import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediarchiver.common.external import CommandLoadResult
from mediarchiver.common.tool import is_img, is_live_photo_video_from_metadata, is_vid
from mediarchiver.rename.metadata import FileMetadataContext
from mediarchiver.rename.service import build_rename_plan


class IPhoneLivePhotoTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.source_dir = Path(self.temp_dir.name)
        self.contexts = {}

    def add_media(self, name, metadata):
        path = self.source_dir / name
        path.touch()
        video = is_vid(name)
        ffprobe = {
            "streams": [{
                "codec_type": "video",
                "width": 1920,
                "height": 1440,
                "avg_frame_rate": "2963/100",
                "codec_name": "hevc",
            }],
        } if video else None
        context = FileMetadataContext(
            file_path=str(path),
            exif_result=CommandLoadResult(tool_name="exiftool", data=metadata),
            ffprobe_result=CommandLoadResult(tool_name="ffprobe", data=ffprobe) if video else None,
            exif_metadata=metadata,
            ffprobe_metadata=ffprobe,
            media_date=None,
            is_image=is_img(name),
            is_video=video,
            is_live_photo_video=is_live_photo_video_from_metadata(name, metadata),
        )
        self.contexts[str(path)] = context
        return context

    def add_pair(self, image_updates=None, video_updates=None):
        image_metadata = {
            "Make": "Apple",
            "Model": "iPhone 14 Pro",
            "SubSecDateTimeOriginal": "2026:03:14 17:32:41.189+08:00",
            "ContentIdentifier": "live-photo-id",
            "LivePhotoVideoIndex": 5251092,
            "HDRGainMapVersion": "0.1.0.0",
        }
        video_metadata = {
            "Make": "Apple",
            "Model": "iPhone 14 Pro",
            "CreateDate": "2026:03:14 09:32:41",
            "CreationDate": "2026:03:14 17:32:40+08:00",
            "ContentIdentifier": "live-photo-id",
        }
        image_metadata.update(image_updates or {})
        video_metadata.update(video_updates or {})
        return (
            self.add_media("IMG_6660.HEIC", image_metadata),
            self.add_media("IMG_6660.MOV", video_metadata),
        )

    def build_items(self, rule_id=None):
        with patch(
            "mediarchiver.rename.service.prefetch_file_contexts", return_value=self.contexts
        ):
            plan = build_rename_plan(str(self.source_dir), rule_id=rule_id)
        return {Path(item.source).name: item for item in plan.items}

    def assert_pair_names(self, items):
        for extension in ("HEIC", "MOV"):
            item = items[f"IMG_6660.{extension}"]
            self.assertEqual(item.status, "ready")
            self.assertEqual(
                Path(item.destination).name,
                f"20260314-173241_iPhone14Pro_HDR-LivePhoto_6660.{extension}",
            )
            self.assertEqual(item.details["required"]["date"], "20260314-173241")
            self.assertEqual(item.details["optional"]["tech_tags"], "HDR-LivePhoto")

    def test_live_photo_uses_photo_time_and_tags_in_auto_and_explicit_rule(self):
        self.add_pair()
        for rule_id in (None, "apple:iphone"):
            with self.subTest(rule_id=rule_id):
                self.assert_pair_names(self.build_items(rule_id))

    def test_content_identifier_marks_both_files_as_live_photo(self):
        self.add_pair(image_updates={"LivePhotoVideoIndex": None})
        self.assert_pair_names(self.build_items())

    def test_photo_marker_allows_pair_with_missing_video_identifier_and_model(self):
        self.add_pair(video_updates={"Make": None, "Model": None, "ContentIdentifier": None})
        self.assert_pair_names(self.build_items())

    def test_different_content_identifiers_are_not_paired(self):
        self.add_pair(video_updates={"ContentIdentifier": "unrelated-video-id"})
        items = self.build_items()
        self.assertNotEqual(
            Path(items["IMG_6660.HEIC"].destination).stem,
            Path(items["IMG_6660.MOV"].destination).stem,
        )
        self.assertNotIn("live_photo_source", items["IMG_6660.MOV"].details)

    def test_regular_same_stem_photo_and_video_are_named_independently(self):
        self.add_pair(
            image_updates={"ContentIdentifier": None, "LivePhotoVideoIndex": None},
            video_updates={"ContentIdentifier": None},
        )
        items = self.build_items()
        self.assertEqual(
            Path(items["IMG_6660.MOV"].destination).name,
            "20260314-093241_iPhone14Pro_1920x1440-29.63FPS-HEVC_6660.MOV",
        )

    def test_ambiguous_image_pair_is_not_selected(self):
        photo, _ = self.add_pair()
        self.add_media("IMG_6660.JPG", dict(photo.exif_metadata))
        items = self.build_items()
        self.assertNotIn("live_photo_source", items["IMG_6660.MOV"].details)

    def test_standalone_video_keeps_video_tags(self):
        photo, _ = self.add_pair()
        Path(photo.file_path).unlink()
        del self.contexts[photo.file_path]
        item = self.build_items()["IMG_6660.MOV"]
        self.assertEqual(
            Path(item.destination).name,
            "20260314-093241_iPhone14Pro_LivePhoto-1920x1440-29.63FPS-HEVC_6660.MOV",
        )

    def test_paired_video_destination_is_checked_for_existing_file(self):
        self.add_pair()
        destination = self.source_dir / "20260314-173241_iPhone14Pro_HDR-LivePhoto_6660.MOV"
        destination.touch()
        item = self.build_items()["IMG_6660.MOV"]
        self.assertEqual(item.status, "conflict")
        self.assertEqual(item.reason, "destination_exists")
        self.assertEqual(item.destination, str(destination))

    def test_invalid_photo_date_is_not_replaced_with_video_date(self):
        self.add_pair(image_updates={"SubSecDateTimeOriginal": None})
        items = self.build_items()
        for name in ("IMG_6660.HEIC", "IMG_6660.MOV"):
            self.assertEqual(items[name].status, "invalid")
            self.assertEqual(items[name].reason, "missing_date")


if __name__ == "__main__":
    unittest.main()
