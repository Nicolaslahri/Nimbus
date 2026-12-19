# End-of-speech detection for always-on listening (used by voice/listen.py, kept free of any model so tests can run it).
#
# Frame in, events out. A frame is 20 ms of 16 kHz s16le audio. The detector is loudness based (a noise floor that
# follows the room) like before, but the wait after the last word is no longer one fixed 1.1 s:
#
#   * After PROBE_MS of quiet it asks the caller for a quick "probe" transcript of what was said so far.
#   * The caller reports the text back with hint(). If it is one of a few unmistakable one-shot commands
#     ("pause", "next song"), the utterance ends after SAFE_MS (450). If it reads like a finished sentence (ends in . ? !), it
#     ends after DONE_MS (one short
#     sentence only, up to 10 words). Anything else (cut off mid-sentence, "and", "uh") keeps the full QUIET_MS wait.
#   * If speech starts again before the end, the probe is simply dropped. If not, the probe text is the answer, so
#     the full transcription after the end is skipped (the decode ran while the user was still in the silence).
#
# Tuning, all optional (milliseconds): NIMBUS_ENDPOINT_MS (full wait, 1100), NIMBUS_ENDPOINT_DONE_MS (after a
# finished sentence, 800), NIMBUS_SAFE_MS (450), NIMBUS_PROBE_MS (when to
# probe, 300; 0 turns probes and the shortcuts off).
import os, re, threading
import numpy as np

RATE = 16000
FRAME = RATE // 50  # 20 ms of samples


def _ms(name, default):
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


class Tuning:
    def __init__(self):
        self.quiet = _ms("NIMBUS_ENDPOINT_MS", 1100) // 20
        self.done = min(self.quiet, _ms("NIMBUS_ENDPOINT_DONE_MS", 800) // 20)
        self.probe = _ms("NIMBUS_PROBE_MS", 300) // 20  # 0: off
        self.onset = 4            # frames of voice before an utterance starts (80 ms)
        self.preroll = 15         # frames kept from before it started (300 ms)
        self.max_bytes = RATE * 2 * 12  # an utterance is cut after 12 s
        self.safe = max(self.probe, _ms("NIMBUS_SAFE_MS", 450) // 20)  # wait after a one-shot command
        if self.probe:
            self.probe = max(self.probe, 5)  # never probe inside a normal breath


# One-shot commands that are complete on their own and never the start of a longer sentence worth waiting for.
# Closed list on purpose; tests/test_voice_endpoint.py checks each one is really an instant command in nimbusd.
# Bare "play", "next", "skip", "resume" are left out: people pause after them ("play ... some lo-fi").
SAFE_PHRASES = (
    "pause", "pause music", "pause the music", "pause the video", "resume music", "next song", "next track",
    "skip song", "previous song", "previous track", "mute", "unmute", "stop",
)
_SAFE = {p for p in SAFE_PHRASES}
_UNFINISHED_TAIL = re.compile(r"(?:\b(?:and|then|to|the|a|an|my|of|in|on|at|for|with|but|or|so|uh|um|erm|like|open|play|set|go|put)\W*|[,;:…-]|\.\.\.)$", re.I)


DONE_WORDS = 10


def norm(text):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower())).strip()


def classify(text):
    """'safe' (end now), 'done' (read as a finished sentence), or 'open' (may continue)."""
    t = text.strip()
    if not t:
        return "open"
    n = norm(t)
    n = re.sub(r"^(?:hey |ok |okay )?nimbus ", "", n)
    if n in _SAFE:
        return "safe"
    # A short single sentence. Longer text or several sentences may well be followed by more after a breath (people
    # pause about a second between sentences), so those keep the full wait and are never split.
    if (t[-1:] in ".!?" and not _UNFINISHED_TAIL.search(t) and 2 <= len(norm(t).split()) <= DONE_WORDS
            and not re.search(r"[.!?]\s+\S", t)):
        return "done"
    return "open"


class Endpointer:
    """feed(bytes) -> list of events:
         ("start", None)               an utterance began (the 300 ms before it are kept)
         ("level", 0..1)               loudness, about every 50 ms while speaking
         ("probe", (token, audio))     asked: transcribe `audio` (float32) quickly and call hint(token, text)
         ("end", info)                 info = {"audio": float32, "secs", "reason": silence|max|early, "token": id of a
                                       probe that covered all the speech (or None)}
    """

    def __init__(self, tuning=None):
        self.t = tuning or Tuning()
        self.floor = 0.004
        self.pre = []
        self.seg = bytearray()
        self.voiced = 0
        self.quiet = 0
        self.talking = False
        self.limit = self.t.quiet
        self.token = 0
        self.probed = None       # token of the probe sent in this silence, until speech resumes
        self.hinted = None       # (token, kind) once the caller answered
        self.carry = b""
        self.lock = threading.Lock()  # hint() comes from the probe's thread

    def reset(self):
        with self.lock:
            self._reset()

    def _reset(self):
        self.pre, self.seg = [], bytearray()
        self.voiced = self.quiet = 0
        self.talking = False
        self.limit = self.t.quiet
        self.probed = self.hinted = None
        self.carry = b""

    def hint(self, token, text):
        """The caller's probe transcript arrived (any thread). Shortens the wait when the text allows it."""
        kind = classify(text)
        with self.lock:
            if token != self.probed or not self.talking:
                return
            self.hinted = (token, kind)
            if kind == "safe":
                self.limit = self.t.safe
            elif kind == "done":
                self.limit = max(self.t.probe, self.t.done)

    def feed(self, data):
        ev = []
        with self.lock:
            data = self.carry + data
            n = len(data) // (FRAME * 2) * (FRAME * 2)
            self.carry = data[n:]
            for i in range(0, n, FRAME * 2):
                self._frame(data[i:i + FRAME * 2], ev)
        return ev

    def _frame(self, data, ev):
        t = self.t
        a = np.frombuffer(data, np.int16).astype(np.float32) / 32768
        rms = float(np.sqrt(np.mean(a * a))) if a.size else 0.0
        loud = rms > max(self.floor * 2.8, 0.012)
        # The floor follows the room: quickly down, and slowly up even while "loud", so steady background sound
        # (music from speakers, a fan) stops counting as speech within a few seconds and a voice on top still does.
        if rms < self.floor:
            self.floor = self.floor * 0.9 + rms * 0.1
        else:
            self.floor = self.floor * (0.9985 if loud else 0.995) + rms * (0.0015 if loud else 0.005)
        if not self.talking:
            self.pre.append(data)
            self.pre = self.pre[-t.preroll:]
            self.voiced = self.voiced + 1 if loud else 0
            if self.voiced >= t.onset:
                self.talking, self.quiet = True, 0
                self.seg = bytearray(b"".join(self.pre))
                self.limit = t.quiet
                self.probed = self.hinted = None
                ev.append(("start", None))
            return
        self.seg.extend(data)
        if len(self.seg) % (RATE // 10 * 2) < len(data):  # every ~50 ms of audio, not every 20 ms frame
            ev.append(("level", round(min(1.0, rms * 6), 3)))
        if loud:
            if self.quiet:
                self.limit = t.quiet
            self.quiet = 0
            self.probed = self.hinted = None  # speech went on: any probe no longer covers it
        else:
            self.quiet += 1
            if t.probe and self.quiet == t.probe and self.probed is None:
                self.token += 1
                self.probed = self.token
                ev.append(("probe", (self.token, self._audio())))
        if len(self.seg) > t.max_bytes:
            self._end(ev, "max")
        elif self.quiet >= self.limit:
            self._end(ev, "silence")

    def _audio(self):
        return np.frombuffer(bytes(self.seg), np.int16).astype(np.float32) / 32768

    def _end(self, ev, reason):
        audio = self._audio()
        if reason == "silence" and self.limit < self.t.quiet:
            reason = "early"  # a probe said the sentence was finished
        info = {"audio": audio, "secs": audio.size / RATE, "reason": reason, "token": self.probed}
        self.pre, self.seg = [], bytearray()
        self.voiced = self.quiet = 0
        self.talking = False
        self.limit = self.t.quiet
        self.probed = self.hinted = None
        ev.append(("end", info))
