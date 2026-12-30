"""Desktop tests for the tiny_tts brick, with the arduino.* modules replaced by stubs.

Run from the app folder:
    python3 -m venv .venv && .venv/bin/pip install kanti-tts==1.0.1 numpy pytest
    .venv/bin/pytest tests
"""

import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest


class FakeSpeaker:
    """Records what would be played, at a configurable rate and channel count."""

    RATE_48K = 48000

    def __init__(self, device=None, sample_rate=48000, channels=1, buffer_size=1024, realtime=False, **kwargs):
        self.sample_rate = sample_rate
        self.channels = channels
        self.buffer_size = buffer_size
        self.format = np.dtype(np.int16)
        self.realtime = realtime
        self._volume = 100
        self.started = False
        self.chunks = []

    @property
    def volume(self):
        return self._volume

    @volume.setter
    def volume(self, v):
        if not 0 <= v <= 100:
            raise ValueError("Volume must be between 0 and 100.")
        self._volume = v

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def play(self, chunk):
        assert self.started and chunk.dtype == self.format and len(chunk)
        self.chunks.append(chunk.copy())
        if self.realtime:
            time.sleep(len(chunk) / self.channels / self.sample_rate)

    @property
    def played(self):
        return np.concatenate(self.chunks) if self.chunks else np.zeros(0, np.int16)


def _install_stubs():
    class AppError(Exception):
        pass

    class Logger:
        def __init__(self, name):
            pass

        def __getattr__(self, level):
            return lambda *a, **k: None

    utils = types.ModuleType("arduino.app_utils")
    utils.AppError = AppError
    utils.Logger = Logger
    utils.brick = lambda cls: cls
    speaker = types.ModuleType("arduino.app_peripherals.speaker")
    speaker.BaseSpeaker = FakeSpeaker
    speaker.Speaker = FakeSpeaker
    sys.modules.update(
        {
            "arduino": types.ModuleType("arduino"),
            "arduino.app_utils": utils,
            "arduino.app_peripherals": types.ModuleType("arduino.app_peripherals"),
            "arduino.app_peripherals.speaker": speaker,
        }
    )
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))


_install_stubs()
from tiny_tts import TinyTTS, TinyTTSError  # noqa: E402
from tiny_tts.tiny_tts import boost, resample, split_text  # noqa: E402


def make_tts(**speaker_args):
    spk = FakeSpeaker(**speaker_args)
    tts = TinyTTS(speaker=spk)
    tts.start()
    return tts, spk


def test_synthesize_pcm_is_24k_int16():
    tts, _ = make_tts()
    pcm = np.frombuffer(tts.synthesize_pcm("Hello from the Arduino UNO Q."), dtype="<i2")
    assert tts.sample_rate == 24000
    assert 0.5 < len(pcm) / 24000 < 5


def test_synthesize_wav_header():
    import io
    import wave

    tts, _ = make_tts()
    with wave.open(io.BytesIO(tts.synthesize_wav("Testing one two three."))) as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (1, 2, 24000)
        assert wf.getnframes() > 0


def test_resample_and_boost():
    pcm = (np.sin(np.arange(2400) / 10) * 1000).astype(np.int16)
    assert len(resample(pcm, 24000, 48000)) == 4800
    assert len(resample(pcm, 24000, 44100)) == 4410
    assert resample(pcm, 24000, 24000) is pcm
    assert np.max(np.abs(boost(pcm))) == pytest.approx(8 * 1000, rel=0.01)  # capped at 8x
    loud = (np.sin(np.arange(2400) / 10) * 10000).astype(np.int16)
    assert np.max(np.abs(boost(loud))) == pytest.approx(29205, rel=0.001)  # -1 dBFS


def test_split_text():
    assert split_text("Hello there. How are you?\nFine!") == ["Hello there.", "How are you?", "Fine!"]
    assert split_text("   \n  ") == []
    long = " ".join(["word"] * 400)
    assert all(len(p) <= 1024 for p in split_text(long))
    assert " ".join(split_text(long)) == long


def test_speak_blocking_plays_at_speaker_rate():
    tts, spk = make_tts(sample_rate=48000)
    native = np.frombuffer(tts.synthesize_pcm("Your coffee is ready."), dtype="<i2")
    tts.speak("Your coffee is ready.")
    assert len(spk.played) == 2 * len(native)
    assert np.max(np.abs(spk.played)) == pytest.approx(29205, rel=0.01)


def test_speak_stereo_and_no_boost():
    tts, spk = make_tts(sample_rate=24000, channels=2)
    tts.boost = False
    native = np.frombuffer(tts.synthesize_pcm("Left and right."), dtype="<i2")
    tts.speak("Left and right.")
    assert np.array_equal(spk.played[0::2], native) and np.array_equal(spk.played[1::2], native)


def test_queue_callbacks_and_idle():
    tts, _ = make_tts()
    sentences, idle = [], threading.Event()
    tts.on_sentence(sentences.append)
    tts.on_idle(idle.set)
    tts.speak("First sentence. Second sentence.", block=False)
    tts.speak("Third one.", block=False)
    assert idle.wait(10)
    assert sentences == ["First sentence.", "Second sentence.", "Third one."]
    assert not tts.is_speaking()


def test_cancel_stops_quickly():
    tts, spk = make_tts(realtime=True)
    idle = threading.Event()
    tts.on_idle(idle.set)
    tts.speak("This is a long paragraph. " * 10, block=False)
    tts.speak("This should never be heard.", block=False)
    time.sleep(0.5)
    tts.cancel()
    assert idle.wait(2)
    assert len(spk.played) / 48000 < 1.5
    assert tts.wait_until_done(1)


def test_unspeakable_text():
    tts, _ = make_tts()
    with pytest.raises(TinyTTSError):
        tts.speak("🙂🙂🙂")
    errors, idle = [], threading.Event()
    tts.on_error(lambda s, e: errors.append(s))
    tts.on_idle(idle.set)
    tts.speak("🙂🙂🙂\nHello.", block=False)
    assert idle.wait(10) and errors == ["🙂🙂🙂"]


def test_volume_validation():
    tts, spk = make_tts()
    tts.volume = 40
    assert spk.volume == 40
    with pytest.raises(ValueError):
        tts.volume = 150
