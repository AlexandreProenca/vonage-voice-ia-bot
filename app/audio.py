from __future__ import annotations

from collections.abc import Iterable

import numpy as np
import soxr

VONAGE_SAMPLE_RATE = 16_000
OPENAI_SAMPLE_RATE = 24_000
SAMPLE_WIDTH_BYTES = 2
VONAGE_FRAME_MS = 20
VONAGE_FRAME_BYTES = int(VONAGE_SAMPLE_RATE * (VONAGE_FRAME_MS / 1000) * SAMPLE_WIDTH_BYTES)

# "LQ" matches the 16-bit precision of the PCM source and keeps the filter
# delay around 8ms per direction; "HQ" would add ~28ms of latency per leg.
RESAMPLER_QUALITY = "LQ"


class StreamingResampler:
    """PCM16 resampler that carries filter state across chunks.

    Resampling each 20ms frame independently (e.g. one-shot scipy calls)
    redesigns the filter on every call and produces discontinuities at chunk
    boundaries, which are audible as clicks. soxr's streaming API keeps the
    filter state between chunks, so a continuous signal stays continuous.
    """

    def __init__(self, in_rate: int, out_rate: int, *, quality: str = RESAMPLER_QUALITY) -> None:
        self.in_rate = in_rate
        self.out_rate = out_rate
        self.quality = quality
        self._stream = self._new_stream()

    def process(self, data: bytes) -> bytes:
        even_length = len(data) - (len(data) % SAMPLE_WIDTH_BYTES)
        if even_length <= 0:
            return b""
        samples = np.frombuffer(data[:even_length], dtype="<i2")
        return self._stream.resample_chunk(samples).astype("<i2", copy=False).tobytes()

    def flush(self) -> bytes:
        """Drain the samples buffered in the filter and reset for a new stream."""
        tail = self._stream.resample_chunk(np.array([], dtype="<i2"), last=True)
        self._stream = self._new_stream()
        return tail.astype("<i2", copy=False).tobytes()

    def reset(self) -> None:
        self._stream = self._new_stream()

    def _new_stream(self) -> soxr.ResampleStream:
        return soxr.ResampleStream(self.in_rate, self.out_rate, 1, dtype="int16", quality=self.quality)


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
