"""Save every recording as it is spoken, so that none is ever lost.

Each dictation is one folder named after the moment recording started:

    2026-11-15T14:03:22.123456+01:00/
        audio.wav         what the microphone heard, written while it is heard
        dictation.json    the version, settings, transcript, typed text and timings

`audio.wav` is complete on disk before it goes to the speech model. A recording
whose dictation.json has no text, because the model failed or the app died, is
found again by `untranscribed`. The folders also serve to measure and tune the
transcription later.

`FORMAT` changes whenever dictation.json does; folders without it are format 1.
Up to format 3, a chat model also got a screenshot, kept as screenshot.png, and
`spelled` held its second answer. Up to format 4, cancelled recordings were not
kept.
"""

import functools
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import IO, BinaryIO

import numpy as np

from whisper_local.config import Config
from whisper_local.recorder import to_wav

FORMAT = 5
ARCHIVE_PATH = (
    Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    / "whisper-local"
    / "dictations"
)
_REPOSITORY = Path(__file__).resolve().parents[2]


@dataclass
class Entry:
    """One dictation, filled in as it is transcribed and pasted."""

    recorded_at: datetime
    settings: Config
    # The model the speech went to: the server's model, or the built-in file.
    model: str
    audio_seconds: float | None = None
    silent: bool = False
    # Ended with Esc or another key, so never transcribed.
    cancelled: bool = False
    # What the model wrote, before known words were corrected.
    heard: str | None = None
    # What was to be typed, and whether it was.
    text: str | None = None
    pasted: bool = False
    error: str | None = None
    seconds: dict[str, float | None] = field(default_factory=dict)

    def to_json(self) -> dict:
        settings = self.settings
        return {
            "format": FORMAT,
            "recorded_at": self.recorded_at.isoformat(),
            "version": version(),
            # Never the keys: the folder may be shared for tuning.
            "settings": {
                "engine": settings.engine,
                "url": settings.url if settings.engine == "server" else None,
                "model": self.model,
                "language": settings.language,
                "vocabulary": settings.vocabulary,
            },
            "audio_seconds": self.audio_seconds,
            "silent": self.silent,
            "cancelled": self.cancelled,
            "heard": self.heard,
            "text": self.text,
            "pasted": self.pasted,
            "error": self.error,
            "seconds": self.seconds,
        }


@functools.cache
def version() -> dict:
    """The release, and the commit when running from a checkout.

    The commit changes with every change to the code, so each dictation can be
    traced to the rules that produced it; `modified` means the code
    differed from that commit.
    """
    try:
        release = metadata.version("whisper-local")
    except metadata.PackageNotFoundError:
        release = None
    commit = modified = None
    if (_REPOSITORY / ".git").exists():
        try:
            commit = _git("rev-parse", "--short=12", "HEAD")
            modified = bool(_git("status", "--porcelain", "--untracked-files=no", "--", "src"))
        except (OSError, subprocess.SubprocessError):
            pass
    return {"whisper_local": release, "commit": commit, "modified": modified}


def _git(*arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(_REPOSITORY), *arguments],
        capture_output=True, text=True, check=True, timeout=5,
    ).stdout.strip()


class Recording:
    """Writes one dictation to its folder, on a thread of its own.

    The folder appears with the first sound, so a microphone that never starts
    leaves nothing behind. `on_error` hears, from any thread, each time the
    sound cannot be saved.
    """

    def __init__(
        self,
        entry: Entry,
        root: Path = ARCHIVE_PATH,
        on_error: Callable[[Exception], None] = lambda error: None,
        samplerate: int = 16_000,
    ):
        self.entry = entry
        self.folder = root / entry.recorded_at.isoformat()
        self.saved = False
        self._on_error = on_error
        self._samplerate = samplerate
        self._sound: queue.Queue[np.ndarray | None] = queue.Queue()
        # Kept until the end, in case saving it live fails.
        self._heard: list[np.ndarray] = []
        self._thread: threading.Thread | None = None

    def write(self, samples: np.ndarray) -> None:
        """Take in sound without waiting for the disk."""
        self._heard.append(samples)
        self._sound.put(samples)
        if self._thread is None:
            self._thread = threading.Thread(target=self._save, daemon=True, name="save-recording")
            self._thread.start()

    def close(self) -> bool:
        """Wait until all sound is on disk; False if there is none or it failed."""
        self._stop_saving()
        if self._heard and not self.saved:
            # The disk may only have been in trouble for a moment.
            self._save_whole()
        return self.saved

    def _stop_saving(self) -> None:
        if self._thread is not None:
            self._sound.put(None)
            self._thread.join()

    def _save_whole(self) -> None:
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            wav = to_wav(np.concatenate(self._heard), self._samplerate)
            _replace(self.folder / "audio.wav", wav)
            _sync_directory(self.folder.parent)
            self.saved = True
        except OSError as error:
            self._on_error(error)

    def finish(self) -> None:
        """Record how the dictation went."""
        self.close()
        if self.folder.exists():
            _write_record(self.folder, self.entry.to_json())

    def discard(self) -> None:
        """Remove a press too short to hold speech."""
        self._stop_saving()
        shutil.rmtree(self.folder, ignore_errors=True)

    def _save(self) -> None:
        try:
            self.folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.folder.mkdir(mode=0o700)
            with open(self.folder / "audio.wav", "wb") as file:
                with wave.open(file, "wb") as audio:
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(self._samplerate)
                    self._save_sound(file, audio)
                _sync(file)
            self.saved = True
        except Exception as error:
            self._on_error(error)

    def _save_sound(self, file: BinaryIO, audio: wave.Wave_write) -> None:
        described = False
        synced = 0
        while (samples := self._sound.get()) is not None:
            # Also corrects the length in the header, so the file can be read
            # even if the app dies right after.
            audio.writeframes(samples.astype("<i2").tobytes())
            file.flush()
            self.entry.audio_seconds = round(audio.tell() / self._samplerate, 3)
            if not described:
                described = True
                try:
                    _write_record(self.folder, self.entry.to_json())
                except Exception:
                    # `finish` writes it again; the sound must go on.
                    print("whisper-local: could not describe a recording", file=sys.stderr)
                # A power cut must not take the names of the files either.
                _sync_directory(self.folder)
                _sync_directory(self.folder.parent)
            # A power cut loses what only the kernel has, so at most a second.
            if audio.tell() - synced >= self._samplerate:
                _sync(file)
                synced = audio.tell()


def _sync(file: IO) -> None:
    file.flush()
    os.fsync(file.fileno())


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace(path: Path, content: bytes) -> None:
    """Write a file so that a failure leaves the one that was there."""
    temporary = path.with_name(f".{path.name}")
    try:
        with open(temporary, "wb") as file:
            file.write(content)
            _sync(file)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    _sync_directory(path.parent)


def _write_record(folder: Path, record: dict) -> None:
    text = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    _replace(folder / "dictation.json", text.encode())


def _read_record(folder: Path) -> dict:
    try:
        record = json.loads((folder / "dictation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def untranscribed(
    before: datetime, root: Path = ARCHIVE_PATH, *, to_server: bool = False
) -> list[Path]:
    """Folders whose speech never became text, oldest first.

    One without an error is still being worked on, unless it is from `before`
    this process started: then the app died on it. `to_server` leaves out
    what may have been spoken to the built-in engine, which promised to keep it on
    this computer.
    """
    found = []
    for audio in root.glob("*/audio.wav"):
        folder = audio.parent
        try:
            recorded_at = datetime.fromisoformat(folder.name)
        except ValueError:
            continue
        record = _read_record(folder)
        if record.get("text") is not None or record.get("silent") or record.get("cancelled"):
            continue
        if to_server and (record.get("settings") or {}).get("engine") != "server":
            continue
        if record.get("error") or recorded_at < before:
            found.append((recorded_at, folder))
    return [folder for _, folder in sorted(found)]


def add_text(folder: Path, heard: str, text: str) -> None:
    """Complete a dictation that `untranscribed` found."""
    record = _read_record(folder)
    with wave.open(str(folder / "audio.wav")) as audio:
        # After a crash the record only knows the first moment.
        record["audio_seconds"] = round(audio.getnframes() / audio.getframerate(), 3)
    record.update(heard=heard, text=text, recovered_at=datetime.now().astimezone().isoformat())
    _write_record(folder, record)
