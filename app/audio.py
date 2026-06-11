from __future__ import annotations

from collections.abc import Iterable

import numpy as np
from scipy.signal import resample_poly

VONAGE_SAMPLE_RATE = 16_000
OPENAI_SAMPLE_RATE = 24_000
SAMPLE_WIDTH_BYTES = 2
VONAGE_FRAME_MS = 20
VONAGE_FRAME_BYTES = int(VONAGE_SAMPLE_RATE * (VONAGE_FRAME_MS / 1000) * SAMPLE_WIDTH_BYTES)


def pcm16_bytes_to_float32(data: bytes) -> np.ndarray:
    even_length = len(data) - (len(data) % SAMPLE_WIDTH_BYTES)
    if even_length <= 0:
        return np.array([], dtype=np.float32)
    return np.frombuffer(data[:even_length], dtype="<i2").astype(np.float32)


def float_to_pcm16_bytes(samples: np.ndarray) -> bytes:
    clipped = np.clip(np.rint(samples), -32768, 32767)
    return clipped.astype("<i2").tobytes()


def resample_pcm16(data: bytes, *, up: int, down: int) -> bytes:
    samples = pcm16_bytes_to_float32(data)
    if samples.size == 0:
        return b""
    resampled = resample_poly(samples, up, down)
    return float_to_pcm16_bytes(resampled)


def vonage_to_openai_pcm(data: bytes) -> bytes:
    return resample_pcm16(data, up=3, down=2)


def openai_to_vonage_pcm(data: bytes) -> bytes:
    return resample_pcm16(data, up=2, down=3)


class PcmFrameChunker:
    def __init__(self, frame_bytes: int = VONAGE_FRAME_BYTES) -> None:
        self.frame_bytes = frame_bytes
        self._buffer = bytearray()

    def push(self, data: bytes) -> Iterable[bytes]:
        self._buffer.extend(data)
        while len(self._buffer) >= self.frame_bytes:
            frame = bytes(self._buffer[: self.frame_bytes])
            del self._buffer[: self.frame_bytes]
            yield frame

    def flush(self, *, pad: bool = False) -> Iterable[bytes]:
        if not self._buffer:
            return []

        frame = bytes(self._buffer)
        self._buffer.clear()
        if pad:
            frame += b"\x00" * (self.frame_bytes - len(frame))
        return [frame]

    def clear(self) -> None:
        self._buffer.clear()

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)
