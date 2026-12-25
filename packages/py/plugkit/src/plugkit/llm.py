"""One model call through the host: the llm.chat request, answered by dev.dock.llm. See protocol/PROTOCOL.md.

    answer = llm.chat(ctx, system, text, num_ctx=8192)   # {content, done_reason, prompt_tokens, answer_tokens}
    answer = llm.chat(ctx, system, text, image=jpeg, model="qwen2.5vl:7b")   # about a picture
"""

import base64

from .cancel import Cancelled, Failure
from .rpc import Context, HostError

CANCELLED = -32800


class TooOld(Failure):
    """The image did not reach the model: a host from before images drops it, and the answer says nothing of it."""


def chat(ctx: Context, system: str, text: str, *, model: str | None = None, num_ctx: int | None = None,
         format: dict | None = None, timeout: int | None = None, image: bytes | None = None) -> dict:
    """Asks the model once, about `image` (a JPEG, PNG or WEBP of at most 2 MB) when given. Raises Cancelled on a cancel
    (or the host going away), Failure(message) on any error, and TooOld when the image was not passed on."""
    params: dict = {"system": system, "text": text}
    for name, value in (("model", model), ("num_ctx", num_ctx), ("format", format), ("timeout", timeout)):
        if value is not None:
            params[name] = value
    if image is not None:
        params["image"] = base64.b64encode(image).decode("ascii")
    try:
        answer = ctx.ask("llm.chat", params)
    except HostError as e:
        if e.host_code == CANCELLED:
            raise Cancelled from None
        raise Failure(str(e)) from None
    if answer.get("eof"):
        raise Cancelled
    if image is not None and answer.get("image") is not True:
        raise TooOld("this dock is too old to send images to the model: update dock")
    return answer
