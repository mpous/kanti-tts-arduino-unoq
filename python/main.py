from arduino.app_bricks.web_ui import WebUI
from arduino.app_utils import App, Logger

from tiny_tts import TTS_MAX_CHARS, TinyTTS, TinyTTSError

logger = Logger("SayItLoud")

ui = WebUI()
tts = TinyTTS(boost=True)


def on_say(sid, data):
    text = str((data or {}).get("text", "")).strip()
    if not text:
        return {"ok": False, "error": "Type something to say."}
    if len(text) > TTS_MAX_CHARS:
        return {"ok": False, "error": f"Keep it under {TTS_MAX_CHARS} characters."}
    try:
        tts.speak(text, block=False)
    except TinyTTSError as e:
        return {"ok": False, "error": str(e)}
    logger.info(f"Saying: {text}")
    return {"ok": True}


def on_stop(sid, data):
    tts.cancel()
    return {"ok": True}


def on_volume(sid, data):
    try:
        tts.volume = max(0, min(100, int((data or {}).get("volume", 100))))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Volume must be a number from 0 to 100."}
    broadcast_settings()
    return {"ok": True}


def on_boost(sid, data):
    tts.boost = bool((data or {}).get("boost", True))
    broadcast_settings()
    return {"ok": True}


def broadcast_settings(sid=None):
    ui.send_message("settings", {"volume": tts.volume, "boost": tts.boost, "max_chars": TTS_MAX_CHARS})


ui.on_message("say", on_say)
ui.on_message("stop", on_stop)
ui.on_message("volume", on_volume)
ui.on_message("boost", on_boost)
ui.on_connect(broadcast_settings)

tts.on_sentence(lambda sentence: ui.send_message("speaking", {"text": sentence}))
tts.on_idle(lambda: ui.send_message("idle", {}))
tts.on_error(lambda sentence, e: ui.send_message("speech_error", {"text": sentence, "error": str(e)}))

App.run()
