"""One model call through the host: the llm.chat request, answered by dev.dock.llm. See protocol/PROTOCOL.md.

    answer = llm.chat(ctx, system, text, num_ctx=8192)   # {content, done_reason, prompt_tokens, answer_tokens}
"""

from .cancel import Cancelled, Failure
from .rpc import Context, HostError

CANCELLED = -32800


def chat(ctx: Context, system: str, text: str, *, model: str | None = None, num_ctx: int | None = None,
         format: dict | None = None, timeout: int | None = None) -> dict:
    """Asks the model once. Raises Cancelled on a cancel (or the host going away), Failure(message) on any error."""
    params: dict = {"system": system, "text": text}
    for name, value in (("model", model), ("num_ctx", num_ctx), ("format", format), ("timeout", timeout)):
        if value is not None:
            params[name] = value
    try:
        answer = ctx.ask("llm.chat", params)
    except HostError as e:
        if e.host_code == CANCELLED:
            raise Cancelled from None
        raise Failure(str(e)) from None
    if answer.get("eof"):
        raise Cancelled
    return answer
