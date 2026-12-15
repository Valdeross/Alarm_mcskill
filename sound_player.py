"""Warm, non-fatiguing acoustic sound synthesis, WAV scaling, and async playback."""

from __future__ import annotations

import array
import hashlib
import math
import os
import struct
import time
import wave
import winsound
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from config import NotifierConfig, SOUNDS_CACHE_DIR

SAMPLE_RATE = 44100
_SYNTH_VERSION = "v2"
_last_played_at: float = 0.0


@dataclass(frozen=True)
class VoicePrimitive:
    """Single acoustic voice or note inside a notification sound."""

    freq_start: float
    freq_end: float
    duration_s: float
    start_offset_s: float
    decay_rate: float
    attack_s: float = 0.005
    harmonic2: float = 0.0
    harmonic3: float = 0.0
    voice_gain: float = 1.0


_PRESET_VOICES: Dict[str, List[VoicePrimitive]] = {
    # Warm wooden marimba duet (C4 -> G4, fast organic decay, zero shrill highs)
    "marimba_warm": [
        VoicePrimitive(261.63, 261.63, 0.22, 0.00, decay_rate=15.0, attack_s=0.004, harmonic2=0.14, voice_gain=0.95),
        VoicePrimitive(392.00, 392.00, 0.28, 0.09, decay_rate=12.5, attack_s=0.004, harmonic2=0.10, voice_gain=0.85),
    ],
    # Short muted wooden desk tap (tactile, calm, ideal for active mod chat)
    "wood_tap": [
        VoicePrimitive(205.00, 142.00, 0.075, 0.00, decay_rate=44.0, attack_s=0.002, harmonic2=0.08, voice_gain=1.0),
    ],
    # Smooth upward water droplet
    "water_drop": [
        VoicePrimitive(330.00, 585.00, 0.095, 0.00, decay_rate=24.0, attack_s=0.004, harmonic2=0.0, voice_gain=0.95),
    ],
    # Polyphonic Fmaj7 warm felt chord (F3 + A3 + C4 + E4)
    "velvet_chord": [
        VoicePrimitive(174.61, 174.61, 0.42, 0.00, decay_rate=7.5, attack_s=0.022, harmonic2=0.06, voice_gain=0.45),
        VoicePrimitive(220.00, 220.00, 0.42, 0.01, decay_rate=8.0, attack_s=0.022, harmonic2=0.04, voice_gain=0.40),
        VoicePrimitive(261.63, 261.63, 0.40, 0.02, decay_rate=8.5, attack_s=0.024, harmonic2=0.0, voice_gain=0.36),
        VoicePrimitive(329.63, 329.63, 0.36, 0.03, decay_rate=9.5, attack_s=0.026, harmonic2=0.0, voice_gain=0.26),
    ],
    # Soft muted harmonic chime without piercing sustain
    "glass_dew": [
        VoicePrimitive(523.25, 523.25, 0.26, 0.00, decay_rate=16.0, attack_s=0.008, harmonic2=0.06, voice_gain=0.72),
    ],
    # Low nocturnal double pulse (A3 -> D4)
    "breath_pulse": [
        VoicePrimitive(220.00, 220.00, 0.12, 0.00, decay_rate=18.0, attack_s=0.012, harmonic2=0.05, voice_gain=0.85),
        VoicePrimitive(293.66, 293.66, 0.19, 0.11, decay_rate=14.0, attack_s=0.012, harmonic2=0.04, voice_gain=0.80),
    ],
}


def compute_effective_volume(master_pct: int, channel_pct: int) -> int:
    """Combine master and per-channel percentages into a 0..100 integer."""
    m = max(0, min(100, int(master_pct)))
    c = max(0, min(100, int(channel_pct)))
    return max(0, min(100, int(round((m * c) / 100.0))))


def perceptual_gain(effective_pct: int) -> float:
    """Perceptual loudness curve so low percentages truly feel quiet and gentle."""
    norm = max(0.0, min(1.0, effective_pct / 100.0))
    if norm <= 0.0:
        return 0.0
    return (norm ** 1.85) * 0.34


def _prune_sounds_cache(cache_dir: Path, max_files: int = 32) -> None:
    try:
        wavs = [p for p in cache_dir.glob("*.wav") if not p.name.endswith(".tmp.wav")]
        if len(wavs) <= max_files:
            return
        wavs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in wavs[max_files:]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _synthesize_wav(target: Path, voices: List[VoicePrimitive], effective_pct: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.with_suffix(".tmp.wav")
    gain = perceptual_gain(effective_pct)
    if gain <= 0.0 or not voices:
        with wave.open(str(tmp_target), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(b"\x00\x00" * 64)
        os.replace(tmp_target, target)
        _prune_sounds_cache(target.parent)
        return

    total_dur = max(v.start_offset_s + v.duration_s for v in voices) + 0.02
    total_samples = max(1, int(SAMPLE_RATE * total_dur))
    mix = [0.0] * total_samples

    for v in voices:
        start_idx = int(v.start_offset_s * SAMPLE_RATE)
        n_samples = int(v.duration_s * SAMPLE_RATE)
        attack_n = max(1, int(v.attack_s * SAMPLE_RATE))
        phase = 0.0
        phase2 = 0.0
        phase3 = 0.0

        for i in range(n_samples):
            idx = start_idx + i
            if idx >= total_samples:
                break
            t = i / SAMPLE_RATE
            frac = i / max(1, n_samples - 1)

            # Smooth frequency glide if start != end
            freq = v.freq_start + (v.freq_end - v.freq_start) * frac
            dphi = 2.0 * math.pi * freq / SAMPLE_RATE
            phase += dphi
            phase2 += dphi * 2.0
            phase3 += dphi * 3.0

            # Raised-cosine micro attack + exponential acoustic decay
            if i < attack_n:
                env_att = 0.5 * (1.0 - math.cos(math.pi * (i / attack_n)))
            else:
                env_att = 1.0

            env_dec = math.exp(-v.decay_rate * t)
            # Soft tail fade in final 12ms so buffer ends cleanly at zero
            tail_n = int(0.012 * SAMPLE_RATE)
            if i > n_samples - tail_n:
                env_dec *= max(0.0, (n_samples - i) / tail_n)

            # Overtones decay faster than fundamental (warm natural timbre)
            h2_dec = math.exp(-(v.decay_rate * 2.2) * t) if v.harmonic2 else 0.0
            h3_dec = math.exp(-(v.decay_rate * 3.0) * t) if v.harmonic3 else 0.0

            sig = (
                math.sin(phase) * env_dec
                + v.harmonic2 * math.sin(phase2) * h2_dec
                + v.harmonic3 * math.sin(phase3) * h3_dec
            )
            mix[idx] += sig * env_att * v.voice_gain

    frames = bytearray(total_samples * 2)
    for idx, val_f in enumerate(mix):
        # Soft tanh limiter prevents harsh digital clipping
        scaled = math.tanh(val_f * gain) * 32767.0
        ival = max(-32767, min(32767, int(round(scaled))))
        struct.pack_into("<h", frames, idx * 2, ival)

    with wave.open(str(tmp_target), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(frames))
    os.replace(tmp_target, target)
    _prune_sounds_cache(target.parent)


def ensure_preset_wav(preset: str, effective_pct: int) -> Path:
    voices = _PRESET_VOICES.get(preset, _PRESET_VOICES["marimba_warm"])
    vol = max(0, min(100, int(effective_pct)))
    wav_path = SOUNDS_CACHE_DIR / f"{_SYNTH_VERSION}_{preset}_v{vol}.wav"
    if not wav_path.is_file():
        _synthesize_wav(wav_path, voices, vol)
    return wav_path


def _prepare_scaled_custom_wav(custom_path: Path, effective_pct: int) -> Path:
    """Scale 16-bit/8-bit PCM custom WAV files in software so the volume slider works."""
    vol = max(0, min(100, int(effective_pct)))
    if vol >= 98:
        return custom_path

    try:
        stat = custom_path.stat()
        sig = f"{custom_path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8")
        digest = hashlib.sha1(sig).hexdigest()[:12]
        out_path = SOUNDS_CACHE_DIR / f"custom_{digest}_v{vol}.wav"
        if out_path.is_file():
            return out_path

        out_path.parent.mkdir(parents=True, exist_ok=True)
        gain = (vol / 100.0) ** 1.65

        with wave.open(str(custom_path), "rb") as src:
            params = src.getparams()
            if params.comptype != "NONE" or params.sampwidth not in (1, 2):
                return custom_path
            raw = src.readframes(params.nframes)

        if params.sampwidth == 2:
            samples = array.array("h")
            samples.frombytes(raw)
            for i in range(len(samples)):
                samples[i] = max(-32767, min(32767, int(samples[i] * gain)))
            scaled_bytes = samples.tobytes()
        else:
            # 8-bit unsigned PCM centered at 128
            buf = bytearray(raw)
            for i in range(len(buf)):
                centered = (buf[i] - 128) * gain
                buf[i] = max(0, min(255, int(round(128 + centered))))
            scaled_bytes = bytes(buf)

        tmp_out = out_path.with_suffix(".tmp.wav")
        with wave.open(str(tmp_out), "wb") as dst:
            dst.setparams(params)
            dst.writeframes(scaled_bytes)
        os.replace(tmp_out, out_path)
        _prune_sounds_cache(out_path.parent)
        return out_path
    except Exception:
        return custom_path


def stop_sound() -> None:
    try:
        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


def channel_volume_for(alert_kind: str, cfg: NotifierConfig) -> Tuple[str, int]:
    if alert_kind == "MOD":
        return cfg.mod_sound_preset, cfg.mod_volume
    if alert_kind == "TRIGGER":
        return cfg.trigger_sound_preset, cfg.trigger_volume
    return cfg.pm_sound_preset, cfg.pm_volume


def play_alert_sound(alert_kind: str, cfg: NotifierConfig, force: bool = False) -> bool:
    """
    Play notification sound for alert_kind unless muted or inside anti-spam cooldown.
    Returns True if playback started.
    """
    global _last_played_at
    if not cfg.sound_enabled or cfg.sound_volume <= 0:
        return False

    preset, chan_vol = channel_volume_for(alert_kind, cfg)
    if preset == "none" or chan_vol <= 0:
        return False

    eff_vol = compute_effective_volume(cfg.sound_volume, chan_vol)
    if eff_vol <= 0:
        return False

    now = time.monotonic()
    if not force and cfg.sound_cooldown_sec > 0.0:
        if (now - _last_played_at) < cfg.sound_cooldown_sec:
            return False

    played = play_preset(preset, eff_vol, cfg.custom_wav_path)
    if played:
        _last_played_at = now
    return played


def play_preset(preset: str, effective_pct: int, custom_wav_path: str = "") -> bool:
    if preset == "none" or effective_pct <= 0:
        return False

    if preset == "custom":
        if custom_wav_path:
            custom = Path(custom_wav_path)
            if custom.is_file():
                try:
                    scaled = _prepare_scaled_custom_wav(custom, effective_pct)
                    winsound.PlaySound(
                        str(scaled),
                        winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                    )
                    return True
                except Exception:
                    pass
        preset = "marimba_warm"

    try:
        wav_file = ensure_preset_wav(preset, effective_pct)
        winsound.PlaySound(
            str(wav_file),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:
        return False
