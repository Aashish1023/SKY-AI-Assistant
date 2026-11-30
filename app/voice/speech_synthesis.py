"""Turning sentences into sound: the speech engine.

An engine takes text and returns an ``AudioClip``. The rest of Sky only knows the
``SpeechEngine`` interface, so Piper can be replaced by another voice later without
touching anything else.

Voice libraries are optional. Nothing here imports Piper until a voice is actually
loaded, and a missing piece is reported as ``SpeechUnavailableError`` with a message
that says exactly what to install.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from app.utils.logger import get_logger

logger = get_logger("speech")

DEFAULT_SAMPLE_RATE = 22050
MIN_SPEED, MAX_SPEED = 0.5, 2.0
VOICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
INSTALL_HINT = "Run:  pip install -r requirements-voice.txt"


class SpeechUnavailableError(Exception):
    """Speech cannot be used. The message says what is missing and how to fix it."""


@dataclass(frozen=True)
class AudioClip:
    """A piece of audio: mono, 16-bit integer samples."""

    samples: np.ndarray
    sample_rate: int

    @property
    def duration_s(self) -> float:
        return len(self.samples) / self.sample_rate if self.sample_rate else 0.0


class SpeechEngine(Protocol):
    name: str

    def synthesize(self, text: str, speed: float = 1.0) -> AudioClip:
        """Speak ``text``. ``speed`` 1.0 is normal; 1.2 is 20 percent faster."""
        ...


def voice_model_path(voices_dir: Path | str, voice: str) -> Path:
    """Where a voice's model file lives.

    The name is checked first: a config value must never be able to point outside
    the voices folder (a name like "..\\..\\something" is refused).
    """
    if not VOICE_NAME.fullmatch(voice) or ".." in voice:
        raise SpeechUnavailableError(
            f"'{voice}' is not a valid voice name. Use letters, digits, '_', '-' and '.' only, "
            "for example en_US-lessac-medium."
        )
    return Path(voices_dir) / f"{voice}.onnx"


# -- Piper ------------------------------------------------------------------
def _load_piper_voice(model_path: Path) -> Any:
    try:
        from piper import PiperVoice
    except ImportError as exc:
        raise SpeechUnavailableError(f"Piper is not installed. {INSTALL_HINT}") from exc
    return PiperVoice.load(model_path)


def _piper_synthesis_config(speed: float) -> Any:
    from piper import SynthesisConfig

    return SynthesisConfig(length_scale=1.0 / speed)  # Piper measures duration: bigger = slower


class PiperEngine:
    """Offline speech with Piper. Runs on the CPU and needs no internet once the voice is downloaded."""

    name = "piper"

    def __init__(
        self,
        model_path: Path | str,
        *,
        voice_loader: Callable[[Path], Any] | None = None,
        config_factory: Callable[[float], Any] | None = None,
    ) -> None:
        """``voice_loader`` and ``config_factory`` exist so tests can use a fake voice."""
        self._model_path = Path(model_path)
        voice_name = self._model_path.stem
        if not self._model_path.is_file():
            raise SpeechUnavailableError(
                f"The voice file was not found: {self._model_path}\n"
                f'Download it with:  python -m piper.download_voices {voice_name} --download-dir "{self._model_path.parent}"'
            )
        try:
            self._voice = (voice_loader or _load_piper_voice)(self._model_path)
        except SpeechUnavailableError:
            raise
        except Exception as exc:  # a damaged or incomplete voice (the .onnx.json file may be missing)
            raise SpeechUnavailableError(f"Could not load the voice {voice_name}: {exc}") from exc
        self._config_factory = config_factory or _piper_synthesis_config
        logger.info("Voice loaded: %s (%d Hz)", voice_name, self.sample_rate)

    @property
    def sample_rate(self) -> int:
        config = getattr(self._voice, "config", None)
        return int(getattr(config, "sample_rate", DEFAULT_SAMPLE_RATE))

    def synthesize(self, text: str, speed: float = 1.0) -> AudioClip:
        text = text.strip()
        if not text:
            return AudioClip(np.zeros(0, dtype=np.int16), self.sample_rate)
        speed = min(max(speed, MIN_SPEED), MAX_SPEED)
        chunks = list(self._voice.synthesize(text, syn_config=self._config_factory(speed)))
        if not chunks:
            return AudioClip(np.zeros(0, dtype=np.int16), self.sample_rate)
        audio = np.concatenate([chunk.audio_int16_array for chunk in chunks])
        return AudioClip(audio.astype(np.int16, copy=False), int(chunks[0].sample_rate))