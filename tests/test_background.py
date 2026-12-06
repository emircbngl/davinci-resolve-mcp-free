import subprocess

import pytest

from resolve_pilot.analyzers.background import make_background
from resolve_pilot.analyzers.media import probe_media
from tests.conftest import needs_ffmpeg


@needs_ffmpeg
def test_background_video_and_still(tmp_path):
    source = tmp_path / "portrait.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=64x128:rate=5:duration=1", "-c:v", "libx264",
                    str(source)], check=True)
    for suffix in ("png", "mp4"):
        out = tmp_path / f"background.{suffix}"
        make_background(str(source), str(out), 128, 72, 4)
        info = probe_media(out)
        assert (info.width, info.height) == (128, 72)
        with pytest.raises(FileExistsError):
            make_background(str(source), str(out), 128, 72, 4)
    with pytest.raises(ValueError):
        make_background(str(source), str(tmp_path / "invalid.mp4"), 127, 72, 4)
