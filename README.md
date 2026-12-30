# Kanti TTS on Arduino UNO Q custom brick

![Say It Out Loud cover: a text box that says "Hello from the Arduino UNO Q." above a waveform of the spoken audio, with the Edge Impulse and Arduino logos](docs/say-it-loud-cover.png)

An Arduino App Lab app for the **Arduino UNO Q**: type text in a web page, and the board speaks it out loud through a USB speaker. Everything runs on the board, offline.

The UNO Q has no official text-to-speech brick, because `arduino:tts` only supports the VENTUNO Q. This app includes a custom brick, [`tiny_tts`](python/tiny_tts/README.md), built on [Kanti Tiny](https://github.com/kantiai/kanti-tts). Kanti Tiny is a 254 KB English voice that runs on the Cortex-A53 CPU. The brick has the same API as `arduino:tts`, so you can reuse it in your own apps.

## What you need

- An Arduino UNO Q
- A **USB speaker**, or a USB sound card with a speaker. The UNO Q has no audio jack.
- A **powered USB-C hub**, so the board gets power and the speaker gets a USB port

## How it works

```
Browser (web_ui, port 7000) ──"say"──▶ main.py ──▶ tiny_tts brick ──▶ Kanti Tiny (C, 24 kHz)
        ▲                                               │
        └──── "speaking" / "idle" / "speech_error" ◀────┴──▶ resample → Speaker (USB, 48 kHz)
```

- `assets/` is the web page: a text box, Speak and Stop buttons, a volume slider and a **Boost loudness** checkbox. It talks to Python through the `arduino:web_ui` brick's WebSocket.
- `python/main.py` takes the `say`, `stop`, `volume` and `boost` messages and passes them to the brick. It sends back the sentence being spoken, when it's idle, and any errors.
- `python/tiny_tts/` is the custom TTS brick.
  - It speaks one sentence at a time, and renders the next sentence while the current one plays.
  - It resamples Kanti's 24 kHz output to the speaker's rate.
  - With **Boost**, each sentence is normalized to −1 dBFS so the voice is as loud as the speaker allows.

## Run it

1. Plug the USB speaker into the hub, and the hub into the UNO Q.
2. Copy the app to the board and start it:

   ```bash
   scp -r say-it-loud arduino@<board>.local:/home/arduino/ArduinoApps/
   ssh arduino@<board>.local
   arduino-app-cli app start user:say-it-loud
   arduino-app-cli app logs user:say-it-loud --all
   ```

   You can also open the app in Arduino App Lab and press **Run**. The first start installs `kanti-tts` from `python/requirements.txt`, so the board needs internet access that one time.
3. Open `http://<board>.local:7000`, type something and press **Speak** (or Ctrl + Enter).

## Test on a desktop

The brick has tests that replace the `arduino.*` modules with stubs and use a fake speaker:

```bash
python3 -m venv .venv
.venv/bin/pip install kanti-tts==1.0.1 numpy pytest
.venv/bin/pytest tests
```

## Troubleshooting

| Problem | Fix |
|---|---|
| The app fails at start with a speaker error | Plug in the USB speaker before starting the app. Check `aplay -l` on the board |
| Speech sounds too fast, slow or high-pitched | Check the log for "Resampling speech from 24000 Hz to …". The brick follows the rate the speaker really opened with |
| Too quiet | Turn the volume to 100 and enable **Boost loudness**. Check the speaker's own volume and the ALSA mixer (`alsamixer`) |
| A word is mispronounced | Respell it phonetically in the text |
| `ModuleNotFoundError: kanti_tts` | The board had no internet on the first run. Restart the app once it's online |

## Credits and license

- Voice: [Kanti Tiny](https://github.com/kantiai/kanti-tts) by Kanti AI, under Apache-2.0. See [`NOTICE`](NOTICE) and [`CMUDICT-LICENSE`](CMUDICT-LICENSE), which must ship with the app. The "Kanti" name and logo are not covered by the license.
- `assets/libs/arduino.js` and `assets/libs/socket.io.min.js` come from [arduino/app-bricks-examples](https://github.com/arduino/app-bricks-examples) (MPL-2.0 and MIT).
