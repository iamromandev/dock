"""A plugin that asks the host llm.chat. invoke inputs:

  calls     the params of each llm.chat request
  together  send them all at once (else one after the other)
  exit      exit right after sending them
  notify    params of llm.chat notifications (no id) sent before the calls

Each answer is appended to the file `record` as one JSON line; outputs are {"replies": [...], "seconds": [...]}.
"""

import json
import os
import sys
import time


def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def answer_for(req_id, record):
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("id") == req_id and "method" not in msg:
            with open(record, "a") as f:
                f.write(json.dumps(msg) + "\n")
            return msg
    os._exit(0)


def go(inputs):
    calls, record = inputs["calls"], inputs["record"]
    ids = [f"x{n}" for n in range(1, len(calls) + 1)]
    replies, seconds = {}, []
    for params in inputs.get("notify", []):  # llm.chat without an id first
        send({"method": "llm.chat", "params": params})
    if inputs.get("together"):
        for req_id, params in zip(ids, calls):
            send({"id": req_id, "method": "llm.chat", "params": params})
        if inputs.get("exit"):
            os._exit(1)
        while len(replies) < len(ids):
            for line in sys.stdin:
                msg = json.loads(line)
                if msg.get("id") in ids and "method" not in msg:
                    replies[msg["id"]] = msg
                    with open(record, "a") as f:
                        f.write(json.dumps(msg) + "\n")
                    break
            else:
                os._exit(0)
    else:
        for req_id, params in zip(ids, calls):
            started = time.monotonic()
            send({"id": req_id, "method": "llm.chat", "params": params})
            replies[req_id] = answer_for(req_id, record)
            seconds.append(time.monotonic() - started)
    return {"replies": [replies[i] for i in ids], "seconds": seconds}


for line in sys.stdin:
    msg = json.loads(line)
    method, msg_id = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"id": msg_id, "result": {"name": "llmcaller"}})
    elif method == "shutdown":
        send({"id": msg_id, "result": {}})
        break
    elif method == "invoke":
        send({"id": msg_id, "result": {"exit_code": 0, "outputs": go(msg["params"]["inputs"])}})
