"""One image to one answer of the vision model: when to ask again, and when to give up on the image or on the run."""

from plugkit import llm
from plugkit.cancel import Failure
from text import entry, prompt
from work.child import NotDone

NO_USE = "the model gave no usable description"
# What the llm plugin says of an answer it can't use. A test looks for these, and for the next ones, where they are sent.
ASK_AGAIN = ("the model's answer was cut off", "the model sent an empty answer", "the model's answer is not valid JSON")
# Parts of what is said when no image can be described: the model or the way to it is missing, or of the wrong kind.
SETUP = ("cannot reach the ", " is not installed", " is too old for images", " did not start", " can't see images",
         " answered 404", " is not a valid http URL")
MOST_FAILURES = 5  # in a row: one odd image must not end a run of hours, nor a model that hangs go on for days


class Unusable(Failure):
    """The model can't be used, so the other images would fail in the same way."""


class Stuck(Unusable):
    """The model failed on too many images in a row. `reason` is what became of the last one."""

    def __init__(self, reason):
        super().__init__(f"{reason} ({MOST_FAILURES} images in a row)")
        self.reason = reason


class Model:
    """The model of one run. It counts the images in a row that it failed on."""

    def __init__(self, ctx, name):
        self.ctx, self.name = ctx, name
        self.failures = 0  # in a row; an image taken from memory ends the row too

    def _once(self, jpeg):
        """The Entry, or None if the answer is of no use. Raises Failure."""
        try:
            answer = llm.chat(self.ctx, prompt.SYSTEM, prompt.TEXT, model=self.name, num_ctx=prompt.NUM_CTX,
                              format=prompt.SCHEMA, timeout=prompt.TIMEOUT, image=jpeg)
        except Failure as e:
            if str(e) in ASK_AGAIN:
                return None
            raise
        return entry.parse(answer.get("content"))

    def ask(self, jpeg, failed_before=False):
        """The Entry for one image. Raises NotDone, Unusable or Cancelled. An image that the model failed on in an earlier
        run doesn't count for the row: five of them side by side would end every run at the same place."""
        try:
            found = self._once(jpeg) or self._once(jpeg)
        except llm.TooOld as e:
            raise Unusable(str(e)) from None
        except Failure as e:
            reason = str(e)
            if any(words in reason for words in SETUP):
                raise Unusable(reason) from None
        else:
            if found:
                self.failures = 0
                return found
            reason = NO_USE
        self.failures += not failed_before
        if self.failures == MOST_FAILURES:
            raise Stuck(reason)
        raise NotDone(reason)
