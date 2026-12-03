"""brain plugin for dock: turns a request into a flow with a local Ollama model, asked through the host's llm.chat (stdlib only).
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

import json
import queue
import sys
import threading

TIMEOUT = 120  # seconds for the model call (llm.chat's timeout)
MAX_STEPS = 16


class Cancelled(Exception):
    pass


class Failure(Exception):
    def __init__(self, message, code=-32000):
        super().__init__(message)
        self.code = code


class PlanError(Exception):
    """The model could not give a flow; the message is told to the user."""


inbox: queue.Queue = queue.Queue()
held: list = []  # messages read while waiting for an llm.chat answer, for the main loop to handle next
request_count = 0
cancelled = threading.Event()
state_lock = threading.Lock()
pending = 0  # invokes read from stdin and not yet finished; guarded by state_lock. A cancel with none is ignored.

VALUE = {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "boolean"},
                   {"type": "array", "items": {"type": "string"}}]}
STEPS_SCHEMA = {
    "type": "object",
    "properties": {
        "params": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "properties": {"type": {"enum": ["string", "int", "bool"]}, "required": {"type": "boolean"}},
                "required": ["type"],
            },
        },
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_STEPS,
            "items": {
                "type": "object",
                "properties": {
                    "plugin": {"type": "string"},
                    "command": {"type": "string"},
                    "inputs": {"type": "object", "additionalProperties": VALUE},
                    "label": {"type": "string"},
                },
                "required": ["plugin", "command"],
            },
        },
    },
    "required": ["steps"],
}
TEMPLATE_SCHEMA = {
    "type": "object",
    "properties": {"template": {"type": "string"}, "params": {"type": "object", "additionalProperties": VALUE}},
    "required": ["template"],
    "additionalProperties": False,
}
FLOW_SCHEMA = {"oneOf": [STEPS_SCHEMA, TEMPLATE_SCHEMA]}

SYSTEM = f"""You turn a request into a flow: an ordered list of steps, each running one command of one plugin.
Answer with one JSON object only, shaped like:
{{"params": {{}}, "steps": [{{"plugin": "<plugin id>", "command": "<command name>", "inputs": {{"<input>": "<value>"}}, "label": "<short text>"}}]}}

Rules:
- Use only the plugins, commands and inputs in the catalog below. Never invent any. Give every required input.
- Do not add steps the request does not ask for: use the fewest steps that do what it asks.
- Do not declare params: write the concrete values from the request into the inputs.
- At most {MAX_STEPS} steps. They run strictly in order; a failing step stops the flow.
- Input values are strings, integers, booleans or lists of strings (for a `list` input).
- References inside string values: {{work}} is a private folder every step can write to, {{steps.N.field}} is the
  output field `field` of step N (1-based, an earlier step), {{steps.N.field[i]}} is item i of a list output.
- {{work}} is scratch space, deleted after a successful run. Put a file there only when a later step reads it.
  Files the user asked for go to the current folder: leave out folder and file name inputs (such as `dir` or
  `output`) unless the request names one.
- The `label` is optional.
- If a template in the catalog's "templates" fits the request, answer {{"template": "<name>", "params": {{...}}}}
  instead of steps, giving every required param of that template; otherwise plan steps.
- A plugin with "installed": false may be used; dock installs it after the user approves the flow.

Catalog:
"""


def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def notify(method, **params):
    send({"method": method, "params": params})


def say_error(text):
    notify("log", level="error", message=text)


def read_catalog(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:  # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise PlanError(f"cannot read the catalog {path}: {e}") from e


def ask_model(prompt, catalog):
    """One llm.chat request to the host, waiting for its answer. Returns the flow, or raises PlanError (told to the
    user) or Cancelled. The answer is the only message read here; others wait in `held` for the main loop."""
    global request_count
    request_count += 1
    req_id = f"b{request_count}"
    send({"id": req_id, "method": "llm.chat", "params": {"system": SYSTEM + json.dumps(catalog, indent=1),
                                                           "text": prompt, "format": FLOW_SCHEMA, "timeout": TIMEOUT}})
    while True:
        if cancelled.is_set():
            raise Cancelled()
        try:
            msg = inbox.get(timeout=0.1)
        except queue.Empty:
            continue
        if msg is None:  # stdin closed: the main loop must stop too
            held.append(None)
            raise Cancelled()
        if msg.get("id") != req_id or msg.get("method"):
            held.append(msg)
            continue
        break
    error = msg.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, dict) else None
        if code == -32800:
            raise Cancelled()
        text = error.get("message") if isinstance(error, dict) else error
        raise PlanError(str(text)[:500])
    try:
        return json.loads(msg["result"]["content"])
    except (ValueError, KeyError, TypeError):
        raise PlanError("the model's answer is not JSON") from None


def check_template(answer):
    """A template answer is {"template": <non-empty str>, "params": <object>?} and nothing else; else PlanError."""
    name, params = answer.get("template"), answer.get("params", {})
    if (not isinstance(name, str) or not name or not isinstance(params, dict)
            or set(answer) - {"template", "params"}):
        raise PlanError("the model's template answer is malformed")


def plan(inputs):
    prompt, catalog_path = inputs.get("prompt"), inputs.get("catalog")
    if not isinstance(prompt, str) or not isinstance(catalog_path, str):
        raise Failure("plan needs the inputs prompt and catalog", -32602)
    try:
        flow = ask_model(prompt, read_catalog(catalog_path))
        if isinstance(flow, dict) and "template" in flow:
            check_template(flow)
    except PlanError as e:
        say_error(str(e))
        return {"exit_code": 1}
    return {"exit_code": 0, "outputs": {}, "flow": flow}


def handle(msg):
    global pending
    method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method is None or msg_id is None:
        return False
    try:
        if method == "initialize":
            result = {"name": "brain"}
        elif method == "invoke":
            if params.get("command") != "plan":
                raise Failure(f"unknown command {params.get('command')}", -32601)
            result = plan(params.get("inputs") or {})
        elif method == "shutdown":
            send({"id": msg_id, "result": {}})
            return True
        else:
            raise Failure(f"unknown method {method}", -32601)
        send({"id": msg_id, "result": result})
    except Cancelled:
        send({"id": msg_id, "error": {"code": -32800, "message": "cancelled"}})
    except Failure as e:
        send({"id": msg_id, "error": {"code": e.code, "message": str(e)}})
    finally:
        if method == "invoke":
            with state_lock:
                pending -= 1
                cancelled.clear()
    return False


def read_stdin():
    global pending
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("method") == "cancel":
            with state_lock:
                if pending:  # a cancel with nothing pending or running is ignored
                    cancelled.set()  # seen at once, even while the model call is busy
            continue
        if msg.get("method") == "invoke" and msg.get("id") is not None:
            with state_lock:
                pending += 1
        inbox.put(msg)
    inbox.put(None)


threading.Thread(target=read_stdin, daemon=True).start()
while True:
    message = held.pop(0) if held else inbox.get()
    if message is None or handle(message):
        break
