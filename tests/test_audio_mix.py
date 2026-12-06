import subprocess

import pytest

from resolve_pilot.analyzers import audio_mix
from tests.conftest import needs_ffmpeg


@needs_ffmpeg
def test_audio_tools_process_and_measure_real_files(tmp_path):
    src = tmp_path / "source.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=3", str(src)], check=True)
    before = audio_mix.measure(str(src))
    assert before["integrated_lufs"] is not None
    quiet = tmp_path / "quiet.wav"
    audio_mix.prepare(str(src), str(quiet), "music", gain_db=-12)
    assert audio_mix.measure(str(quiet))["integrated_lufs"] < before["integrated_lufs"] - 10
    duck = tmp_path / "duck.wav"
    audio_mix.prepare(str(src), str(duck), "music", str(src), -3)
    assert duck.exists()
    levelled = tmp_path / "dialogue.wav"
    audio_mix.prepare(str(src), str(levelled), "dialogue")
    assert audio_mix.measure(str(levelled))["integrated_lufs"] is not None
    with pytest.raises(FileExistsError):
        audio_mix.prepare(str(src), str(src), "dialogue")
    with pytest.raises(FileExistsError):
        audio_mix.prepare(str(src), str(quiet), "music")
