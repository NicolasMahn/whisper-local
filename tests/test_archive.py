import json
import os
import signal
import subprocess
import sys
import time
import wave
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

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
    assert len(errors) == 2  # Live, and once more at the end.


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
        app._recovery = lambda job: job()
        app._engine = SimpleNamespace(state="ready")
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


def test_failed_dictation_is_recovered_once_the_model_answers_again(make_app):
    broken = True

    def transcribe(wav, settings):
        if broken:
            raise TranscriptionError("http error", 500)
        return "hello"

    app = make_app(transcribe)
    app._archive_writer = SimpleNamespace(submit=lambda job, *args: job(*args))
    wav, recording = record(app)
    with pytest.raises(gnome_app._Explained, match="Speech server failed · Recording saved") as raised:
        app._transcribe(wav, recording)
    app._finished(recording, Outcome(False, raised.value))  # Its retry fails as well.
    assert record_in(recording.folder)["error"] == "Speech server failed"

    broken = False
    wav, later = record(app)
    app._transcribe(wav, later)
    app._finished(later, Outcome(True))

    kept = record_in(recording.folder)
    assert (kept["text"], kept["pasted"]) == ("hello", False)
    assert list(app.recent) == ["hello", "hello"]


def leave_untranscribed(root, minute, **record) -> None:
    folder = root / STARTED.replace(minute=minute).isoformat()
    folder.mkdir()
    (folder / "audio.wav").write_bytes(to_wav(SPEECH, 16_000))
    (folder / "dictation.json").write_text(json.dumps(record))


def test_every_recovered_text_stays_in_the_list(make_app, tmp_path):
    texts = iter(range(9))
    app = make_app(lambda wav, settings: f"text {next(texts)}")
    for minute in range(9):
        leave_untranscribed(tmp_path, minute, settings={"engine": "server"})

    app._recover()

    assert list(app.recent) == [f"text {number}" for number in reversed(range(9))]


def test_speech_for_the_builtin_engine_is_not_sent_to_a_server_later(make_app, tmp_path):
    app = make_app(lambda wav, settings: pytest.fail("left the computer"))
    leave_untranscribed(tmp_path, 1, settings={"engine": "builtin"}, error="failed")

    app._recover()


def test_sound_is_saved_even_if_its_description_cannot_be(monkeypatch, tmp_path):
    def fail(folder, record):
        raise OSError("disk trouble")

    monkeypatch.setattr(archive, "_write_record", fail)
    recording = archive.Recording(archive.Entry(STARTED, config.Config(), "m"), tmp_path)

    for _ in range(3):
        recording.write(SPEECH)

    assert recording.close()
    assert np.array_equal(samples_in(recording.folder), np.concatenate([SPEECH] * 3))


@pytest.mark.parametrize("cancelled", [False, True])
def test_whole_recording_is_saved_after_live_saving_failed(make_app, monkeypatch, cancelled):
    def fail(self, file, audio):
        raise OSError("disk trouble")

    monkeypatch.setattr(archive.Recording, "_save_sound", fail)
    app = make_app(lambda wav, settings: "hello")
    warnings = []
    app._warn_not_saved = lambda: warnings.append("not saved")
    wav, recording = record(app)

    if cancelled:
        finished(app, recording, Outcome(False, dropped="cancelled"))
    else:
        app._transcribe(wav, recording)

    assert warnings == ["not saved"]
    assert np.array_equal(samples_in(recording.folder), SPEECH)


def test_switching_to_a_server_halfway_does_not_send_it_builtin_speech(make_app, tmp_path):
    app = make_app(lambda wav, settings: pytest.fail("left the computer"))
    app.config = config.Config(engine="builtin")
    for minute in range(2):
        leave_untranscribed(tmp_path, minute, settings={"engine": "builtin"}, error="failed")

    def here(wav, settings):
        app.config = config.Config(engine="server")
        return "hello"

    app._transcribe_here = here

    app._recover()

    assert list(app.recent) == ["hello", "hello"]


def test_one_bad_recording_does_not_block_the_others(make_app, tmp_path):
    app = make_app(lambda wav, settings: "hello")
    for minute in (1, 2):
        leave_untranscribed(tmp_path, minute, settings={"engine": "server"})
    (tmp_path / STARTED.replace(minute=1).isoformat() / "audio.wav").write_bytes(b"not audio")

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
