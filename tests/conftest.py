import pytest

from whisper_local import archive


@pytest.fixture(autouse=True)
def own_recordings(monkeypatch, tmp_path_factory):
    """Keep every test away from the recordings of whoever runs it."""
    monkeypatch.setattr(archive, "ARCHIVE_PATH", tmp_path_factory.mktemp("own") / "dictations")
