import numpy as np

from app.audio import (
    OPENAI_SAMPLE_RATE,
    VONAGE_FRAME_BYTES,
    VONAGE_SAMPLE_RATE,
    StreamingResampler,
)

VONAGE_FRAME_SAMPLES = VONAGE_FRAME_BYTES // 2


def test_streaming_resampler_converts_16khz_frames_to_24khz() -> None:
    resampler = StreamingResampler(VONAGE_SAMPLE_RATE, OPENAI_SAMPLE_RATE)
    frames = 10

    total_bytes = 0
    for _ in range(frames):
        chunk = np.zeros(VONAGE_FRAME_SAMPLES, dtype="<i2").tobytes()
        output = resampler.process(chunk)
        assert len(output) % 2 == 0
        total_bytes += len(output)
    total_bytes += len(resampler.flush())

    # 20ms at 16kHz (320 samples) becomes 20ms at 24kHz (480 samples).
    assert total_bytes == frames * 480 * 2


def test_streaming_resampler_converts_24khz_frames_to_16khz() -> None:
    resampler = StreamingResampler(OPENAI_SAMPLE_RATE, VONAGE_SAMPLE_RATE)
    frames = 10

    total_bytes = 0
    for _ in range(frames):
        chunk = np.zeros(480, dtype="<i2").tobytes()
        total_bytes += len(resampler.process(chunk))
    total_bytes += len(resampler.flush())

    assert total_bytes == frames * VONAGE_FRAME_BYTES


def test_streaming_resampler_is_continuous_across_chunk_boundaries() -> None:
    duration_samples = VONAGE_SAMPLE_RATE  # 1 second
    t = np.arange(duration_samples) / VONAGE_SAMPLE_RATE
    amplitude = 16000
    frequency = 440.0
    sine = (amplitude * np.sin(2 * np.pi * frequency * t)).astype("<i2")

    resampler = StreamingResampler(VONAGE_SAMPLE_RATE, OPENAI_SAMPLE_RATE)
    output = bytearray()
    for start in range(0, duration_samples, VONAGE_FRAME_SAMPLES):
        output += resampler.process(sine[start : start + VONAGE_FRAME_SAMPLES].tobytes())
    output += resampler.flush()

    samples = np.frombuffer(bytes(output), dtype="<i2").astype(np.float32)
    # The steepest sample-to-sample step of a continuous 440Hz sine at 24kHz is
    # amplitude * 2*pi*f / rate; chunk-boundary discontinuities exceed it.
    max_continuous_step = amplitude * 2 * np.pi * frequency / OPENAI_SAMPLE_RATE
    assert np.abs(np.diff(samples)).max() < max_continuous_step * 1.5


def test_streaming_resampler_ignores_empty_and_odd_byte_input() -> None:
    resampler = StreamingResampler(VONAGE_SAMPLE_RATE, OPENAI_SAMPLE_RATE)

    assert resampler.process(b"") == b""
    assert resampler.process(b"\x01") == b""


def test_streaming_resampler_reset_discards_buffered_state() -> None:
    resampler = StreamingResampler(VONAGE_SAMPLE_RATE, OPENAI_SAMPLE_RATE)
    resampler.process(np.ones(VONAGE_FRAME_SAMPLES, dtype="<i2").tobytes())

    resampler.reset()

    assert resampler.flush() == b""
