import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mediarchiver.archive.executor import apply_archive_item
from mediarchiver.archive.service import build_archive_items
from mediarchiver.rename.plan import RenamePlanItem
from mediarchiver.rename.rules.dji.presets import pocket4p
from mediarchiver.rename.rules.gopro.presets import hero9
from mediarchiver.rename.rules.sony.presets import a7m4
from mediarchiver.rename.service import apply_rename_plan, build_rename_plan


class DestinationConflictTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / "IMG_9348.PNG"
        self.source.write_bytes(b"original")
        metadata = {
            "UserComment": "Screenshot",
            "DateTimeOriginal": "2026:12:17 19:28:43",
        }
        self.enterContext(
            patch("mediarchiver.common.tool.run_json_command", return_value=[metadata])
        )

    def test_archive_preview_checks_media_and_sidecars(self):
        sidecar = self.source.with_suffix(".XMP")
        sidecar.touch()
        for source in (self.source, sidecar):
            with self.subTest(source=source.name), TemporaryDirectory() as target:
                folder = Path(target) / "2026" / "Q4"
                folder.mkdir(parents=True)
                (folder / source.name).symlink_to("missing")
                items = build_archive_items(str(self.root), target)
                item = next(i for i in items if i.source == str(source))
                self.assertEqual((item.status, item.reason), ("conflict", "destination_exists"))

    def test_archive_rechecks_destination_before_moving(self):
        (item,) = build_archive_items(str(self.root), str(self.root))
        self.assertEqual(item.status, "ready")
        destination = Path(item.destination)
        destination.parent.mkdir(parents=True)
        destination.symlink_to("missing")

        result = apply_archive_item(item)
        self.assertEqual((result.status, result.reason), ("conflict", "destination_exists"))
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(destination.readlink(), Path("missing"))

    def test_rename_preview_checks_media(self):
        destination = self.root / "20261217-192843_Screenshot_9348.PNG"
        destination.symlink_to("missing")
        preview = build_rename_plan(str(self.root)).items[0]
        self.assertEqual((preview.status, preview.reason), ("conflict", "destination_exists"))

    def test_rename_rechecks_destination_before_moving(self):
        plan = build_rename_plan(str(self.root))
        self.assertEqual(plan.items[0].status, "ready")
        destination = Path(plan.items[0].destination)
        destination.symlink_to("missing")

        summary = apply_rename_plan(plan)
        self.assertEqual(summary["conflict"], 1)
        self.assertEqual(summary["reasons"], {"destination_exists": 1})
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(destination.readlink(), Path("missing"))

    def test_rename_sidecar_destinations(self):
        primary = RenamePlanItem("C0001.MP4", str(self.root / "new.MP4"), "rename", "ready")
        for build, name, key in (
            (hero9.build_thm_plan_item, "C0001.THM", "C0001"),
            (pocket4p.build_sidecar_plan_item, "C0001.LRF", "C0001"),
            (a7m4.build_sidecar_plan_item, "C0001M01.XML", a7m4.primary_key_from_name("C0001.MP4")),
        ):
            with self.subTest(name=name):
                source = self.root / name
                source.touch()
                (self.root / "new").with_suffix(source.suffix).symlink_to("missing")
                item = build(str(source), {key: primary})
                self.assertEqual((item.status, item.reason), ("conflict", "destination_exists"))
