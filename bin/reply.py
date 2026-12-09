"""The result of one assistant turn: what to say, whether it worked, and whether to say anything at all.

Before this, a turn returned a bare `(text, ok)` and "say nothing" was the magic string NO_REPLY that every caller had
to remember to check. Now the harness decides once and callers read `.silent`.
"""
from dataclasses import dataclass


def looks_silent(text):
    """The model replies exactly NO_REPLY (it may wrap it in quotes, backticks or brackets) when nothing should be sent."""
    return (text or "").strip().strip("`*[]() .").upper() == "NO_REPLY"


@dataclass(frozen=True)
class Reply:
    text: str            # what to send (for a failure, a short note about what went wrong)
    ok: bool = True      # False = the turn did not finish: timed out, out of steps, or an error
    silent: bool = False  # True = send nothing

    @classmethod
    def of(cls, text, ok=True):
        """A model's final text. It may be NO_REPLY, which means silent."""
        return cls(text, ok, silent=looks_silent(text))

    @classmethod
    def nothing(cls):
        """Deliberately no reply (triage said the message needs none)."""
        return cls("NO_REPLY", True, True)

    @classmethod
    def failure(cls, text):
        return cls(text, False, False)
