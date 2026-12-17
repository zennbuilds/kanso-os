"""Inspect wallpaper formats and decode small, bounded gallery previews."""

from pathlib import Path
import subprocess
import time

from PIL import Image, ImageOps

from live_wallpaper import VIDEO_TYPES

MEDIA_TYPES = VIDEO_TYPES | {".jpg", ".jpeg", ".png", ".webp", ".gif"}
PREVIEW_SIZE = (320, 180)
PREVIEW_INTERVAL = 100
PREVIEW_LIMIT = 40


def media_kind(path):
    suffix = Path(path).suffix.lower()
    if suffix in VIDEO_TYPES:
        return "video"
    if suffix in {".gif", ".webp"}:
        try:
            with Image.open(path) as image:
                if getattr(image, "is_animated", False):
                    return "animation"
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return "image"


def video_frames(path, size, count=1):
    width, height = size
    filters = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1"
    if count > 1:
        filters = f"fps={1000 // PREVIEW_INTERVAL}," + filters
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
        "-threads", "1", "-i", str(Path(path).resolve()), "-map", "0:V:0",
        "-an", "-sn", "-dn", "-filter_threads", "1", "-vf", filters,
        "-frames:v", str(count), "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ]
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return []
    stride = width * height * 3
    return [result.stdout[start:start + stride] for start in range(0, len(result.stdout) - stride + 1, stride)]


def poster_frame(path, size):
    if Path(path).suffix.lower() in VIDEO_TYPES:
        frames = video_frames(path, size)
        return Image.frombytes("RGB", size, frames[0]) if frames else None
    with Image.open(path) as image:
        first = ImageOps.exif_transpose(image).convert("RGB")
        return ImageOps.fit(first, size, Image.Resampling.LANCZOS)


def preview_frames(path, kind):
    """Sample at 10 fps, keeping at most four seconds of thumbnail-sized frames."""
    if kind == "video":
        return video_frames(path, PREVIEW_SIZE, count=PREVIEW_LIMIT)

    frames = []
    elapsed = 0
    deadline = time.monotonic() + 4
    try:
        with Image.open(path) as image:
            if image.width * image.height > 16_777_216:
                return []
            for index in range(160):
                # Loading first also populates the per-frame duration for WebP.
                image.seek(index)
                image.load()
                elapsed += max(16, image.info.get("duration") or PREVIEW_INTERVAL)
                missing = min(PREVIEW_LIMIT, (elapsed + PREVIEW_INTERVAL - 1) // PREVIEW_INTERVAL) - len(frames)
                if missing > 0:
                    raster = ImageOps.fit(image.convert("RGB"), PREVIEW_SIZE, Image.Resampling.BILINEAR)
                    frames.extend([raster.tobytes()] * missing)
                if len(frames) >= PREVIEW_LIMIT or time.monotonic() >= deadline:
                    break
    except EOFError:
        pass
    except (OSError, ValueError, Image.DecompressionBombError):
        return []
    return frames
