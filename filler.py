"""Filler noise: "Huh", "Mmm", "Alright", "okay" and other throat-clearing the open mic picks up.

Right after Nimbus finishes something, the daemon treats speech as a follow-up for 25 seconds. A filler sound inside
that window used to become a command: it got a spoken "What would you like me to do?", cost a model call, and replaced
the task that was still running. A filler is never a request, so the listener side drops it before any of that.

Only whole utterances made of nothing but filler words count ("uh okay alright"). A real request that contains one
("okay open youtube") is not a filler, and neither are the words that mean something on their own: yes, no, stop, wait,
please, go. Those keep their normal handling (review pause, follow-up questions, stop words).
"""
import re

_WORDS = frozenset("""
all huh hm hmm hmmm hmmmm mm mmm mmmm mhm mmhm mmhmm uh uhh uhm um umm er err erm ah aha ahh oh ooh oooh eh ehh ha haha hah
wow whoa ow oops okay ok okey alright aight right so well like anyway anyways
yeah yep yup yea sure fine cool nice great good kay k thanks thank you bye
""".split())
# words that carry meaning for the review pause, yes/no questions and stop handling: never swallowed as filler
_MEANINGFUL = frozenset("yes no nope stop wait cancel please go continue".split())
MAX_WORDS = 4


def is_filler(text: str) -> bool:
    """True when `text` is only filler words (and at most MAX_WORDS of them): not something to act on."""
    words = re.findall(r"[a-z]+", str(text).lower().replace("'", ""))
    if not words or len(words) > MAX_WORDS:
        return False
    if any(w in _MEANINGFUL for w in words):
        return False
    if "nimbus" in words:   # the wake word is never filler
        return False
    return all(w in _WORDS for w in words)
