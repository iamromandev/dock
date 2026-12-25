"""A stand-in dev.dock.llm. The chat text picks what it does:

  echo:<x>   answer content "<x>"          chatty:<x>  send a bar, an output, a table and an info log, then answer
  hang       answer -32800 once cancelled  fail        log an error and answer exit_code 1
  crash      exit at once                  slow        answer after 0.2 s

Given an image it also answers image: true and the SHA-256 of its bytes.

$FAKE_LLM_INIT_DELAY delays the answer to initialize (seconds, a cancel ends it); with $FAKE_LLM_DIE set it exits right after it.
Each start appends its pid to $FAKE_LLM_PIDS; an invoke that arrives while another runs appends "overlap" there.
"""

import base64
import hashlib
import json
import os
import queue
import sys
import threading
import time

jobs: queue.Queue = queue.Queue()
cancelled = threading.Event()
busy = threading.Lock()


def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def note(text):
    if "FAKE_LLM_PIDS" not in os.environ:  # in a container: nobody to tell
        return
    with open(os.environ["FAKE_LLM_PIDS"], "a") as f:
        f.write(text + "\n")


def chat(msg_id, inputs):
    text = inputs.get("text", "")
    if text == "crash":
        os._exit(3)
    if text == "hang":
        cancelled.wait()
        return send({"id": msg_id, "error": {"code": -32800, "message": "cancelled"}})
    if text == "fail":
        send({"method": "log", "params": {"level": "error", "message": "the model's answer was cut off"}})
        return send({"id": msg_id, "result": {"exit_code": 1}})
    if text == "slow":
        time.sleep(0.2)
    if text.startswith("chatty:"):
        send({"method": "bar", "params": {"id": "llm", "label": "llm", "percent": 50}})
        send({"method": "output", "params": {"text": "not for the caller"}})
        send({"method": "table", "params": {"id": "t", "title": "", "columns": ["a"], "rows": []}})
        send({"method": "log", "params": {"level": "info", "message": "asking"}})
    content = text.split(":", 1)[-1]
    outputs = {
        "content": content,
        "done_reason": "stop",
        "prompt_tokens": 1,
        "answer_tokens": 1,
        "format": inputs.get("format"),
    }
    if "image" in inputs:  # the confirmation, and what arrived
        outputs["image"] = True
        outputs["sha256"] = hashlib.sha256(base64.b64decode(inputs["image"])).hexdigest()
    if text.startswith("chatty:"):
        send({"method": "bar", "params": {"id": "llm", "label": "llm", "percent": 100, "done": True}})
    send({"id": msg_id, "result": {"exit_code": 0, "outputs": outputs}})


def work():
    while True:
        msg = jobs.get()
        if msg is None:
            return
        method, msg_id = msg.get("method"), msg.get("id")
        if method == "initialize":
            cancelled.wait(float(os.environ.get("FAKE_LLM_INIT_DELAY", 0)))  # a cancel ends the wait
            send({"id": msg_id, "result": {"name": "llm"}})
            if os.environ.get("FAKE_LLM_DIE"):
                os._exit(4)
        elif method == "shutdown":
            send({"id": msg_id, "result": {}})
            os._exit(0)
        elif method == "invoke":
            busy.acquire()
            try:
                cancelled.clear()
                chat(msg_id, msg.get("params", {}).get("inputs", {}))
            finally:
                busy.release()
        elif msg_id is not None:
            send({"id": msg_id, "error": {"code": -32601, "message": "no such method"}})


def main():
    note(str(os.getpid()))
    threading.Thread(target=work, daemon=True).start()
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("method") == "cancel":
            cancelled.set()
        else:
            if msg.get("method") == "invoke" and (busy.locked() or not jobs.empty()):
                note("overlap")
            jobs.put(msg)
    os._exit(0)


main()
