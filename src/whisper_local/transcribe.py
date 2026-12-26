import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from whisper_local.config import Config
from whisper_local.recorder import is_silent, split_wav


# Recorder's format: 16 kHz, mono, 16 bits.
_WAV_BYTES_PER_SECOND = 32_000
# local_llm refuses recordings over 600 s, OpenAI files over 25 MB (13 min).
_LONGEST_REQUEST_SECONDS = 540
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class TranscriptionError(Exception):
    def __init__(self, category: str, status_code: int | None = None):
        self.category = category
        self.status_code = status_code
        super().__init__(category)


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parsed = urllib.parse.urlsplit(url)
    port = parsed.port if parsed.port is not None else {
        "http": 80, "https": 443
    }.get(parsed.scheme)
    return parsed.scheme.lower(), parsed.hostname, port


class _SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, origin: tuple[str, str | None, int | None]):
        self.origin = origin

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if _origin(newurl) != self.origin:
            raise TranscriptionError("redirect rejected")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def open_same_origin(request: urllib.request.Request, timeout: float):
    """Open `request`, refusing redirects that would carry its key to another address."""
    origin = _origin(request.full_url)
    handlers = [_SameOriginRedirect(origin)]
    if origin[1] in LOCAL_HOSTS:
        # A proxy would read the keys for a server that is right here.
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def _response_text(payload: bytes) -> str | None:
    try:
        return json.loads(payload)["text"].strip()
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _echoes_vocabulary(text: str, vocabulary: list[str]) -> bool:
    # Given little or no speech, models tend to answer with their prompt.
    known = {word for term in vocabulary for word in _words(term)}
    words = _words(text)
    return bool(words) and all(word in known for word in words)


def _post(request: urllib.request.Request, timeout: float) -> bytes:
    status_code = None
    try:
        with open_same_origin(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        status_code = error.code
    # Timeouts while reading the response arrive as bare OSErrors, not URLError.
    except (OSError, ValueError, http.client.HTTPException):
        pass
    if status_code is not None:
        raise TranscriptionError("http error", status_code)
    raise TranscriptionError("unreachable")


def auth_headers(config: Config) -> dict[str, str]:
    return {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}


def transcribe(wav: bytes, config: Config) -> str:
    """Ask a speech server's /audio/transcriptions, the built-in engine's included.

    Servers limit how long a recording may be, so a long one goes in pieces.
    """
    if len(wav) <= _LONGEST_REQUEST_SECONDS * _WAV_BYTES_PER_SECOND:
        return _transcribe_piece(wav, config)
    pieces = split_wav(wav, _LONGEST_REQUEST_SECONDS)
    # Models invent text for silence, so a silent piece is left out.
    texts = [_transcribe_piece(piece, config) for piece in pieces if not is_silent(piece)]
    return " ".join(text for text in texts if text)


def _transcribe_piece(wav: bytes, config: Config) -> str:
    fields = {"model": config.model, "response_format": "json"}
    if config.language:
        fields["language"] = config.language
    if config.vocabulary:
        # Whisper takes the hint; Cohere Transcribe ignores it.
        fields["prompt"] = ", ".join(config.vocabulary)
    body, content_type = _multipart(fields, wav)
    request = urllib.request.Request(
        f"{config.url}/audio/transcriptions",
        data=body,
        headers={"Content-Type": content_type, **auth_headers(config)},
    )
    payload = _post(request, timeout=30 + len(wav) / _WAV_BYTES_PER_SECOND)
    text = _response_text(payload)
    del payload
    if text is None:
        raise TranscriptionError("unexpected response")
    text = _clean(text)
    return "" if _echoes_vocabulary(text, config.vocabulary) else text


def _clean(text: str) -> str:
    # A line break could press Enter in a terminal the text is pasted into,
    # and an escape character could do anything else there.
    return " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())


def server_status(config: Config, timeout: float = 3) -> str:
    """Ask the server for its models: "ok", "unauthorized" or "unreachable"."""
    try:
        request = urllib.request.Request(f"{config.url}/models", headers=auth_headers(config))
        with open_same_origin(request, timeout=timeout):
            return "ok"
    except urllib.error.HTTPError as error:
        return "unauthorized" if error.code in (401, 403) else "unreachable"
    except (OSError, ValueError, TranscriptionError):
        return "unreachable"


def _multipart(fields: dict[str, str], wav: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    parts.append(
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode()
        + wav
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
