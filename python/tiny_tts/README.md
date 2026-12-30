# Tiny Text-to-Speech brick (`tiny_tts`)

Offline English text-to-speech for the Arduino UNO Q, running on the CPU. The voice is [Kanti Tiny](https://github.com/kantiai/kanti-tts): a 254 KB C engine and voice, with 24 kHz output and about 0.5 MB of working RAM. It needs no GPU, NPU, Docker container or network.

The official `arduino:tts` brick only runs on the VENTUNO Q. This brick has the same API, so an app can move between the two by changing one import.

## Usage

```python
from arduino.app_utils import App
from tiny_tts import TinyTTS

tts = TinyTTS()  # First plugged speaker, 48 kHz


def runner():
    tts.speak("Hello world, Arduino!")
    raise StopIteration


App.run(user_loop=runner)
```

Add `kanti-tts==1.0.1` to `python/requirements.txt`, and copy the `tiny_tts/` folder next to `main.py`.

## API

| Method | Description |
|---|---|
| `TinyTTS(speaker=None, volume=100, boost=True, max_queue_size=128)` | Create the brick. `speaker` is any mono or stereo int16 `Speaker`. The default is `Speaker(0, sample_rate=48000, shared=True)` |
| `speak(text, block=True)` | Speak text one sentence at a time. With `block=False`, the text is queued and played in order by a background worker |
| `speak_stream(text_chunks, block=True)` | Speak text while it's still being produced, such as an LLM answer streamed chunk by chunk |
| `cancel()` | Stop the current speech within one speaker buffer and drop the queue |
| `is_speaking()` / `wait_until_done(timeout=None)` | Check whether speech is playing or queued, or wait until it's over |
| `synthesize_pcm(text)` | Raw PCM `bytes`: mono, 16-bit little-endian, 24 kHz |
| `synthesize_wav(text)` | WAV file `bytes` (mono, 16-bit, 24 kHz) |
| `synthesize_pcm_stream(text)` | Iterator of PCM `bytes`, one chunk per sentence, usable as a `with` block |
| `volume` | Software volume, 0–100 |
| `boost` | When `True`, each spoken sentence is normalized to −1 dBFS (gain is capped at 8×). The software volume can only lower the level, so this is how you get the loudest voice |
| `on_sentence(cb(text))` | Called when each sentence starts playing |
| `on_idle(cb())` | Called when all speech has been played or cancelled |
| `on_error(cb(text, exc))` | Called when a queued sentence can't be spoken (for example, only symbols such as `###`) |
| `sample_rate` | `24000`, the rate of the synthesize_* output |

Errors raise `TinyTTSError`. A busy instance or a full queue raises `TinyTTSBusyError`.

## How it works

- **Sentences:** text is split at the end of each sentence and at line breaks. The next sentence is rendered while the current one plays, so there's no gap for synthesis.
- **Speaker rate:** Kanti outputs 24 kHz. The brick resamples to the speaker's real rate (an exact 2× for 48 kHz), because ALSA may fall back to another rate. Stereo speakers get the same signal on both channels.
- **Thread safety:** Kanti has its own global lock.

## Limits

- English only.
- Rare words and names may be mispronounced. Respell them phonetically in the text if needed.
- The tiny voice is clear but plain. It's a 190 KB neural voice, not Piper.

## Credits and license

Kanti Tiny is © 2026 Kanti AI, licensed under Apache-2.0. Its pronunciation dictionary comes from the CMU Pronouncing Dictionary, so ship `NOTICE` and `CMUDICT-LICENSE` with any app that uses this brick. The "Kanti" name and logo aren't covered by the license.
