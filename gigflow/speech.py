"""Text to speech with ElevenLabs, for the spoken briefing. Optional: without a key nothing here runs.

`create` returns the MP3 of a text: from the private data folder when the same text, voice, model and format were made
before, else with one request. It is called only when he presses "Create audio". It never tries again by itself (a
request that timed out may be billed already) and never follows a redirect (the key would go along).

Settings come from the environment only: ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID, ELEVENLABS_MODEL_ID (optional) and
GIGFLOW_BRIEFING_NAMES (optional). There is no default voice: which voices an account may use through the API depends
on the account. The key is sent to ElevenLabs and to nothing else; no message of this module holds it, or any text the
service sent back.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

API = "https://api.elevenlabs.io"
DEFAULT_MODEL = "eleven_flash_v2_5"  # half the price per character of the multilingual default of the service
FORMAT = "mp3_44100_128"             # the best MP3 that needs no paid plan
KEY_VAR, VOICE_VAR, MODEL_VAR = "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL_ID"
NAMES_VAR = "GIGFLOW_BRIEFING_NAMES"
CONNECT_TIMEOUT, TIMEOUT = 10, 60    # seconds
MAX_AUDIO = 10 * 1024 * 1024
CACHE = "briefing-audio"
KEEP = 20                            # audio files kept, the newest first
_NAME = re.compile(r"[0-9a-f]{64}")


class SpeechError(Exception):
    """Why there is no audio, in words for the person. Never holds the key or the answer of the service."""


@dataclass(frozen=True)
class Settings:
    key: str = field(default="", repr=False)
    voice: str = ""
    model: str = DEFAULT_MODEL
    companies: bool = False  # his choice to have company names in the audio
    api: str = API           # set in code only (tests): an address from outside could collect the key
    timeout: float = TIMEOUT

    @property
    def problem(self) -> str:
        """What is missing or wrong, "" when audio can be made."""
        missing = [name for name, value in ((KEY_VAR, self.key), (VOICE_VAR, self.voice)) if not value]
        if missing:
            return f"{' and '.join(missing)} not set"
        for name, value, pattern in ((KEY_VAR, self.key, r"[\x21-\x7e]+"), (VOICE_VAR, self.voice, r"[A-Za-z0-9]+"),
                                     (MODEL_VAR, self.model, r"[A-Za-z0-9_.-]+")):
            if not re.fullmatch(pattern, value):
                return f"{name} has a character that cannot be right"
        return ""

    @property
    def ready(self) -> bool:
        return not self.problem


def load(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env

    def get(name: str) -> str:
        return env.get(name, "").strip()

    return Settings(get(KEY_VAR), get(VOICE_VAR), get(MODEL_VAR) or DEFAULT_MODEL,
                    get(NAMES_VAR).lower() in ("1", "true", "yes", "on"))


# --- the files -------------------------------------------------------------------------------------

def audio_name(s: Settings, text: str) -> str:
    """The name of the audio of a text: a hash of everything that changes the sound (the key is not part of it)."""
    return hashlib.sha256(json.dumps([text, s.voice, s.model, FORMAT]).encode("utf-8")).hexdigest()


def find(data_dir: Path, name: str) -> Path | None:
    if not _NAME.fullmatch(name):
        return None
    path = Path(data_dir) / CACHE / f"{name}.mp3"
    return path if path.is_file() else None


def _save(data_dir: Path, name: str, audio: bytes) -> Path:
    folder = Path(data_dir) / CACHE
    path = folder / f"{name}.mp3"
    tmp = folder / f"{name}.{os.getpid()}.tmp"
    try:
        folder.mkdir(exist_ok=True)
        tmp.write_bytes(audio)
        os.replace(tmp, path)  # the audio is there completely or not at all
    except OSError:
        raise SpeechError("The audio was made, but it could not be saved in the data folder. Check the free space.") from None
    _prune(folder)
    return path


def _prune(folder: Path) -> None:
    """Keep the newest files. A file that is being played cannot be deleted on Windows: it goes the next time."""
    def made(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    old = sorted(folder.glob("*.mp3"), key=made, reverse=True)[KEEP:]
    old += [p for p in folder.glob("*.tmp") if made(p) < time.time() - 3600]
    for path in old:
        try:
            path.unlink()
        except OSError:
            pass


# --- the request -----------------------------------------------------------------------------------

UNSURE = "It may have used credits already, so it was not sent again. Create the audio again if you want to."
_KEY = f"ElevenLabs did not accept the API key. Check {KEY_VAR}, then start gigflow serve again."
_CREDITS = "The ElevenLabs credits of this month (or of this key) are used up. The written briefing still works."
_VOICE = ("This ElevenLabs account cannot use that voice through the API. On the Free plan, Voice Library voices are "
          f"blocked: make your own with Voice Design and put its id in {VOICE_VAR}.")
_BUSY = "ElevenLabs is busy or has had too many requests. Wait a minute, then create the audio again."
_BY_CODE = {
    "invalid_api_key": _KEY,
    "insufficient_credits": _CREDITS,
    "quota_exceeded": _CREDITS,
    "insufficient_permissions": "This ElevenLabs key is not allowed to make speech. Give it access to Text to Speech.",
    "missing_permissions": "This ElevenLabs key is not allowed to make speech. Give it access to Text to Speech.",
    "voice_access_denied": _VOICE,
    "voice_not_found": f"ElevenLabs does not know this voice. Check {VOICE_VAR}.",
    "subscription_required": "This voice or model needs a paid ElevenLabs plan. On the Free plan, use a voice made with "
                             "Voice Design and the default model.",
    "rate_limit_exceeded": _BUSY,
    "concurrent_limit_exceeded": _BUSY,
}
_BY_STATUS = {
    401: _KEY,
    402: "ElevenLabs asks for more credits or a paid plan for this request.",
    403: "ElevenLabs refused this request: the key, the voice or the plan does not allow it.",
    404: f"ElevenLabs does not know this voice or model. Check {VOICE_VAR} and {MODEL_VAR}.",
    422: f"ElevenLabs could not use this request. Check {VOICE_VAR} and {MODEL_VAR}.",
    429: _BUSY,
}


def explain(status: int, body: bytes) -> str:
    """A plain message for an answer that is not audio. The text of the service is not passed on: only its known codes
    are read, and any shape of body is survived."""
    try:
        detail = json.loads(body).get("detail")
        code = detail.get("code") or detail.get("status")
    except (ValueError, AttributeError, RecursionError):
        code = None
    if isinstance(code, str) and code in _BY_CODE:
        return _BY_CODE[code]
    if status in _BY_STATUS:
        return _BY_STATUS[status]
    if 300 <= status < 400:
        return "ElevenLabs answered with another address. It was not followed, to keep the key safe."
    if status >= 500:
        return f"ElevenLabs has a problem on its side (error {status}). {UNSURE}"
    return f"ElevenLabs did not make the audio (error {status})."


def _is_mp3(audio: bytes) -> bool:
    return audio[:3] == b"ID3" or (len(audio) > 1 and audio[0] == 0xFF and audio[1] & 0xE0 == 0xE0)


def _request(s: Settings, text: str) -> bytes:
    """One request, without any retry. `http.client` follows no redirect and reads no proxy settings."""
    url = urlsplit(s.api)
    kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = kind(url.netloc, timeout=CONNECT_TIMEOUT)
    try:
        try:
            conn.connect()
        except OSError:
            raise SpeechError("ElevenLabs could not be reached. Nothing was sent. Check the internet connection.") from None
        conn.sock.settimeout(s.timeout)
        try:
            conn.request("POST", f"/v1/text-to-speech/{s.voice}?output_format={FORMAT}",
                         body=json.dumps({"text": text, "model_id": s.model}).encode("utf-8"),
                         headers={"xi-api-key": s.key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
            answer = conn.getresponse()
            body = answer.read(MAX_AUDIO + 1)
            cut = answer.length  # http.client gives a short body without an error when the size to read is given
        except TimeoutError:
            raise SpeechError(f"ElevenLabs did not answer in time. {UNSURE}") from None
        except (OSError, http.client.HTTPException):
            raise SpeechError(f"The connection to ElevenLabs broke. {UNSURE}") from None
    finally:
        conn.close()
    if answer.status != 200:
        raise SpeechError(explain(answer.status, body))
    if cut or len(body) > MAX_AUDIO or not _is_mp3(body):
        raise SpeechError(f"ElevenLabs answered, but not with a complete MP3. {UNSURE}")
    return body


def create(s: Settings, text: str, data_dir: Path) -> Path:
    """The MP3 of a text: the saved one, or a new one with one request. The caller lets one run at a time."""
    if s.problem:
        raise SpeechError(f"Audio is not set up: {s.problem}.")
    name = audio_name(s, text)
    return find(data_dir, name) or _save(data_dir, name, _request(s, text))
