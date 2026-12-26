"""Test fixture plugin, raw protocol (stdlib only): reports what a run with picked files can see."""

import json
import os
import queue
import socket
import sys
import threading

inbox: queue.Queue = queue.Queue()
cancelled = threading.Event()


def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def output(value):
    send({"method": "output", "params": {"text": json.dumps(value) + "\n"}})


def writable(folder, names):
    """Which files could be written to, and whether a new one could be made."""
    done = []
    for name in [*names, "new.txt"]:
        try:
            open(os.path.join(folder, name), "a").close()
            done.append(name)
        except OSError:
            pass
    return done


def changed(path):
    try:
        with open(path, "a") as f:
            f.write("+")
        return True
    except OSError:
        return False


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def invoke(command, params):
    inputs, in_dir = params["inputs"], params["in_dir"]
    if command == "wait":
        output({"cid": socket.gethostname()})
        cancelled.wait()
        return None
    names = sorted(os.listdir(in_dir))
    paths = json.loads(inputs.get("note", "[]"))
    output(
        {
            "inputs": inputs,
            "in_dir": in_dir,
            "files": {n: read(os.path.join(in_dir, n)) for n in names},
            "writable": writable(in_dir, names),
            "seen": [p for p in paths if os.path.exists(p)],
            "changed": [p for p in paths if os.path.exists(p) and changed(p)],
        }
    )
    return 0


def read_stdin():
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        if msg.get("method") == "cancel":
            cancelled.set()
        inbox.put(msg)
    inbox.put(None)


threading.Thread(target=read_stdin, daemon=True).start()
while True:
    msg = inbox.get()
    if msg is None:
        break
    method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method is None or msg_id is None:
        continue
    if method == "initialize":
        send({"id": msg_id, "result": {"name": "picker"}})
    elif method == "invoke":
        code = invoke(params["command"], params)
        if code is None:
            send({"id": msg_id, "error": {"code": -32800, "message": "cancelled"}})
        else:
            send({"id": msg_id, "result": {"exit_code": code}})
    elif method == "shutdown":
        send({"id": msg_id, "result": {}})
        break
    else:
        send({"id": msg_id, "error": {"code": -32601, "message": f"unknown method {method}"}})
