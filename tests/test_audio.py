import numpy as np

from app.audio import (
    VONAGE_FRAME_BYTES,
    float_to_pcm16_bytes,
    openai_to_vonage_pcm,
    vonage_to_openai_pcm,
)


def test_vonage_16khz_frame_resamples_to_openai_24khz_frame() -> None:
    samples = np.arange(VONAGE_FRAME_BYTES // 2, dtype="<i2")

    result = vonage_to_openai_pcm(samples.tobytes())

    assert len(result) == 960


def test_openai_24khz_frame_resamples_to_vonage_16khz_frame() -> None:
    samples = np.arange(480, dtype="<i2")

    result = openai_to_vonage_pcm(samples.tobytes())

    assert len(result) == VONAGE_FRAME_BYTES


def test_float_to_pcm16_bytes_clips_to_int16_range() -> None:
    samples = np.array([-40000, -32768, -1, 0, 1, 32767, 40000], dtype=np.float32)

    result = np.frombuffer(float_to_pcm16_bytes(samples), dtype="<i2")

    assert result.tolist() == [-32768, -32768, -1, 0, 1, 32767, 32767]
