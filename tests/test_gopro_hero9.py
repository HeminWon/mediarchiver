import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediarchiver.common.external import CommandLoadResult
from mediarchiver.rename.metadata import FileMetadataContext
from mediarchiver.rename.rules.gopro.detectors.hero9 import Hero9Detector
from mediarchiver.rename.service import build_rename_plan


def gopro_context(path, exif_metadata, ffprobe_metadata=None, *, is_video=True):
    return FileMetadataContext(
        file_path=str(path),
        exif_result=CommandLoadResult(tool_name="exiftool", data=exif_metadata),
        ffprobe_result=(
            CommandLoadResult(tool_name="ffprobe", data=ffprobe_metadata)
            if ffprobe_metadata is not None
            else None
        ),
        exif_metadata=exif_metadata,
        ffprobe_metadata=ffprobe_metadata,
        media_date=None,
        is_image=not is_video,
        is_video=is_video,
        is_live_photo_video=False,
    )


class GoProHero9Tests(unittest.TestCase):
    def test_issue_1_gopro_gx_video_matches_without_make_tag(self):
        exif = {
            "FileName": "GX010097.MP4",
            "CreateDate": "2021:06:14 16:01:44",
            "Model": "HERO9 Black",
            "FirmwareVersion": "HD9.01.01.52.00",
            "CompressorID": "hvc1",
            "ImageWidth": 3840,
            "ImageHeight": 2160,
            "VideoFrameRate": 25,
        }
        ffprobe = {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "codec_tag_string": "hvc1",
                    "width": 3840,
                    "height": 2160,
                    "avg_frame_rate": "25/1",
                }
            ]
        }
        context = gopro_context("GX010097.MP4", exif, ffprobe)
        match = Hero9Detector().match_media(context)
        self.assertTrue(match.matched)
        self.assertIn("filename=gopro_gx_sequence", match.reasons)
        self.assertIn("metadata=model_hero9_black", match.reasons)
        self.assertIn("metadata=firmware_hd9", match.reasons)
        self.assertNotIn("metadata=make_gopro", match.reasons)

    def test_gopro_video_without_make_or_firmware_or_gpmd_is_not_matched(self):
        context = gopro_context(
            "GX010097.MP4",
            {"Model": "HERO9 Black", "CreateDate": "2021:06:14 16:01:44"},
            {"streams": [{"codec_type": "video", "codec_name": "hevc"}]},
        )
        self.assertFalse(Hero9Detector().match_media(context).matched)

    def test_auto_plan_renames_issue_1_video_and_thm_sidecar(self):
        exif = {
            "CreateDate": "2021:06:14 16:01:44",
            "Model": "HERO9 Black",
            "FirmwareVersion": "HD9.01.01.52.00",
        }
        ffprobe = {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "codec_tag_string": "hvc1",
                    "width": 3840,
                    "height": 2160,
                    "avg_frame_rate": "25/1",
                }
            ]
        }
        with TemporaryDirectory() as directory:
            video_path = Path(directory) / "GX010097.MP4"
            thm_path = Path(directory) / "GX010097.THM"
            video_path.touch()
            thm_path.touch()
            context = gopro_context(video_path, exif, ffprobe)
            with patch(
                "mediarchiver.rename.service.prefetch_file_contexts",
                return_value={str(video_path): context},
            ):
                plan = build_rename_plan(directory)

            by_name = {Path(item.source).name: item for item in plan.items}
            self.assertEqual(by_name["GX010097.MP4"].status, "ready")
            self.assertEqual(
                Path(by_name["GX010097.MP4"].destination).name,
                "20210614-160144_GoPro-HERO9_4K-25FPS-HEVC_0097.MP4",
            )
            self.assertEqual(by_name["GX010097.THM"].status, "ready")
            self.assertEqual(
                Path(by_name["GX010097.THM"].destination).name,
                "20210614-160144_GoPro-HERO9_4K-25FPS-HEVC_0097.THM",
            )

    def test_video_missing_ffprobe_metadata_is_invalid(self):
        exif = {
            "CreateDate": "2021:06:14 16:01:44",
            "Model": "HERO9 Black",
            "FirmwareVersion": "HD9.01.01.52.00",
        }
        with TemporaryDirectory() as directory:
            video_path = Path(directory) / "GX010097.MP4"
            video_path.touch()
            context = gopro_context(video_path, exif, ffprobe_metadata=None)
            with patch(
                "mediarchiver.rename.service.prefetch_file_contexts",
                return_value={str(video_path): context},
            ):
                plan = build_rename_plan(directory)

            self.assertEqual(len(plan.items), 1)
            self.assertEqual(plan.items[0].status, "invalid")
            self.assertEqual(plan.items[0].reason, "missing_ffprobe_metadata")


if __name__ == "__main__":
    unittest.main()
