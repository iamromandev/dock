"""One image to one answer: when the model is asked again, and when a run has to stop."""

import json
from pathlib import Path

import plugkit.net
import pytest
from plugkit.cancel import Cancelled
from plugkit.rpc import HostError

from text import prompt
from text.entry import Entry
from work import ask
from work.child import NotDone

BROKER = Path(__file__).resolve().parents[3] / "packages" / "py" / "hostkit" / "src" / "hostkit" / "broker.py"
LLM = Path(__file__).resolve().parents[2] / "llm" / "src"
DRUM = {"description": "A red drum on a floor.", "keywords": ["drum", "red", "music"], "text": ""}
ENTRY = Entry("A red drum on a floor.", ("drum", "red", "music"), "")
FOUR = ["NotDone"] * 4
GOOD = {"content": json.dumps(DRUM), "image": True}
BAD = {"content": json.dumps({**DRUM, "description": ""}), "image": True}
OFF = HostError("cannot reach the Ollama server", -32000)
ODD = HostError("Ollama at http://x answered HTTP 500: model runner failed", -32000)
LATE = HostError("timed out after 180 s waiting for the Ollama server", -32000)


class Host:
    """The ctx of a command whose host gives these answers, one after the other."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def ask(self, method, params):
        self.calls.append((method, params))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def outcomes(*answers):
    """What becomes of the images of a run, until the answers are used up or the run stops."""
    host = Host(*answers)
    model, found = ask.Model(host, "other"), []
    while host.answers:
        try:
            found.append(model.ask(b"jpeg"))
        except (NotDone, ask.Unusable) as e:
            found.append(type(e).__name__)
            if isinstance(e, ask.Unusable):
                break
    return found, len(host.calls)


def test_the_call_holds_the_image_the_prompt_and_the_model():  # AC13
    # Catches a call without the model's name, which would go to the text model.
    host = Host(GOOD)
    assert ask.Model(host, "other").ask(b"jpeg") == ENTRY
    [(method, params)] = host.calls
    assert method == "llm.chat"
    assert params == {"system": prompt.SYSTEM, "text": prompt.TEXT, "format": prompt.SCHEMA, "model": "other",
                      "num_ctx": 4096, "timeout": 180, "image": "anBlZw=="}


def test_an_answer_of_no_use_is_asked_for_once_more(subtests):  # AC9
    # Catches a third call, a second answer that is thrown away, and an odd answer that stops the run.
    for bad in (BAD, *(HostError(phrase, -32000) for phrase in ask.ASK_AGAIN)):
        with subtests.test(str(bad)):
            assert outcomes(bad, GOOD) == ([ENTRY], 2)
            host = Host(bad, bad)
            with pytest.raises(NotDone, match=r"^the model gave no usable description$"):
                ask.Model(host, "m").ask(b"jpeg")
            assert len(host.calls) == 2


def test_what_ends_the_run_and_what_only_the_image(subtests):  # AC5, AC6
    # Catches a run of hours that ends at one odd image, and one that repeats "Ollama is off" for each of 2,000.
    for name, answers, expected in (
            ("no model", [OFF, GOOD], (["Unusable"], 1)),
            ("no model any more", [GOOD, OFF, GOOD], ([ENTRY, "Unusable"], 2)),
            ("the first image is odd", [ODD, GOOD], (["NotDone", ENTRY], 2)),
            ("odd ones, but never five in a row", [*[ODD] * 4, GOOD, *[LATE] * 4], ([*FOUR, ENTRY, *FOUR], 9)),
            ("five errors in a row", [GOOD, *[ODD] * 5, GOOD], ([ENTRY, *FOUR, "Stuck"], 6)),
            ("a model that hangs", [*[LATE] * 5, GOOD], ([*FOUR, "Stuck"], 5)),
            ("answers of no use", [*[BAD] * 10, GOOD], ([*FOUR, "Stuck"], 10)),
            ("no second try", [LATE, GOOD], (["NotDone", ENTRY], 2)),
            ("a dock that drops the image", [GOOD, {"content": GOOD["content"]}, GOOD], ([ENTRY, "Unusable"], 2))):
        with subtests.test(name):
            assert outcomes(*answers) == expected


def test_a_cancel_is_no_failure_of_the_image():  # AC22
    for answer in (HostError("cancelled", -32800), {"eof": True}):
        with pytest.raises(Cancelled):
            ask.Model(Host(answer), "m").ask(b"jpeg")


def test_a_run_that_ends_after_five_says_why():
    model = ask.Model(Host(*[LATE] * 5), "m")
    for _ in range(4):
        with pytest.raises(NotDone):
            model.ask(b"jpeg")
    with pytest.raises(ask.Unusable, match=r"^timed out after 180 s .*5 images in a row"):
        model.ask(b"jpeg")


def test_the_messages_compared_are_the_ones_that_are_sent():
    # Catches a message reworded in dock or the llm plugin: "Ollama is off" would then be told five times.
    sent = "".join(path.read_text() for path in (*LLM.rglob("*.py"), BROKER, Path(plugkit.net.__file__)))
    for phrase in (*(f'"{phrase}"' for phrase in ask.ASK_AGAIN), *ask.SETUP):
        assert phrase in sent, phrase
