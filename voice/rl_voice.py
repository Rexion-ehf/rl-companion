#!/usr/bin/env python3
"""rl-voice: offline push-to-talk voice control for the RL Companion kiosk.

Runs on the Raspberry Pi as a systemd --user service and listens on
127.0.0.1 only. The kiosk page (served from the PC) calls it from the
browser on the Pi:

  GET  /voice/status          state, mic presence, last transcript/answer, UI action
  POST /voice/listen          push-to-talk: record from the USB mic, recognise, answer
  POST /voice/cancel          stop listening
  POST /voice/client          kiosk reports rotate/audio toggle state and audio-busy
  POST /voice/text?text=...   run a command from text (testing)
  POST /voice/file?path=...   run a command from a WAV file (testing, localhost only)
  POST /voice/volume?dir=up|down

Speech recognition: Vosk small English model with a constrained grammar.
Answers are spoken with the data server's piper /tts endpoint through ALSA:
the USB speakerphone when one is connected, otherwise the default output
(HDMI on the kiosk, kept at its reduced volume by ~/.asoundrc).
"""
import array
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rl_voice_intents as vi  # noqa: E402

PORT = int(os.environ.get("RL_VOICE_PORT", "8097"))
SERVER = os.environ.get("RL_VOICE_SERVER", "http://127.0.0.1:8095").rstrip("/")
MODEL_DIR = os.path.expanduser(os.environ.get(
    "RL_VOICE_MODEL", "~/.local/share/rl-voice/vosk-model-small-en-us-0.15"))
PLAYBACK = os.environ.get("RL_VOICE_PLAYBACK", "1") != "0"
MAX_SECONDS = float(os.environ.get("RL_VOICE_MAX_SECONDS", "6"))
RATE = 16000
CHUNK = 1600  # 0.1 s of 16-bit mono

GRAMMAR = [
    "what is the score", "what's the score", "whats the score", "score", "the score",
    "how much time is left", "time left", "how much time left", "what is the time",
    "who is winning", "who's winning",
    "how am i doing", "how am i playing", "how are we doing", "my stats", "air time",
    "how much air time", "what is my air time", "possession", "my boost",
    "last match", "the last match", "how did the last match go", "how did the last game go",
    "did i win the last match", "did i win the last game", "did we win", "last game",
    "session record", "my record", "what is my record", "session stats", "what is my session record",
    "what is the session record", "streak", "what is my streak", "win loss",
    "my rank", "what is my rank", "what's my rank", "rank", "mmr", "my mmr", "rank change",
    "who is", "who's", "have i played", "have i played against", "have i played with",
    "have i played before", "do i know",
    "my weaknesses", "what are my weaknesses", "weaknesses", "last call out", "last callout",
    "what should i improve", "what should i work on", "focus area",
    "show live", "show the live view", "go to live", "live", "show overview", "overview",
    "show session", "show session stats", "session", "show last match", "show the last match",
    "show replay", "show the replay", "replay", "show replay analysis",
    "show three d replay", "show the three d replay", "three d replay", "show 3d replay",
    "show opponents", "opponents", "show playstyle", "show play style", "playstyle",
    "rotate on", "rotate off", "rotation on", "rotation off", "start rotation", "stop rotation",
    "turn on rotation", "turn off rotation", "rotate",
    "mute sounds", "mute sound", "mute the sounds", "unmute sounds", "unmute sound",
    "sounds off", "sounds on", "mute voice", "unmute voice", "voice off", "voice on",
    "mute", "unmute", "turn off sounds", "turn on sounds", "turn off voice", "turn on voice",
    "volume up", "volume down", "louder", "quieter", "turn up the volume", "turn down the volume",
    "turn it up", "turn it down",
    "test", "mic test", "microphone test", "testing", "can you hear me", "mic check",
    "help", "what can i say",
    "[unk]",
]

# ---------------------------------------------------------------- audio devices
_CARD_RE = re.compile(r"^card (\d+): (\S+) \[([^\]]*)\], device (\d+): (.*)$")


def _list_cards(cmd):
    try:
        out = subprocess.run([cmd, "-l"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    cards = []
    for line in out.splitlines():
        m = _CARD_RE.match(line.strip())
        if m:
            cards.append({"card": int(m.group(1)), "id": m.group(2), "name": m.group(3),
                          "device": int(m.group(4)), "desc": m.group(5)})
    return cards


def _is_hdmi(c):
    s = (c["id"] + " " + c["name"] + " " + c["desc"]).lower()
    return "hdmi" in s or "vc4" in s


def _is_usb(c):
    # USB cards expose their bus in /proc/asound/cardN/usbbus (or id "Device"/"Speak" etc.)
    if os.path.exists(f"/proc/asound/card{c['card']}/usbbus"):
        return True
    try:
        link = os.path.realpath(f"/sys/class/sound/card{c['card']}")
        return "/usb" in link
    except Exception:
        return False


def detect_devices():
    caps = [c for c in _list_cards("arecord") if not _is_hdmi(c)]
    usb_caps = [c for c in caps if _is_usb(c)] or caps
    mic = usb_caps[0] if usb_caps else None
    plays = [c for c in _list_cards("aplay") if not _is_hdmi(c) and _is_usb(c)]
    out = None
    if mic:
        same = [c for c in plays if c["card"] == mic["card"]]
        out = same[0] if same else None
    # Only a USB device that also records (a speakerphone/USB mic with speaker)
    # is treated as the speakerphone; other USB outputs (controllers, DACs) are ignored.
    return mic, out


# ---------------------------------------------------------------- recognizer
class Recognizer:
    def __init__(self):
        self.model = None
        self.lock = threading.Lock()
        self.error = None

    def load(self):
        if self.model is not None:
            return True
        try:
            from vosk import Model, SetLogLevel
            SetLogLevel(-1)
            self.model = Model(MODEL_DIR)
            self.error = None
            return True
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            return False

    def _run(self, pcm, grammar=None):
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(self.model, RATE, json.dumps(grammar)) if grammar else KaldiRecognizer(self.model, RATE)
        rec.SetWords(False)
        for i in range(0, len(pcm), 8000):
            rec.AcceptWaveform(pcm[i:i + 8000])
        return (json.loads(rec.FinalResult()).get("text") or "").strip()

    def transcribe(self, pcm):
        with self.lock:
            if not self.load():
                raise RuntimeError("speech model not available: " + str(self.error))
            g = self._run(pcm, GRAMMAR)
            free = self._run(pcm)
        return g, free


def wav_to_pcm16k(path):
    """Read a WAV file and return 16 kHz mono s16 PCM bytes (ffmpeg if needed)."""
    try:
        with wave.open(path) as w:
            if w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2:
                return w.readframes(w.getnframes())
    except Exception:
        pass
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg needed to convert " + path)
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(RATE),
                          "-f", "s16le", "-"], capture_output=True, timeout=30)
    return out.stdout


def rms(buf):
    a = array.array("h")
    a.frombytes(buf[: len(buf) - (len(buf) % 2)])
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / len(a))


# ---------------------------------------------------------------- service state
class Voice:
    def __init__(self):
        self.lock = threading.RLock()
        self.rec = Recognizer()
        self.source = vi.DataSource(SERVER)
        self.state = "idle"  # idle | listening | thinking | answer | nomic
        self.seq = 0
        self.transcript = ""
        self.answer = ""
        self.intent = ""
        self.action = None
        self.action_seq = 0
        self.speak = False
        self.error = None
        self.level = 0.0
        self.mic, self.out = detect_devices()
        self.cancel = threading.Event()
        self.busy = False
        self.client = {"rotate_on": False, "audio_busy": False, "t": 0}
        self.history = []
        self.play_proc = None
        self.volume = self._load_volume()
        threading.Thread(target=self._device_poll, daemon=True).start()
        threading.Thread(target=self._preload, daemon=True).start()

    # ---- devices
    def _preload(self):
        t = time.time()
        ok = self.rec.load()
        log(f"model {'loaded' if ok else 'FAILED: ' + str(self.rec.error)} in {time.time() - t:.1f}s")

    def _device_poll(self):
        while True:
            try:
                mic, out = detect_devices()
                with self.lock:
                    old = (self.mic or {}).get("card"), (self.out or {}).get("card")
                    new = (mic or {}).get("card"), (out or {}).get("card")
                    if old != new:
                        log(f"audio devices changed: mic={mic and mic['name']} out={out and out['name']}")
                        if out and (self.out or {}).get("card") != out["card"]:
                            self._apply_volume(out)
                    self.mic, self.out = mic, out
            except Exception as e:
                log(f"device poll error: {e!r}")
            time.sleep(3)

    def _vol_file(self):
        return os.path.expanduser("~/.local/state/rl-voice/volume")

    def _load_volume(self):
        try:
            return max(0, min(100, int(open(self._vol_file()).read().strip())))
        except Exception:
            return 70

    def _save_volume(self):
        try:
            os.makedirs(os.path.dirname(self._vol_file()), exist_ok=True)
            with open(self._vol_file(), "w") as f:
                f.write(str(self.volume))
        except Exception:
            pass

    def _mixer_controls(self, card):
        try:
            out = subprocess.run(["amixer", "-c", str(card), "scontrols"], capture_output=True,
                                 text=True, timeout=5).stdout
        except Exception:
            return []
        names = re.findall(r"Simple mixer control '([^']+)'", out)
        order = ["Speaker", "PCM", "Headphone", "Master", "Headset"]
        return sorted(names, key=lambda n: order.index(n) if n in order else 99)

    def _apply_volume(self, out):
        for name in self._mixer_controls(out["card"])[:2]:
            subprocess.run(["amixer", "-q", "-c", str(out["card"]), "sset", name, f"{self.volume}%", "unmute"],
                           capture_output=True, timeout=5)

    def change_volume(self, direction):
        with self.lock:
            out = self.out
            self.volume = max(0, min(100, self.volume + 15 * direction))
            self._save_volume()
            if out:
                self._apply_volume(out)
                return f"Volume {'up' if direction > 0 else 'down'}, {self.volume} percent."
            return (f"Volume {'up' if direction > 0 else 'down'} to {self.volume} percent for the speakerphone, "
                    "but no speakerphone is connected. Use the display's own volume for HDMI.")

    # ---- status
    def status(self):
        with self.lock:
            mic = self.mic
            st = self.state
            if not mic and st == "idle":
                st = "nomic"
            return {
                "ok": True, "state": st, "seq": self.seq,
                "mic_connected": bool(mic),
                "mic_name": mic and f"{mic['name']} (card {mic['card']})",
                "output": (self.out and f"{self.out['name']} (USB)") or "default (HDMI)",
                "speakerphone": bool(self.out),
                "volume": self.volume,
                "transcript": self.transcript, "answer": self.answer, "intent": self.intent,
                "speak": self.speak, "action": self.action, "action_seq": self.action_seq,
                "level": round(self.level, 1), "error": self.error,
                "model_loaded": self.rec.model is not None, "model_error": self.rec.error,
                "busy": self.busy,
            }

    def _set(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    # ---- push to talk
    def start_listen(self):
        with self.lock:
            if self.busy:
                return {"ok": False, "error": "busy"}
            if not self.mic:
                self.seq += 1
                self.state = "answer"
                self.transcript = ""
                self.intent = "nomic"
                self.answer = "No microphone connected. Plug in the USB speakerphone."
                self.action = None
                self.speak = False
                return {"ok": False, "error": "no microphone"}
            self.busy = True
            self.cancel.clear()
            self.state = "listening"
            self.transcript = ""
            self.error = None
            mic = dict(self.mic)
        threading.Thread(target=self._listen_worker, args=(mic,), daemon=True).start()
        return {"ok": True}

    def _record(self, mic):
        dev = f"plughw:{mic['card']},{mic['device']}"
        proc = subprocess.Popen(["arecord", "-q", "-D", dev, "-f", "S16_LE", "-r", str(RATE),
                                 "-c", "1", "-t", "raw"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        frames = []
        start = time.time()
        noise = None
        speech_started = False
        voiced = 0
        silence = 0.0
        calib = []
        try:
            while True:
                if self.cancel.is_set():
                    break
                buf = proc.stdout.read(CHUNK * 2)
                if not buf:
                    err = proc.stderr.read().decode(errors="replace").strip()
                    raise RuntimeError("microphone read failed" + (": " + err if err else ""))
                frames.append(buf)
                level = rms(buf)
                self.level = level
                el = time.time() - start
                if el < 0.3 and not speech_started:
                    calib.append(level)
                    noise = max(80.0, sorted(calib)[len(calib) // 2])
                    continue
                thr = max(350.0, (noise or 100.0) * 3.0)
                if level > thr:
                    voiced += 1
                    if voiced >= 2:
                        speech_started = True
                    silence = 0.0
                else:
                    if not speech_started:
                        voiced = 0
                    silence += 0.1
                if speech_started and silence >= 0.9:
                    break
                if not speech_started and el >= 4.0:
                    break
                if el >= MAX_SECONDS:
                    break
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            self.level = 0.0
        return b"".join(frames), speech_started

    def _listen_worker(self, mic):
        try:
            pcm, heard = self._record(mic)
            if self.cancel.is_set():
                self._set(state="idle")
                return
            self._set(state="thinking")
            if not heard:
                self._finish({"intent": "nospeech", "answer": "I didn't hear anything. Tap the mic and try again.",
                              "speak": True, "action": None, "transcript": ""})
                return
            self._process_pcm(pcm)
        except Exception as e:
            log(f"listen error: {e!r}")
            self._finish({"intent": "error", "answer": f"Microphone error: {e}", "speak": False,
                          "action": None, "transcript": ""})
        finally:
            with self.lock:
                self.busy = False

    def _process_pcm(self, pcm):
        g, free = self.rec.transcribe(pcm)
        self._process_text(g, free)

    def _process_text(self, g, free=None):
        ctx = {"rotate_on": self.client.get("rotate_on"), "mic_name": self.status()["mic_name"]}
        res = vi.handle_text(g, self.source, free_text=free, context=ctx)
        if res["intent"] == "test" and vi.normalize(g):
            res["transcript"] = vi.normalize(g)
            res = dict(res)
            res.update(vi.answer("test", {}, {}, None, transcript=res["transcript"],
                                 context={"mic_name": ctx.get("mic_name")}))
        # If the grammar heard nothing useful but free recognition did, retry with free text.
        if res["intent"] == "unknown" and free and vi.normalize(free) != vi.normalize(g):
            alt = vi.handle_text(free, self.source, free_text=free, context=ctx)
            if alt["intent"] != "unknown":
                res = alt
        if res["intent"] == "volume":
            res["answer"] = self.change_volume(res["slots"]["dir"])
            res["speak"] = True
        self._finish(res)
        return res

    def _finish(self, res):
        with self.lock:
            self.seq += 1
            self.state = "answer"
            self.transcript = res.get("transcript", "")
            self.answer = res.get("answer", "")
            self.intent = res.get("intent", "")
            self.action = res.get("action")
            if self.action:
                self.action_seq += 1
            self.speak = bool(res.get("speak"))
            self.history.append({"t": time.strftime("%H:%M:%S"), "transcript": self.transcript,
                                 "intent": self.intent, "answer": self.answer})
            self.history = self.history[-30:]
            seq = self.seq
            speak = self.speak and PLAYBACK and bool(self.answer)
            text = self.answer
        log(f"intent={self.intent} transcript={self.transcript!r} answer={self.answer!r}")
        if speak:
            threading.Thread(target=self._speak, args=(text,), daemon=True).start()
        threading.Timer(12.0, self._back_to_idle, args=(seq,)).start()

    def _back_to_idle(self, seq):
        with self.lock:
            if self.seq == seq and self.state == "answer":
                self.state = "idle"

    # ---- speech output
    def _kiosk_audio_busy(self):
        c = self.client
        return bool(c.get("audio_busy")) and (time.time() - c.get("t", 0) < 5)

    def _speak(self, text):
        try:
            # Don't talk over demo sounds, the announcer or the end-of-match call-out.
            waited = 0.0
            while self._kiosk_audio_busy() and waited < 25:
                time.sleep(0.25)
                waited += 0.25
            url = SERVER + "/tts?text=" + urllib.parse.quote(text[:400])
            with urllib.request.urlopen(url, timeout=20) as r:
                wav = r.read()
            with self.lock:
                out = self.out
                if self.play_proc and self.play_proc.poll() is None:
                    self.play_proc.terminate()
            cmd = ["aplay", "-q"]
            if out:
                cmd += ["-D", f"plughw:{out['card']},{out['device']}"]
            p = subprocess.Popen(cmd + ["-"], stdin=subprocess.PIPE)
            self.play_proc = p
            p.communicate(wav, timeout=60)
        except Exception as e:
            log(f"speak error: {e!r}")

    def run_file(self, path):
        pcm = wav_to_pcm16k(path)
        self._set(state="thinking")
        g, free = self.rec.transcribe(pcm)
        res = self._process_text(g, free)
        res["free_transcript"] = free
        res["grammar_raw"] = g
        return res


V = None


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # Chromium Private/Local Network Access: the kiosk page comes from the
        # gaming PC's LAN address and calls 127.0.0.1 on the Pi.
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Allow-Local-Network", "true")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send({"ok": True})

    def _route(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.rstrip("/") or "/"
        local = self.client_address[0] in ("127.0.0.1", "::1")
        if path == "/voice/status":
            return self._send(V.status())
        if path == "/voice/listen":
            return self._send(V.start_listen())
        if path == "/voice/cancel":
            V.cancel.set()
            return self._send({"ok": True})
        if path == "/voice/client":
            with V.lock:
                if "rotate_on" in q:
                    V.client["rotate_on"] = q["rotate_on"][0] in ("1", "true")
                if "audio_busy" in q:
                    V.client["audio_busy"] = q["audio_busy"][0] in ("1", "true")
                V.client["t"] = time.time()
            return self._send({"ok": True})
        if path == "/voice/history":
            return self._send({"history": V.history})
        if path in ("/voice/text", "/voice/file") and not local:
            return self._send({"ok": False, "error": "localhost only"}, 403)
        if path == "/voice/text":
            text = (q.get("text") or [""])[0]
            free = (q.get("free") or [None])[0]
            res = V._process_text(text, free)
            return self._send(res)
        if path == "/voice/file":
            p = (q.get("path") or [""])[0]
            if not os.path.isfile(p):
                return self._send({"ok": False, "error": "file not found"}, 404)
            try:
                return self._send(V.run_file(p))
            except Exception as e:
                return self._send({"ok": False, "error": repr(e)}, 500)
        if path == "/voice/volume":
            d = (q.get("dir") or ["up"])[0]
            return self._send({"ok": True, "answer": V.change_volume(1 if d == "up" else -1)})
        return self._send({"ok": False, "error": "not found"}, 404)

    def do_GET(self):
        self._route()

    def do_POST(self):
        self._route()


def main():
    global V
    V = Voice()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log(f"rl-voice listening on 127.0.0.1:{PORT}, data server {SERVER}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
