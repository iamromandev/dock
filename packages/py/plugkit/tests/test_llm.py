"""plugkit.llm.chat: one llm.chat request to the host, its answers turned into results and exceptions."""

import base64
import threading

import pytest

from plugkit import llm, rpc
from plugkit.cancel import Call, Cancelled, Failure


class FakeContext(rpc.Context):
    """A context whose host answers every ask with `answer` (a result dict) or raises it (an exception)."""

    def __init__(self, answer):
        super().__init__("/", None, None, Call())
        self.answer = answer
        self.asked = []

    def ask(self, method, params=None):
        self.asked.append((method, params))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def test_chat_sends_the_given_params_and_returns_the_result():
    # bug: options left as None are sent (the host would reject them) or format is sent as a string
    answer = {"content": "hi", "done_reason": "stop", "prompt_tokens": 3, "answer_tokens": 1}
    ctx = FakeContext(answer)
    assert llm.chat(ctx, "be brief", "hello", num_ctx=4096, format={"type": "object"}) == answer
    assert ctx.asked == [("llm.chat", {"system": "be brief", "text": "hello", "num_ctx": 4096,
                                       "format": {"type": "object"}})]


@pytest.mark.parametrize(("answer", "raised", "message"), [
    (rpc.HostError("cancelled", -32800), Cancelled, None),
    ({"eof": True}, Cancelled, None),
    (rpc.HostError("the model's answer was cut off", -32000), Failure, "the model's answer was cut off"),
    (rpc.HostError("dev.dock.llm is not installed", -32601), Failure, "dev.dock.llm is not installed"),
])
def test_chat_turns_each_host_answer_into_its_exception(answer, raised, message):
    # bug: a cancel becomes a Failure (exit 1, not 130), or a Failure keeps a code and becomes a JSON-RPC error
    with pytest.raises(raised) as caught:
        llm.chat(FakeContext(answer), "s", "t")
    if message is not None:
        assert str(caught.value) == message
        assert caught.value.code is None  # exit code 1 with the message logged, not a JSON-RPC error


def test_ask_raises_a_host_error_that_keeps_the_code(monkeypatch):
    # bug: ask drops the host's error code, so a cancel answer can not be told from a model failure
    sent = []

    def send(msg):
        sent.append(msg)
        with rpc.state_lock:
            box = rpc.replies[msg["id"]]
        box.put({"id": msg["id"], "error": {"code": -32800, "message": "cancelled"}})

    monkeypatch.setattr(rpc, "send", send)
    result = {}

    def go():
        try:
            rpc.ask("llm.chat", {})
        except rpc.HostError as e:
            result["error"] = e

    worker = threading.Thread(target=go)
    worker.start()
    worker.join(5)
    error = result["error"]
    assert (error.host_code, str(error), error.code) == (-32800, "cancelled", None)
    assert isinstance(error, Failure)


def test_an_image_goes_as_base64_and_the_confirmed_answer_is_returned():
    # bug: the bytes are sent raw (not JSON), or in URL-safe or wrapped base64 the host refuses
    answer = {"content": "a dog", "image": True}
    ctx = FakeContext(answer)
    data = bytes(range(256))
    assert llm.chat(ctx, "s", "t", image=data) == answer
    assert ctx.asked == [("llm.chat", {"system": "s", "text": "t", "image": base64.b64encode(data).decode()})]


def test_an_answer_that_does_not_confirm_the_image_raises_too_old():
    # bug: an old dock drops the image and the made-up description is taken as real
    with pytest.raises(llm.TooOld) as caught:
        llm.chat(FakeContext({"content": "a dog"}), "s", "t", image=b"x")
    assert str(caught.value) == "this dock is too old to send images to the model: update dock"
    assert isinstance(caught.value, Failure) and caught.value.code is None
