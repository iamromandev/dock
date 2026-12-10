"""Host-side music server: wraps MusicGen-small (transformers + torch on Apple MPS) behind a small HTTP API.

torch with MPS cannot run in a container, so the music plugin calls this server instead.
POST /generate streams NDJSON ({"step","steps"} per pass, then {"audio","sample_rate","seed"} or {"error"}); audio is
base64 of 16-bit little-endian mono PCM. GET /health lists the models. Binds 127.0.0.1 only; port from
DOCK_SERVER_PORT (set by dock) or DOCK_MUSIC_PORT (default 7865).
"""

import base64
import json
import os
import random
import select
import socket
import sys
import threading
import traceback
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = ("musicgen-small",)
REPO = "facebook/musicgen-small"
REVISION = "4c8334b02c6ec4e8664a91979669a501ec497792"  # pins the weights; plugin.toml [weights] lists the same commit
MAX_SECONDS = 90
PASS_SECONDS = 30  # the longest window MusicGen is asked for in one pass
OVERLAP = 10  # seconds of the audio so far that a later pass continues from
SPARE = 1  # extra seconds asked of each pass, then cut off, because MusicGen gives slightly less than asked
TOKENS_PER_SECOND = 50
MAX_PROMPT = 500
MAX_BODY = 8192  # bytes
MAX_ERROR = 500  # characters of an error line
RATE = 32000
_state = {}  # "processor", "model", "device": filled lazily
_gpu = threading.Lock()  # one generation at a time: the GPU and the model are shared


class _ClientGone(Exception):
    """Writing to the client failed: it disconnected."""


class _TooLittleAudio(Exception):
    """A pass gave fewer samples than the join needs."""


def peer_alive(sock):
    """False once the client has closed or reset the connection (it sends nothing after its request body)."""
    try:
        if not select.select([sock], [], [], 0)[0]:
            return True  # nothing to read: still open (a socket timeout would make recv wait, so poll first)
        return sock.recv(1, socket.MSG_PEEK) != b""
    except OSError:
        return False


def _load():
    if not _state:
        import torch  # imported here so tests run without torch
        from transformers import AutoProcessor, MusicgenForConditionalGeneration

        device = "mps" if torch.backends.mps.is_available() else "cpu"
        _state["processor"] = AutoProcessor.from_pretrained(REPO, revision=REVISION)
        _state["model"] = MusicgenForConditionalGeneration.from_pretrained(REPO, revision=REVISION).to(device)  # ty: ignore[invalid-argument-type]
        _state["device"] = device
    return _state


def _clear_cache():
    """Free the MPS allocator cache: a 30 s pass holds about 5 GB that a 16 GB Mac needs for the next one."""
    import torch  # imported here so tests run without torch

    if torch.backends.mps.is_available():
        torch.mps.empty_cache()


def _seed(seed):
    import torch  # imported here so tests run without torch

    torch.manual_seed(seed)


def _backend(prompt, seconds, prompt_audio):
    """One MusicGen pass of `seconds` in total. With prompt_audio (int16 samples) the pass continues it and the
    result starts with that audio. Returns float or int16 samples at RATE."""
    import torch  # imported here so tests run without torch

    s = _load()
    import numpy as np

    kwargs: dict[str, object] = {"text": [prompt], "padding": True, "return_tensors": "pt"}
    new = seconds
    if prompt_audio is not None:
        # one 1-D float array per prompt; a tensor is read as (samples, channels) and refused as "not mono"
        kwargs["audio"] = [np.asarray(prompt_audio, dtype=np.float32) / 32767]
        kwargs["sampling_rate"] = RATE
        new = seconds - len(prompt_audio) / RATE  # max_new_tokens counts only what follows the prompt audio
    inputs = s["processor"](**kwargs).to(s["device"])
    with torch.no_grad():
        out = s["model"].generate(**inputs, max_new_tokens=round(new * TOKENS_PER_SECOND), do_sample=True,
                                  guidance_scale=3.0)
    return out[0, 0].float().cpu().tolist()


def _int16(samples):
    if len(samples) and isinstance(samples[0], float):
        return array("h", (max(-32768, min(32767, round(x * 32767))) for x in samples))
    return array("h", samples)


def plan_passes(seconds):
    """New seconds per pass: the first up to PASS_SECONDS, each later one up to PASS_SECONDS - OVERLAP."""
    passes = [min(seconds, PASS_SECONDS)]
    left = seconds - passes[0]
    while left > 0:
        passes.append(min(left, PASS_SECONDS - OVERLAP))
        left -= passes[-1]
    return passes


def _pass(prompt, seconds, tail, need):
    """One backend pass of `seconds` (+ SPARE) that must give at least `need` samples."""
    samples = _int16(_backend(prompt, seconds + SPARE, tail))
    if len(samples) < need:
        raise _TooLittleAudio("the model gave too little audio")
    return samples


def generate(req, on_step, alive=lambda: True):
    """Make req["seconds"] of music (req already validated). Returns (int16 LE mono PCM bytes, seed). `alive()` says
    whether the client is still there; _ClientGone is raised before a pass if not."""
    seed = req["seed"] if req["seed"] is not None else random.randrange(2**32)
    passes = plan_passes(req["seconds"])
    with _gpu:
        try:
            _seed(seed)
            audio = array("h")
            for i, new in enumerate(passes, 1):
                if not alive():
                    raise _ClientGone
                # MusicGen gives a little less than asked for: ask for SPARE more and cut each pass to its exact
                # length, so the next pass continues from exactly where the kept audio ends
                if i == 1:
                    audio = _pass(req["prompt"], new, None, new * RATE)[:new * RATE]
                else:
                    tail = audio[-OVERLAP * RATE:]
                    window = _pass(req["prompt"], OVERLAP + new, tail, (OVERLAP + new) * RATE)
                    audio.extend(window[OVERLAP * RATE:(OVERLAP + new) * RATE])
                on_step(i, len(passes))
        finally:
            _clear_cache()
    if len(audio) != req["seconds"] * RATE:
        raise _TooLittleAudio("the model gave too little audio")
    if sys.byteorder == "big":
        audio.byteswap()
    return audio.tobytes(), seed


def parse(body):
    """Validate a request body. Returns {"prompt","seconds","seed"}; raises ValueError."""
    try:
        req = json.loads(body)
    except ValueError:
        raise ValueError("body is not valid JSON") from None
    if not isinstance(req, dict):
        raise ValueError("body must be a JSON object")
    prompt = req.get("prompt")
    prompt = prompt.strip() if isinstance(prompt, str) else ""
    if not prompt or len(prompt) > MAX_PROMPT:
        raise ValueError(f"prompt must be a non-empty string of at most {MAX_PROMPT} characters")
    seconds, seed = req.get("seconds"), req.get("seed")
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError(f"seconds must be an integer from 1 to {MAX_SECONDS}")
    if seed is not None and (type(seed) is not int or not 0 <= seed < 2**32):
        raise ValueError("seed must be an integer from 0 to 4294967295 or null")
    return {"prompt": prompt, "seconds": seconds, "seed": seed}


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # seconds a read may stall (a client that sends nothing or half a body)

    def _host_ok(self):
        """Only this machine's own names (and the container alias): a web page rebinding another name to 127.0.0.1 is refused."""
        port = self.request.getsockname()[1]
        names = ("127.0.0.1", "localhost", "host.docker.internal")  # the last is how the plugin's container calls
        return self.headers.get("Host") in [f"{n}:{port}" for n in names]

    def log_message(self, format, *args):
        pass

    def _json(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _line(self, obj):
        self.wfile.write(json.dumps(obj).encode() + b"\n")
        self.wfile.flush()

    def do_GET(self):
        if not self._host_ok():
            self._json(403, {"error": "forbidden host"})
        elif self.path == "/health":
            self._json(200, {"ok": True, "models": list(MODELS)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._json(403, {"error": "forbidden host"})
        if self.path != "/generate":
            return self._json(404, {"error": "not found"})
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self._json(415, {"error": "Content-Type must be application/json"})
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            return self._json(400, {"error": "Content-Length must be a non-negative integer"})
        if length > MAX_BODY:
            return self._json(413, {"error": f"body must be at most {MAX_BODY} bytes"})
        try:
            req = parse(self.rfile.read(length))
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            try:
                self._write({"step": 0, "steps": len(plan_passes(req["seconds"]))})  # before any slow model work
                pcm, seed = generate(req, lambda n, total: self._write({"step": n, "steps": total}),
                                     lambda: peer_alive(self.connection))
            except _ClientGone:
                raise
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                message = " ".join(f"{type(e).__name__}: {e}".split())
                self._write({"error": message[:MAX_ERROR]})
                return
            self._write({"audio": base64.b64encode(pcm).decode(), "sample_rate": RATE, "seed": seed})
        except _ClientGone:
            pass  # a failed write means the client disconnected: abandon the generation

    def _write(self, obj):
        """Write one NDJSON line; only a failed socket write counts as the client leaving."""
        try:
            self._line(obj)
        except OSError:
            raise _ClientGone from None


def make_server(host, port):
    return ThreadingHTTPServer((host, port), Handler)


def main():
    # dock starts this with DOCK_SERVER_PORT set from [server].port in plugin.toml; DOCK_MUSIC_PORT is for a hand start
    port = int(os.environ.get("DOCK_SERVER_PORT") or os.environ.get("DOCK_MUSIC_PORT", "7865"))
    print(f"dock music server on http://127.0.0.1:{port}", flush=True)
    make_server("127.0.0.1", port).serve_forever()


if __name__ == "__main__":
    main()
