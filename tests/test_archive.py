import json
from datetime import datetime, timedelta, timezone

import pytest

from whisper_local import archive, config
from whisper_local.gnome import application as gnome_app
from whisper_local.app import Outcome
from whisper_local.transcribe import TranscriptionError

STARTED = datetime(2026, 11, 15, 14, 3, 22, 123456, timezone(timedelta(hours=1)))


def test_keeps_audio_and_record_in_one_private_folder(tmp_path):
    settings = config.Config(engine="server", api_key="secret", admin_key="admin")
    entry = archive.Entry(
        recorded_at=STARTED, wav=bytes(44 + 32_000 * 2), settings=settings, model="omni",
        heard="Ask Jeff", text="Ask Jev", pasted=True,
    )

    folder = archive.keep(entry, tmp_path / "dictations")

    assert folder.name == "2026-11-15T14:03:22.123456+01:00"
    assert (folder.parent.stat().st_mode & 0o777) == 0o700
    assert (folder / "audio.wav").read_bytes() == entry.wav
    text = (folder / "dictation.json").read_text()
    assert "secret" not in text and "admin" not in text
    record = json.loads(text)
    assert record["format"] == archive.FORMAT
    assert record["version"] == archive.version()
    assert record["settings"]["model"] == "omni"
    assert record["audio_seconds"] == 2.0
    assert (record["heard"], record["text"]) == ("Ask Jeff", "Ask Jev")


def test_version_names_the_commit_of_a_checkout():
    found = archive.version()

    assert found["whisper_local"]
    assert found["commit"] is None or len(found["commit"]) == 12


def server_app(monkeypatch, tmp_path, transcribe, **settings):
    monkeypatch.setattr(gnome_app.config_module, "load", lambda: config.Config(
        engine="server", **settings,
    ))
    monkeypatch.setattr(gnome_app, "is_silent", lambda wav: False)
    monkeypatch.setattr(gnome_app, "transcribe", transcribe)
    app = gnome_app.Application()
    app._archive_root = tmp_path
    return app


def recording():
    return gnome_app._Recording(STARTED)


def kept(app, tmp_path) -> list[dict]:
    app._archive_writer.shutdown(wait=True)
    return [
        json.loads((folder / "dictation.json").read_text())
        for folder in sorted(tmp_path.iterdir())
    ]


def test_dictation_is_kept_only_after_its_paste(monkeypatch, tmp_path):
    app = server_app(
        monkeypatch, tmp_path,
        lambda wav, settings: "Ask Quency",
        keep_dictations=True, vocabulary=["Qwen"],
    )
    started = recording()

    assert app._transcribe(b"wav", started) == "Ask Qwen"
    assert list(tmp_path.iterdir()) == []
    app._finished(started, Outcome(True, None, 0.01, 0.25, 0.05))

    [record] = kept(app, tmp_path)
    assert (record["heard"], record["text"]) == ("Ask Quency", "Ask Qwen")
    assert record["pasted"] is True
    assert (record["seconds"]["key_release_wait"], record["seconds"]["paste"]) == (0.25, 0.05)


def test_failed_dictation_is_kept_with_its_reason(monkeypatch, tmp_path):
    def fail(wav, settings):
        raise TranscriptionError("unreachable")

    app = server_app(monkeypatch, tmp_path, fail, keep_dictations=True)
    started = recording()

    with pytest.raises(TranscriptionError) as raised:
        app._transcribe(b"wav", started)
    app._finished(started, Outcome(False, raised.value))

    [record] = kept(app, tmp_path)
    assert record["error"] == "Speech server unreachable"
    assert (record["text"], record["pasted"]) == (None, False)


def test_failed_paste_is_kept_as_not_pasted(monkeypatch, tmp_path):
    app = server_app(
        monkeypatch, tmp_path,
        lambda wav, settings: "hi",
        keep_dictations=True,
    )
    started = recording()

    app._transcribe(b"wav", started)
    app._finished(started, Outcome(False, OSError("no keyboard"), 0.0, 0.0))

    [record] = kept(app, tmp_path)
    assert (record["text"], record["pasted"]) == ("hi", False)
    assert record["error"] == "Could not paste the text"
    assert record["seconds"]["paste"] is None


def test_nothing_is_kept_unless_asked(monkeypatch, tmp_path):
    app = server_app(
        monkeypatch, tmp_path,
        lambda wav, settings: "hi",
    )
    started = recording()

    app._transcribe(b"wav", started)
    app._finished(started, Outcome(True))

    assert kept(app, tmp_path) == []
