"""Tiny TTS brick: offline English text-to-speech for the Arduino UNO Q, powered by Kanti Tiny.

The public API mirrors the official ``arduino:tts`` brick (``speak``, ``speak_stream``, ``cancel``,
``is_speaking``, ``wait_until_done``, ``synthesize_wav``, ``synthesize_pcm``,
``synthesize_pcm_stream``), so an app can switch between the two by changing one import.
"""

import io
import queue
import re
import threading
import time
import wave
from collections.abc import Callable, Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from types import TracebackType

import kanti_tts
import numpy as np

from arduino.app_peripherals.speaker import BaseSpeaker, Speaker
from arduino.app_utils import AppError, Logger, brick

logger = Logger("TinyTTS")

TTS_MAX_CHARS = 1024
TTS_MAX_QUEUE_SIZE = 128

# Where text is cut for the voice: after the end of a sentence, or at a line break.
_SENTENCE_END = re.compile(r"(?<=[.!?…;:])\s+|\n+")
# How often wait_until_done() checks whether the speech is over, in seconds.
_WAIT_POLL_S = 0.02
# Boost normalizes each sentence to this peak: -1 dBFS, which leaves headroom for cheap USB DACs.
_BOOST_PEAK = 29205
# Boost never amplifies more than this, so near-silent output is not blown up into noise.
_BOOST_MAX_GAIN = 8.0


class TinyTTSError(AppError):
    """Base class for Tiny TTS errors."""


class TinyTTSBusyError(TinyTTSError):
    """Raised when this instance already has an active speech session, or its queue is full."""


class SynthesisStream(AbstractContextManager["SynthesisStream"], Iterator[bytes]):
    """Iterator of PCM chunks that can be closed early, also as a ``with`` block."""

    def __init__(self, generator: Generator[bytes]) -> None:
        self._generator = generator

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.close()

    def __iter__(self) -> "SynthesisStream":
        return self

    def __next__(self) -> bytes:
        return next(self._generator)

    def close(self) -> None:
        self._generator.close()


def resample(pcm: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Resample mono int16 PCM with linear interpolation. 24 kHz to 48 kHz is an exact 2x."""
    if src_rate == dst_rate or len(pcm) == 0:
        return pcm
    n_out = int(round(len(pcm) * dst_rate / src_rate))
    positions = np.arange(n_out, dtype=np.float64) * (src_rate / dst_rate)
    out = np.interp(positions, np.arange(len(pcm)), pcm.astype(np.float32))
    return np.clip(np.rint(out), -32768, 32767).astype(np.int16)


def boost(pcm: np.ndarray) -> np.ndarray:
    """Normalize mono int16 PCM to a peak of -1 dBFS, with at most 8x gain."""
    peak = int(np.max(np.abs(pcm.astype(np.int32)))) if len(pcm) else 0
    if peak == 0:
        return pcm
    gain = min(_BOOST_PEAK / peak, _BOOST_MAX_GAIN)
    return np.clip(np.rint(pcm.astype(np.float32) * gain), -32768, 32767).astype(np.int16)


def split_text(text: str, max_chars: int = TTS_MAX_CHARS) -> list[str]:
    """Split text into sentences, cutting any sentence longer than max_chars at a space."""
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text.replace("\0", " ")):
        sentence = " ".join(sentence.split())
        while len(sentence) > max_chars:
            cut = sentence.rfind(" ", 0, max_chars + 1)
            if cut <= 0:
                cut = max_chars
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    return pieces


@brick
class TinyTTS:
    """Offline English text-to-speech brick, powered by Kanti Tiny (24 kHz, runs on the CPU)."""

    sample_rate = kanti_tts.sample_rate
    """Sample rate of the synthesized speech returned by the synthesize_* methods, in Hz."""

    def __init__(
        self,
        speaker: BaseSpeaker | None = None,
        volume: int = 100,
        boost: bool = True,
        max_queue_size: int = TTS_MAX_QUEUE_SIZE,
    ) -> None:
        """Initialize the TinyTTS brick.

        Args:
            speaker (BaseSpeaker, optional): Speaker for playback, opened as mono int16. If not
                provided, the first plugged speaker is used at 48 kHz.
            volume (int): Software volume, 0-100. Default: 100.
            boost (bool): Normalize each spoken sentence to -1 dBFS, so the voice plays as loud as
                the speaker allows. Default: True.
            max_queue_size (int): Maximum number of pending ``speak(block=False)`` requests.
        """
        if max_queue_size <= 0:
            raise ValueError("max_queue_size must be greater than 0.")

        self._speaker = speaker or Speaker(0, sample_rate=Speaker.RATE_48K, shared=True)
        self._speaker.volume = volume
        self.boost = boost

        self._on_sentence_cb: Callable[[str], None] | None = None
        self._on_idle_cb: Callable[[], None] | None = None
        self._on_error_cb: Callable[[str, Exception], None] | None = None

        self._active_session_lock = threading.Lock()
        self._cancelled: threading.Event | None = None
        self._speak_thread: threading.Thread | None = None
        # Each item is (cancel epoch, sentences); None stops the worker.
        self._speech_queue: queue.Queue[tuple[int, list[str]] | None] = queue.Queue(maxsize=max_queue_size)
        self._worker_lock = threading.Lock()
        self._cancel_epoch = 0
        self._pending_speech = 0
        # Renders the next sentence while the current one plays.
        self._render_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="TinyTTS-Render")

    @property
    def volume(self) -> int:
        """Software volume of the speaker, 0-100."""
        return self._speaker.volume

    @volume.setter
    def volume(self, volume: int) -> None:
        self._speaker.volume = volume

    def on_sentence(self, callback: Callable[[str], None] | None) -> None:
        """Register a callback called with each sentence when it starts playing."""
        self._on_sentence_cb = callback

    def on_idle(self, callback: Callable[[], None] | None) -> None:
        """Register a callback called when all speech has been played or cancelled."""
        self._on_idle_cb = callback

    def on_error(self, callback: Callable[[str, Exception], None] | None) -> None:
        """Register a callback called with the sentence and the error when a sentence can't be spoken."""
        self._on_error_cb = callback

    def start(self) -> None:
        """Start the TinyTTS brick by starting the speaker."""
        self._speaker.start()
        if np.dtype(self._speaker.format) != np.int16:
            raise TinyTTSError(f"TinyTTS needs an int16 speaker, got {self._speaker.format}.")
        if self._speaker.sample_rate != self.sample_rate:
            logger.info(f"Resampling speech from {self.sample_rate} Hz to {self._speaker.sample_rate} Hz for the speaker.")
        # Load the voice now, so the first sentence doesn't wait for it.
        kanti_tts.say("Ready.")

    def stop(self) -> None:
        """Stop the TinyTTS brick: cancel speech, stop the worker and the speaker."""
        self.cancel()
        with self._worker_lock:
            speak_thread = self._speak_thread
            self._speak_thread = None
        if speak_thread is not None and speak_thread.is_alive():
            try:
                self._speech_queue.put_nowait(None)
            except queue.Full:
                logger.warning("Speech queue is full, the worker cannot be notified to stop")
            speak_thread.join(timeout=1.0)
            if speak_thread.is_alive():
                logger.warning("Background speech worker did not terminate in time")
        self._render_pool.shutdown(wait=False, cancel_futures=True)
        self._speaker.stop()

    def cancel(self) -> None:
        """Stop the speech being played and drop any queued speech, without stopping the speaker."""
        with self._worker_lock:
            self._cancel_epoch += 1
            self._drain_speech_queue()
            cancelled = self._cancelled
        if cancelled is not None:
            logger.debug("Cancelling active speech session")
            cancelled.set()

    def is_speaking(self) -> bool:
        """Return True if speech is being played or is queued for playback."""
        with self._worker_lock:
            pending = self._pending_speech
        return pending > 0 or self._active_session_lock.locked()

    def wait_until_done(self, timeout: float | None = None) -> bool:
        """Block until nothing is being spoken or queued for speech.

        Args:
            timeout (float | None): Longest wait, in seconds. None (default) waits as long as it takes.

        Returns:
            bool: True when the speech is over, False when the timeout expired first.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.is_speaking():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(_WAIT_POLL_S)
        return True

    def speak(self, text: str, block: bool = True) -> None:
        """Synthesize speech from text and play it through the speaker, one sentence at a time.

        Args:
            text (str): English text to speak. Long text is split into sentences.
            block (bool): If True, return when playback is over. If False, queue the text and
                return at once: queued texts are played in order by a background worker, and
                errors are logged and reported to ``on_error`` instead of raised.

        Raises:
            TinyTTSBusyError: If ``block`` is True and this instance already has an active speech
                session, or if ``block`` is False and the speech queue is full.
            TinyTTSError: If a sentence can't be synthesized (only when ``block`` is True).
        """
        sentences = split_text(text)
        if not sentences:
            return

        if not block:
            self._enqueue_speech(sentences)
            return

        if not self._active_session_lock.acquire(blocking=False):
            raise TinyTTSBusyError("A speech session is already active on this instance.")
        with self._worker_lock:
            self._pending_speech += 1
            cancelled = threading.Event()
            self._cancelled = cancelled
        try:
            self._run_speech_session(sentences, cancelled, raise_errors=True)
        finally:
            self._end_request()

    def speak_stream(self, text_chunks: Iterable[str], block: bool = True) -> str:
        """Speak text while it is still being produced, such as the answer of a streaming LLM.

        Each sentence is queued as soon as it is complete. ``cancel()`` also ends the stream.

        Args:
            text_chunks (Iterable[str]): The text, in pieces of any length, in order.
            block (bool): If True (default), return when everything has been spoken.

        Returns:
            str: The text queued for speech, empty when there was nothing to say.
        """
        with self._worker_lock:
            epoch = self._cancel_epoch
        spoken: list[str] = []
        pending = ""
        for chunk in text_chunks:
            if self._cancel_epoch != epoch:
                return " ".join(spoken)
            *sentences, pending = _SENTENCE_END.split(pending + chunk)
            for sentence in filter(str.strip, sentences):
                self.speak(sentence, block=False)
                spoken.append(sentence.strip())
        if pending.strip() and self._cancel_epoch == epoch:
            self.speak(pending, block=False)
            spoken.append(pending.strip())
        if block:
            self.wait_until_done()
        return " ".join(spoken)

    def synthesize_pcm(self, text: str) -> bytes:
        """Synthesize speech and return it as raw PCM: mono, signed 16-bit little-endian, at ``sample_rate``.

        Raises:
            TinyTTSError: If the text contains nothing speakable.
        """
        with self.synthesize_pcm_stream(text) as stream:
            return b"".join(stream)

    def synthesize_wav(self, text: str) -> bytes:
        """Synthesize speech and return it as a WAV file (mono, 16-bit, ``sample_rate``).

        Raises:
            TinyTTSError: If the text contains nothing speakable.
        """
        pcm = self.synthesize_pcm(text)
        with io.BytesIO() as wav_io:
            with wave.open(wav_io, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(pcm)
            return wav_io.getvalue()

    def synthesize_pcm_stream(self, text: str) -> SynthesisStream:
        """Synthesize speech and yield raw PCM (as in ``synthesize_pcm``), one sentence per chunk.

        Returns:
            SynthesisStream: Iterator of PCM chunks; use it as a ``with`` block to close it early.
        """

        def generate() -> Generator[bytes]:
            for sentence in split_text(text):
                yield self._synthesize(sentence).astype("<i2").tobytes()

        return SynthesisStream(generate())

    def _synthesize(self, sentence: str) -> np.ndarray:
        """Synthesize one sentence as int16 PCM at 24 kHz."""
        try:
            return kanti_tts.say(sentence, numpy=True)
        except kanti_tts.KantiError as e:
            raise TinyTTSError(f"Could not synthesize '{sentence}': {e}") from e

    def _render(self, sentence: str) -> np.ndarray:
        """Synthesize one sentence and prepare it for the speaker: boost, resample, channels."""
        pcm = self._synthesize(sentence)
        if self.boost:
            pcm = boost(pcm)
        pcm = resample(pcm, self.sample_rate, self._speaker.sample_rate)
        if self._speaker.channels > 1:
            pcm = np.repeat(pcm, self._speaker.channels)  # Interleaved: the same sample on every channel.
        return pcm

    def _play(self, pcm: np.ndarray, cancelled: threading.Event) -> None:
        """Play PCM in speaker-sized chunks, stopping early when cancelled."""
        step = max(1, self._speaker.buffer_size) * self._speaker.channels
        for offset in range(0, len(pcm), step):
            if cancelled.is_set():
                return
            self._speaker.play(pcm[offset : offset + step])

    def _run_speech_session(self, sentences: list[str], cancelled: threading.Event, raise_errors: bool) -> None:
        """Speak sentences in order. The session lock must already be held."""
        try:
            future = self._render_pool.submit(self._render, sentences[0])
            for i, sentence in enumerate(sentences):
                if cancelled.is_set():
                    return
                try:
                    pcm = future.result()
                except Exception as e:
                    pcm = None
                    if raise_errors:
                        raise
                    logger.error(str(e))
                    self._notify(self._on_error_cb, sentence, e)
                if i + 1 < len(sentences):
                    future = self._render_pool.submit(self._render, sentences[i + 1])
                if pcm is None or len(pcm) == 0 or cancelled.is_set():
                    continue
                self._notify(self._on_sentence_cb, sentence)
                self._play(pcm, cancelled)
        finally:
            with self._worker_lock:
                self._cancelled = None
            self._active_session_lock.release()

    def _enqueue_speech(self, sentences: list[str]) -> None:
        """Queue sentences for FIFO playback, starting the worker thread if needed."""
        with self._worker_lock:
            try:
                self._speech_queue.put_nowait((self._cancel_epoch, sentences))
            except queue.Full:
                raise TinyTTSBusyError(
                    f"The speech queue is full ({self._speech_queue.maxsize} pending requests). "
                    "Wait for playback to catch up or call cancel() to drop queued speech."
                )
            self._pending_speech += 1
            if self._speak_thread is None or not self._speak_thread.is_alive():
                self._speak_thread = threading.Thread(target=self._speech_worker, daemon=True, name="TinyTTS-SpeakWorker")
                self._speak_thread.start()

    def _speech_worker(self) -> None:
        """Play queued speech requests in order until the stop sentinel arrives."""
        while True:
            item = self._speech_queue.get()
            if item is None:
                return
            epoch, sentences = item
            try:
                self._active_session_lock.acquire()
                with self._worker_lock:
                    if epoch < self._cancel_epoch:
                        self._active_session_lock.release()
                        continue
                    cancelled = threading.Event()
                    self._cancelled = cancelled
                try:
                    self._run_speech_session(sentences, cancelled, raise_errors=False)
                except Exception as e:
                    logger.error(f"Background speech session failed: {e}")
            finally:
                self._end_request()

    def _end_request(self) -> None:
        """Count one speech request as done, and report idle when none is left."""
        with self._worker_lock:
            self._pending_speech -= 1
            idle = self._pending_speech == 0
        if idle:
            self._notify(self._on_idle_cb)

    def _drain_speech_queue(self) -> None:
        """Drop all queued speech requests. Must be called with the worker lock held."""
        dropped = 0
        while True:
            try:
                item = self._speech_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self._speech_queue.put(item)
                break
            dropped += 1
        self._pending_speech -= dropped
        if dropped and self._pending_speech == 0:
            threading.Thread(target=self._notify, args=(self._on_idle_cb,), daemon=True).start()

    @staticmethod
    def _notify(callback: Callable[..., None] | None, *args: object) -> None:
        """Call a user callback, logging instead of raising its errors."""
        if callback is None:
            return
        try:
            callback(*args)
        except Exception as e:
            logger.error(f"TinyTTS callback failed: {e}")
