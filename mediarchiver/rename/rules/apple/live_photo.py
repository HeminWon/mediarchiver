from pathlib import Path

from mediarchiver.rename.metadata import FileMetadataContext


def find_live_photo_pairs(
    contexts: list[FileMetadataContext],
) -> dict[str, FileMetadataContext]:
    groups = {}
    for context in contexts:
        path = Path(context.file_path)
        groups.setdefault((path.parent, path.stem.casefold()), []).append(context)

    pairs = {}
    for group in groups.values():
        images = [context for context in group if context.is_image]
        videos = [context for context in group if context.extension.lower() == ".mov"]
        if len(images) != 1 or len(videos) != 1:
            continue
        image, video = images[0], videos[0]
        image_metadata = image.exif_metadata or {}
        video_metadata = video.exif_metadata or {}
        image_id = image_metadata.get("ContentIdentifier")
        video_id = video_metadata.get("ContentIdentifier")
        if image_id and video_id and image_id != video_id:
            continue
        if not video.is_live_photo_video and image_metadata.get("LivePhotoVideoIndex") is None:
            continue
        pairs[image.file_path] = image
        pairs[video.file_path] = image
    return pairs
