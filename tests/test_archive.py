import json
import os
import signal
import subprocess
import sys
import time
import wave
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from whisper_local import archive, config
from whisper_local.app import Outcome
from whisper_local.gnome import application as gnome_app
from whisper_local.recorder import to_wav
from whisper_local.transcribe import TranscriptionError

STARTED = datetime(2026, 11, 15, 14, 3, 22, 123456, timezone(timedelta(hours=1)))
SPEECH = np.tile(np.array([8000, -8000], np.int16), 8000)  # 1 s


def samples_in(folder) -> np.ndarray:
    with wave.open(str(folder / "audio.wav")) as audio:
        return np.frombuffer(audio.readframes(audio.getnframes()), "<i2")


def record_in(folder) -> dict:
    return json.loads((folder / "dictation.json").read_text())


def test_keeps_audio_and_record_in_one_private_folder(tmp_path):
    settings = config.Config(engine="server", api_key="secret", admin_key="admin")
    entry = archive.Entry(recorded_at=STARTED, settings=settings, model="omni")
    recording = archive.Recording(entry, tmp_path / "dictations")

    recording.write(SPEECH)
    recording.write(SPEECH)
    assert recording.close()
    entry.heard, entry.text, entry.pasted = "Ask Jeff", "Ask Jev", True
    recording.finish()

    folder = recording.folder
    assert folder.name == "2026-11-15T14:03:22.123456+01:00"
    assert (folder.parent.stat().st_mode & 0o777) == 0o700
    assert np.array_equal(samples_in(folder), np.concatenate([SPEECH, SPEECH]))
    text = (folder / "dictation.json").read_text()
    assert "secret" not in text and "admin" not in text
    record = json.loads(text)
    assert record["format"] == archive.FORMAT
    assert record["version"] == archive.version()
    assert record["settings"]["model"] == "omni"
    assert record["audio_seconds"] == 2.0
    assert (record["heard"], record["text"]) == ("Ask Jeff", "Ask Jev")


def test_killed_app_leaves_a_playable_recording_that_is_found_again(tmp_path):
    # SIGKILL is the closest thing to a crash: nothing gets to clean up.
    code = f"""
import sys, time
from datetime import datetime
from pathlib import Path
import numpy as np
from whisper_local import archive, config
recording = archive.Recording(
    archive.Entry(datetime.fromisoformat({STARTED.isoformat()!r}), config.Config(), "m"),
    Path({str(tmp_path)!r}),
)
for _ in range(3):
    recording.write(np.tile(np.array([8000, -8000], np.int16), 8000))
time.sleep(60)
"""
    process = subprocess.Popen([sys.executable, "-c", code])
    audio = tmp_path / STARTED.isoformat() / "audio.wav"
    try:
        deadline = time.monotonic() + 20
        while not (audio.exists() and audio.stat().st_size >= 44 + 3 * 32_000):
            assert time.monotonic() < deadline
            time.sleep(0.02)
    finally:
        os.kill(process.pid, signal.SIGKILL)
        process.wait()

    assert np.array_equal(samples_in(audio.parent), np.concatenate([SPEECH] * 3))
    assert archive.untranscribed(STARTED + timedelta(hours=1), tmp_path) == [audio.parent]
    # Until the app restarts, a recording without a result is still under way.
    assert archive.untranscribed(STARTED, tmp_path) == []


def test_unwritable_disk_is_reported(tmp_path):
    (tmp_path / "file").touch()
    errors = []
    recording = archive.Recording(
        archive.Entry(STARTED, config.Config(), "m"), tmp_path / "file", errors.append
    )

    recording.write(SPEECH)

    assert not recording.close()
    assert len(errors) == 1


def test_version_names_the_commit_of_a_checkout():
    found = archive.version()

    assert found["whisper_local"]
    assert found["commit"] is None or len(found["commit"]) == 12


@pytest.fixture
def make_app(monkeypatch, tmp_path):
    def make(transcribe, **settings):
        monkeypatch.setattr(
            gnome_app.config_module, "load",
            lambda: config.Config(engine="server", **settings),
        )
        monkeypatch.setattr(gnome_app, "transcribe", transcribe)
        monkeypatch.setattr(gnome_app, "_on_main_loop", lambda function, *args: function(*args))
        app = gnome_app.Application()
        app._archive_root = tmp_path
        app._failed = lambda error: None
        app._announce_recovered = lambda count: None
        return app

    return make


def record(app) -> tuple[bytes, archive.Recording]:
    recording = app._capture()
    recording.write(SPEECH)
    return to_wav(SPEECH, 16_000), recording


def finished(app, recording, outcome) -> None:
    app._finished(recording, outcome)
    app._archive_writer.shutdown(wait=True)


def test_audio_is_on_disk_before_the_model_gets_it(make_app, tmp_path):
    def transcribe(wav, settings):
        [folder] = tmp_path.iterdir()
        assert (folder / "audio.wav").read_bytes() == wav
        return "Ask Quen"

    app = make_app(transcribe, vocabulary=["Qwen"])
    wav, recording = record(app)

    assert app._transcribe(wav, recording) == "Ask Qwen"
    finished(app, recording, Outcome(True, None, 0.01, 0.25, 0.05))

    kept = record_in(recording.folder)
    assert (kept["heard"], kept["text"]) == ("Ask Quen", "Ask Qwen")
    assert kept["pasted"] is True
    assert (kept["seconds"]["key_release_wait"], kept["seconds"]["paste"]) == (0.25, 0.05)


def test_failed_dictation_is_recovered_into_the_recent_list(make_app):
    answers = iter([TranscriptionError("unreachable"), "hello"])

    def transcribe(wav, settings):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    app = make_app(transcribe)
    wav, recording = record(app)

    with pytest.raises(gnome_app._Explained, match="Speech server unreachable · Recording saved") as raised:
        app._transcribe(wav, recording)
    finished(app, recording, Outcome(False, raised.value))
    assert record_in(recording.folder)["error"] == "Speech server unreachable"

    app._recover()

    kept = record_in(recording.folder)
    assert (kept["text"], kept["pasted"]) == ("hello", False)
    assert list(app.recent) == ["hello"]
    app._recover()  # Nothing is left to do, or `answers` would run out.


def test_one_bad_recording_does_not_block_the_others(make_app, tmp_path):
    app = make_app(lambda wav, settings: "hello")
    for minute, content in ((1, b"not audio"), (2, to_wav(SPEECH, 16_000))):
        folder = tmp_path / STARTED.replace(minute=minute).isoformat()
        folder.mkdir()
        (folder / "audio.wav").write_bytes(content)

    app._recover()

    assert list(app.recent) == ["hello"]


def test_cancelled_recording_is_kept_but_not_transcribed(make_app):
    app = make_app(lambda wav, settings: pytest.fail("was cancelled"))
    _, recording = record(app)

    finished(app, recording, Outcome(False, dropped="cancelled"))
    app._recover()

    assert np.array_equal(samples_in(recording.folder), SPEECH)
    assert record_in(recording.folder)["cancelled"] is True


def test_tap_leaves_nothing_behind(make_app, tmp_path):
    app = make_app(lambda wav, settings: "")
    _, recording = record(app)

    finished(app, recording, Outcome(False, dropped="tap"))

    assert list(tmp_path.iterdir()) == []


def test_failed_paste_is_kept_as_not_pasted(make_app):
    app = make_app(lambda wav, settings: "hi")
    wav, recording = record(app)

    app._transcribe(wav, recording)
    finished(app, recording, Outcome(False, OSError("no keyboard"), 0.0, 0.0))

    kept = record_in(recording.folder)
    assert (kept["text"], kept["pasted"]) == ("hi", False)
    assert kept["error"] == "Could not paste the text"
    assert kept["seconds"]["paste"] is None
