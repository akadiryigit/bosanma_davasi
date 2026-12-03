"""Browser-playable copies of evidence videos.

The evidence videos are H.264/AAC, which every browser decodes, but Chrome and
Edge refuse the .MOV and .MKV containers. ffmpeg copies the streams into an MP4
container without re-encoding (fast, lossless); the original file is untouched.
"""
import subprocess
from pathlib import Path

from . import config

PLAYABLE_AS_IS = {".mp4"}


def _ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def preview_path(doc_id: int) -> Path:
    return config.PREVIEW_DIR / f"{doc_id}.mp4"


def playable_video(doc_id: int, source: Path) -> Path:
    """Return a file the browser can play: the original MP4, or a remuxed copy."""
    if source.suffix.lower() in PLAYABLE_AS_IS:
        return source
    target = preview_path(doc_id)
    if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp.mp4")
    subprocess.run(
        [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(tmp)],
        check=True, timeout=600,
    )
    tmp.replace(target)
    return target


def duration_seconds(source: Path) -> float | None:
    """Video length from ffmpeg's header output (no ffprobe in imageio-ffmpeg)."""
    import re
    result = subprocess.run([_ffmpeg(), "-hide_banner", "-i", str(source)], capture_output=True, text=True, timeout=60)
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
