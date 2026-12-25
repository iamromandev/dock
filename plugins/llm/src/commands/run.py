"""The chat command: checks the inputs, asks the model once and returns its answer."""

import json
import os

from clients import client
from plugkit import cancel, net, rpc, ui
from plugkit.cancel import Cancelled, Failure

DEFAULT_URL = "http://host.docker.internal:11434"
DEFAULT_MODEL = "qwen2.5:7b"
NUM_CTX = (2048, 32768, 8192)  # min, max, default
TIMEOUT = (1, 1800, 600)


def optional_int(inputs, name, bounds):
    """The int input `name` within bounds (-32602 for a wrong type, Failure when out of range) or its default."""
    low, high, default = bounds
    value = inputs.get(name)
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool):
        raise Failure(f"{name} must be an integer", -32602)
    if not low <= value <= high:
        raise Failure(f"{name} must be between {low} and {high}")
    return value


def schema_of(inputs):
    """The JSON schema in the format input (a JSON string), or None. Raises Failure."""
    raw = rpc.optional_str(inputs, "format")
    if raw is None:
        return None
    try:
        schema = json.loads(raw)
    except ValueError:
        schema = None
    if not isinstance(schema, dict):
        raise Failure("format must be a JSON schema object")
    return schema


def ask(base, model, inputs, num_ctx, schema, timeout, image, call):
    """Runs in a thread: the call and the checks on its answer. Raises Failure or Cancelled. An unexpected error is
    told by its type only (it might quote the text). An image call shows no bar: the host would show it as the
    caller's own, over the caller's "12 of 188 done"."""
    try:
        if image is None:
            ui.bar(None, message="waiting for the model")
        content, reason, used, made = client.post(base, model, inputs["system"], inputs["text"], num_ctx, schema,
                                                   timeout, call, image)
        if reason == "length":
            raise Failure("the model's answer was cut off")
        if not content.strip():
            raise Failure("the model sent an empty answer")
        if schema is not None:
            try:
                json.loads(content)
            except ValueError:
                raise Failure("the model's answer is not valid JSON") from None
    except (Cancelled, Failure):
        raise
    except Exception as e:
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None
    outputs = {"content": content, "done_reason": reason, "prompt_tokens": used, "answer_tokens": made}
    if image is None:
        ui.bar(100, done=True)
    else:
        outputs["image"] = True  # tells the caller that the model was given the picture
    return outputs


def run(inputs, ctx):
    """The chat command. An unexpected error is told by its type only (it might quote the text), as -32603."""
    try:
        return checked_run(inputs, ctx)
    except (Cancelled, Failure):
        raise
    except Exception as e:
        ui.say("error", f"llm failed: {type(e).__name__}")
        raise Failure(f"internal error: {type(e).__name__}", -32603) from None


def checked_run(inputs, ctx):
    rpc.require_str(inputs, "system")
    rpc.require_str(inputs, "text")
    model = rpc.optional_str(inputs, "model") or os.environ.get("DOCK_LLM_MODEL") or DEFAULT_MODEL
    num_ctx = optional_int(inputs, "num_ctx", NUM_CTX)
    timeout = optional_int(inputs, "timeout", TIMEOUT)
    schema = schema_of(inputs)
    image = rpc.optional_str(inputs, "image")
    base = (os.environ.get(client.URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    return cancel.run_worker(ask, (base, model, inputs, num_ctx, schema, timeout, image, ctx.call), ctx.call, "llm")
