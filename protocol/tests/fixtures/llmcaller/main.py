import json
import sys


def send(m):
    print(json.dumps({"jsonrpc": "2.0", **m}), flush=True)


for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"name": "t"}})
    elif method == "invoke":
        send({"id": "x1", "method": "llm.chat", "params": {"system": "Be brief.", "text": "Hello"}})
        for answer in sys.stdin:
            reply = json.loads(answer)
            if reply.get("id") == "x1":
                break
        send({"id": msg["id"], "result": {"exit_code": 0, "outputs": {"reply": reply}}})
    elif method == "shutdown":
        send({"id": msg["id"], "result": {}})
        break
