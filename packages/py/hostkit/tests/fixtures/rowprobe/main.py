"""Test fixture plugin, raw protocol (stdlib only), for the messages of a list screen.

`probe show` sends two rows: one names notes.md of the in folder, one /etc/hosts.
`probe ask` asks a question with a button and prints the answer as JSON; with no answer it ends with code 130.
"""

import json
import sys


def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def notify(method, **params):
    send({"method": method, "params": params})


def request(req_id, method, **params):
    """Send a request and wait for its answer; other messages (cancel) are ignored."""
    send({"id": req_id, "method": method, "params": params})
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("id") == req_id and "method" not in msg:
            return msg
    raise SystemExit(0)


def invoke(action):
    if action == "show":
        notify("rows", id="files", columns=["Name", "File"], rows=[["Notes", "notes.md"], ["Hosts", "/etc/hosts"]])
        return 0
    reply = request("ask-1", "prompt_user", prompt="Press Enter", kind="button", label="Stop", elapsed=2)
    result = reply.get("result", {})
    if result.get("eof"):
        return 130
    notify("output", text=json.dumps(result, sort_keys=True))
    return 0


for line in sys.stdin:
    if not line.strip():
        continue
    msg = json.loads(line)
    method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method is None or msg_id is None:
        continue
    if method == "initialize":
        send({"id": msg_id, "result": {"name": "rowprobe"}})
    elif method == "invoke":
        send({"id": msg_id, "result": {"exit_code": invoke(params["inputs"]["action"])}})
    elif method == "shutdown":
        send({"id": msg_id, "result": {}})
        break
    else:
        send({"id": msg_id, "error": {"code": -32601, "message": f"unknown method {method}"}})
