from mediarchiver.rename.inventory import SourceInventory
from mediarchiver.rename.metadata import FileMetadataContext
from mediarchiver.rename.plan import RenamePlanItem
from mediarchiver.rename.rule import RuleFileSet
from mediarchiver.rename.rules.apple.detectors.iphone import AppleIPhoneDetector
from mediarchiver.rename.rules.apple.detectors.screenshot import AppleScreenshotDetector
from mediarchiver.rename.rules.apple.live_photo import find_live_photo_pairs
from mediarchiver.rename.rules.apple.presets.iphone import PRESET as IPHONE_PRESET
from mediarchiver.rename.rules.apple.presets.screenshot import PRESET as SCREENSHOT_PRESET


class BaseAppleRule:
    required_tools = ("exiftool", "ffprobe")
    preset = None

    def collect_files(self, inventory: SourceInventory) -> RuleFileSet:
        return RuleFileSet(
            source_dir=inventory.source_dir,
            media_paths=list(inventory.media_paths),
            sidecar_paths=[],
        )

    def build_plan_items(
        self,
        source_dir: str,
        contexts: dict[str, FileMetadataContext],
        file_set: RuleFileSet,
    ) -> list[RenamePlanItem]:
        items = []
        for media_path in file_set.media_paths:
            context = contexts[media_path]
            match_reasons = self.match(context)
            if not match_reasons:
                items.append(
                    RenamePlanItem(
                        source=media_path,
                        destination=None,
                        action="rename",
                        status="skipped",
                        reason="rule_not_matched",
                        details={"rule": self.id},
                    )
                )
                continue
            items.append(self.preset.build_media_item(source_dir, context, match_reasons))
        return items

    def match(self, context: FileMetadataContext) -> tuple[str, ...]:
        raise NotImplementedError


class AppleIPhoneRule(BaseAppleRule):
    id = "apple:iphone"
    label = "Apple iPhone"
    description = "Apple iPhone media rename rule"
    priority = 50
    preset = IPHONE_PRESET

    def build_plan_items(
        self,
        source_dir: str,
        contexts: dict[str, FileMetadataContext],
        file_set: RuleFileSet,
    ) -> list[RenamePlanItem]:
        items = super().build_plan_items(source_dir, contexts, file_set)
        pairs = find_live_photo_pairs([contexts[path] for path in file_set.media_paths])
        for index, item in enumerate(items):
            photo_context = pairs.get(item.source)
            if photo_context is None or not self.match(photo_context):
                continue
            context = contexts[item.source]
            match_reasons = (*self.match(context), "live_photo_pair")
            items[index] = self.preset.build_media_item(
                source_dir, context, match_reasons, live_photo_context=photo_context
            )
        return items

    def match(self, context: FileMetadataContext) -> tuple[str, ...]:
        return AppleIPhoneDetector().match_media(context)


class AppleScreenshotRule(BaseAppleRule):
    id = "apple:screenshot"
    label = "Apple Screenshot"
    description = "Apple screenshot PNG rename rule"
    priority = 100
    preset = SCREENSHOT_PRESET

    def match(self, context: FileMetadataContext) -> tuple[str, ...]:
        return AppleScreenshotDetector().match_media(context)


RULES = (AppleIPhoneRule(), AppleScreenshotRule())
