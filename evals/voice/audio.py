"""Small audio helpers for the voice evaluation: WAV files, resampling, mixing, test noises.

Everything is mono 16-bit PCM held as float arrays in [-1, 1]. Only numpy: the clips are a
few seconds long, so whole-clip FFT resampling is exact enough and simple.
"""

import wave
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

Audio = NDArray[np.float64]


def read_wav(path: Path) -> tuple[Audio, int]:
    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: 16-bit PCM expected")
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64)
        channels, rate = w.getnchannels(), w.getframerate()
    if channels > 1:
        raw = raw.reshape(-1, channels).mean(axis=1)
    return raw / 32768.0, rate


def write_wav(path: Path, audio: Audio, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(to_pcm16(audio))


def to_pcm16(audio: Audio) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def from_pcm16(data: bytes) -> Audio:
    return np.frombuffer(data, dtype="<i2").astype(np.float64) / 32768.0


def resample(audio: Audio, rate: int, target: int) -> Audio:
    if rate == target or not len(audio):
        return audio
    n = round(len(audio) * target / rate)
    spectrum = np.fft.rfft(audio)
    size = n // 2 + 1
    if size <= len(spectrum):
        spectrum = spectrum[:size]
    else:
        spectrum = np.concatenate([spectrum, np.zeros(size - len(spectrum), complex)])
    return np.fft.irfft(spectrum, n) * (n / len(audio))


def rms(audio: Audio) -> float:
    return float(np.sqrt(np.mean(audio**2))) if len(audio) else 0.0


def mix(speech: Audio, noise: Audio, snr_db: float) -> Audio:
    """Speech with noise under it at a signal-to-noise ratio (noise looped or cut to fit)."""
    noise = np.resize(noise, len(speech))
    gain = rms(speech) / (rms(noise) * 10 ** (snr_db / 20) + 1e-12)
    out = speech + noise * gain
    peak = float(np.max(np.abs(out))) or 1.0
    return out / peak * 0.9 if peak > 0.99 else out


def pink_noise(seconds: float, rate: int, seed: int = 1) -> Audio:
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    spectrum = np.fft.rfft(rng.standard_normal(n))
    spectrum /= np.sqrt(np.maximum(np.arange(len(spectrum)), 1))
    out = np.fft.irfft(spectrum, n)
    return out / (np.max(np.abs(out)) or 1.0) * 0.5


def keyboard(seconds: float, rate: int, seed: int = 2) -> Audio:
    """Key clicks: short decaying noise bursts, 6-10 a second, uneven."""
    rng = np.random.default_rng(seed)
    out = np.zeros(int(seconds * rate))
    t = 0.0
    while t < seconds - 0.05:
        start = int(t * rate)
        length = int(0.012 * rate)
        burst = rng.standard_normal(length) * np.exp(-np.linspace(0, 6, length))
        out[start : start + length] += burst * rng.uniform(0.2, 0.6)
        t += rng.uniform(0.08, 0.18)
    return out


def silence(seconds: float, rate: int) -> Audio:
    return np.zeros(int(seconds * rate))
