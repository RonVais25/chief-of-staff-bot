"""
Text-to-speech synthesis using Piper TTS (fully local, no third-party API).
Voice model must be downloaded separately — see README for instructions.
"""
from __future__ import annotations

import asyncio
import io
import logging
import subprocess
import tempfile
from pathlib import Path

from assistant.config import settings

logger = logging.getLogger(__name__)


async def synthesize(text: str) -> bytes:
    """
    Synthesize text to WAV bytes using Piper TTS.
    Runs in a thread so it doesn't block the event loop.
    """
    return await asyncio.to_thread(_synthesize_sync, text)


def _synthesize_sync(text: str) -> bytes:
    """
    Call piper via subprocess: echo text | piper --model <voice> --output_file -
    Returns raw WAV bytes.

    Piper must be installed and the voice model available.
    See: https://github.com/rhasspy/piper
    """
    voice = settings.PIPER_VOICE or "en_US-lessac-medium"

    try:
        from piper.voice import PiperVoice
    except ImportError:
        raise RuntimeError(
            "piper-tts is not installed. "
            "Install it with: pip install piper-tts"
        )

    # piper-tts Python API
    try:
        model = PiperVoice.load(voice)
    except Exception as exc:
        raise RuntimeError(
            f"Could not load Piper voice {voice!r}: {exc}. "
            "Download the model from https://github.com/rhasspy/piper/blob/master/VOICES.md"
        )

    wav_io = io.BytesIO()
    with model.wave_output(wav_io) as wav_file:
        model.synthesize(text, wav_file)

    logger.debug("Synthesized %d chars → %d WAV bytes", len(text), wav_io.tell())
    return wav_io.getvalue()
