import io
import wave

import numpy as np
import pytest

from whisper_local import recorder
from whisper_local.recorder import Recorder, split_wav, to_wav


def test_to_wav_round_trips_mono_int16_samples():
    samples = np.array([0, 1, -1, 32767, -32768], dtype=np.int16)
    samplerate = 22050

    wav_bytes = to_wav(samples, samplerate)

    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == samplerate
        assert wav.getnframes() == len(samples)
        assert np.array_equal(
            np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2"), samples
        )


def test_stop_returns_what_was_recorded_when_the_microphone_fails_to_close():
    class FailingStream:
        def __init__(self):
            self.closed = False

        def stop(self):
            raise RuntimeError("stop failed")

        def close(self):
            self.closed = True

    recorder = Recorder()
    stream = FailingStream()
    recorder._stream = stream
    recorder._chunks = [np.array([1, 2], dtype=np.int16)]

    assert recorder.stop() == to_wav(np.array([1, 2], np.int16), 16000)
    assert stream.closed
    assert recorder._stream is None


def test_long_recording_is_split_in_the_pause_and_keeps_every_sample():
    rate = 1000
    samples = np.tile(np.array([8000, -8000], np.int16), 125 * rate // 2)
    samples[45 * rate:46 * rate] = 0  # The only pause near the 50 s limit.

    pieces = split_wav(to_wav(samples, rate), max_seconds=50, search_seconds=10)

    parts = []
    for piece in pieces:
        with wave.open(io.BytesIO(piece)) as audio:
            assert audio.getnframes() <= 50 * rate
            parts.append(np.frombuffer(audio.readframes(audio.getnframes()), "<i2"))
    assert 45 * rate <= parts[0].size <= 46 * rate
    assert np.array_equal(np.concatenate(parts), samples)


def test_loudness_maps_rms_db_to_zero_one_range():
    angles = 2 * np.pi * np.arange(4096) / 4096
    silence = np.zeros(4096, dtype=np.int16)
    full_scale_sine = np.rint(32767 * np.sin(angles)).astype(np.int16)
    minus_35_db_rms = 32767 * 10 ** (-35 / 20)
    minus_35_db_sine = np.rint(
        np.sqrt(2) * minus_35_db_rms * np.sin(angles)
    ).astype(np.int16)

    assert recorder.loudness(silence) == 0.0
    assert recorder.loudness(full_scale_sine) == 1.0
    assert recorder.loudness(minus_35_db_sine) == pytest.approx(0.5, abs=0.05)
