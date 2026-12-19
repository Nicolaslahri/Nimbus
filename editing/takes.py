"""Takes: find lines said more than once (retakes), score every delivery, keep the best, drop the rest.

How it works
  1. The dialogue clips on the timeline are transcribed (video.transcribe: local faster-whisper, cached per file),
     and the words are mapped from file time to timeline time (in/out points and speed respected).
  2. Words become sentences (a pause or end punctuation ends one; a line that restarts inside itself is split).
  3. Sentences that say the same thing are grouped: a retake, or a false start that is the beginning of a later take.
  4. Each delivery is scored 0-100: completeness (40), fluency without fillers (15), hesitations and stumbles (25),
     speech pace (10), finishing the line (10). Ties go to the later take, as editors usually keep the last one.
  5. The losing deliveries become time ranges (cut in the middle of the pauses beside them). Applying them runs on a
     DUPLICATE sequence after a yes from the user; the original is never touched.

Everything that decides something is a plain function (build_sentences, group_sentences, score_take, choose,
plan_ranges) tested without Premiere. Premiere work is two ExtendScript functions in host/nimbus/takes.jsx.
"""
from __future__ import annotations

import difflib
import json
import re

from .core import Context, NeedsApproval, SkillError, command, tool

# ---- tunables
SPLIT_GAP = 0.8          # a pause this long ends a sentence
PAUSE_MINOR, PAUSE_MAJOR = 0.4, 0.7   # pauses inside a sentence that count as hesitation
MARGIN = 0.4             # silence kept beside a kept take when a neighbour is removed (at most)
MIN_RANGE_FRAMES = 2
BIG_SHARE = 0.4          # removing this much of the timeline is called out in the approval
SENSITIVITY = {"loose": (0.62, 4), "normal": (0.72, 4), "strict": (0.85, 5)}   # (similarity, min words)
FILLERS = {"um", "uh", "er", "erm", "ah", "hmm", "mm", "uhm", "umm", "uhh", "eh", "mhm"}
FILLER_PAIRS = {("you", "know"), ("i", "mean"), ("sort", "of"), ("kind", "of")}
WPS_LOW, WPS_HIGH = 2.0, 3.6   # comfortable speech: about 120 to 215 words a minute
NOT_SPEECH = re.compile(r"\b(music|sfx|fx|effects?|ambien\w*|atmos\w*|foley|score|sound ?design|bgm|stinger|room ?tone)s?\b", re.I)
WEIGHTS = {"complete": 40, "fluency": 15, "hesitation": 25, "pace": 10, "finish": 10}


# ================================================================ small helpers

def fmt_t(t: float) -> str:
    """75.3 -> '1:15.3'; 5.25 -> '0:05.3'."""
    t = max(0.0, float(t))
    m, s = divmod(t, 60)
    if s >= 59.95:
        m, s = m + 1, 0.0
    return f"{int(m)}:{s:04.1f}"


def tok(w) -> str:
    """One word, lower-case, letters and apostrophes only (Whisper's punctuation and hyphens dropped)."""
    return re.sub(r"[^\w']", "", str(w.get("w", w) if isinstance(w, dict) else w).lower().replace("’", "'"))


def is_filler(t: str) -> bool:
    return t in FILLERS


def content(words: list[dict]) -> list[str]:
    """The words that carry the meaning: no fillers, no empty tokens."""
    return [t for t in (tok(w) for w in words) if t and not is_filler(t)]


def clip_speed(c: dict) -> float:
    return abs(float(c.get("speed") or 1.0)) or 1.0


def to_timeline(words: list[dict], clip: dict) -> list[dict]:
    """Transcript words [{w,s,e}] in file time -> words inside this clip's in/out, in timeline time."""
    a, b = float(clip.get("inPoint") or 0), float(clip.get("outPoint") or 0)
    sp, start = clip_speed(clip), float(clip["start"])
    out = []
    for w in words:
        mid = (float(w["s"]) + float(w["e"])) / 2
        if mid < a or mid > b:
            continue
        s = start + (max(float(w["s"]), a) - a) / sp
        e = start + (min(float(w["e"]), b) - a) / sp
        out.append({"w": str(w["w"]).strip(), "s": round(s, 3), "e": round(max(e, s), 3)})
    return out


# ================================================================ sentences

def split_restarts(words: list[dict]) -> list[list[dict]]:
    """Cut a run of words where the speaker starts the same line again without a pause: 'so today we so today we...'."""
    idx = [i for i, w in enumerate(words) if tok(w) and not is_filler(tok(w))]
    if len(idx) < 6:
        return [words]
    head = [tok(words[i]) for i in idx[:3]]
    for k in range(3, len(idx) - 2):
        if [tok(words[i]) for i in idx[k:k + 3]] == head:
            cut = idx[k]
            while cut > 0 and is_filler(tok(words[cut - 1])) and cut - 1 > idx[k - 1]:
                cut -= 1
            return [words[:cut]] + split_restarts(words[cut:])
    return [words]


def build_sentences(words: list[dict], clip_index: int = 0) -> list[dict]:
    """Timeline-time words of one clip -> sentences {clip, first, last, words, tokens, start, end, text}.
    first/last index into the clip's word list."""
    runs, cur = [], []
    for i, w in enumerate(words):
        if cur and (w["s"] - words[cur[-1]]["e"] >= SPLIT_GAP or re.search(r"[.?!][\"')\]]*$", words[cur[-1]]["w"])):
            runs.append(cur)
            cur = []
        cur.append(i)
    if cur:
        runs.append(cur)
    out = []
    for run in runs:
        ws = [words[i] for i in run]
        pos = 0
        for part in split_restarts(ws):
            ids = run[pos:pos + len(part)]
            pos += len(part)
            toks = content(part)
            if not toks:
                continue
            out.append({"clip": clip_index, "first": ids[0], "last": ids[-1], "words": part, "tokens": toks,
                        "start": part[0]["s"], "end": part[-1]["e"], "text": " ".join(w["w"] for w in part)})
    return out


# ================================================================ grouping

def related(a: list[str], b: list[str], min_sim: float = 0.72, min_words: int = 4) -> bool:
    """Do two token lists say the same thing? Same line again, or the shorter is a cut-off start of the longer."""
    if len(a) > len(b):
        a, b = b, a
    if len(a) < 3:
        return False
    if len(a) >= min_words and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= min_sim:
        return True
    if len(b) < min_words:
        return False
    start_ok = difflib.SequenceMatcher(None, a[:3], b[:3], autojunk=False).ratio() >= 0.66
    return start_ok and difflib.SequenceMatcher(None, a, b[:len(a)], autojunk=False).ratio() >= max(0.9, min_sim)


def group_sentences(sents: list[dict], min_sim: float = 0.72, min_words: int = 4) -> list[list[dict]]:
    """Groups (2 or more) of sentences that are takes of the same line, each ordered by timeline start."""
    n = len(sents)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        for j in range(i + 1, n):
            if related(sents[i]["tokens"], sents[j]["tokens"], min_sim, min_words):
                parent[find(j)] = find(i)
    buckets: dict[int, list[dict]] = {}
    for i, s in enumerate(sents):
        buckets.setdefault(find(i), []).append(s)
    groups = [sorted(g, key=lambda s: s["start"]) for g in buckets.values() if len(g) > 1]
    return sorted(groups, key=lambda g: g[0]["start"])


# ================================================================ scoring

def completeness(tokens: list[str], reference: list[str]) -> float:
    """Share of the reference line (the fullest take) that this take actually says, in order."""
    if not reference:
        return 1.0
    sm = difflib.SequenceMatcher(None, reference, tokens, autojunk=False)
    return min(1.0, sum(b.size for b in sm.get_matching_blocks()) / len(reference))


def delivery_stats(words: list[dict]) -> dict:
    """Numbers about how a take was spoken: fillers, stumbles, pauses, pace, whether it ended like a sentence."""
    toks = [tok(w) for w in words]
    fillers = [t for t in toks if is_filler(t)]
    fillers += [" ".join(p) for p in zip(toks, toks[1:]) if p in FILLER_PAIRS]
    stumbles = sum(1 for a, b in zip(toks, toks[1:]) if a and a == b and not is_filler(a))
    stumbles += sum(1 for w in words if re.search(r"(?:-|…|\.\.\.)$", str(w["w"]).strip()) and len(tok(w)) > 0)
    minor = major = 0
    longest = 0.0
    for a, b in zip(words, words[1:]):
        gap = b["s"] - a["e"]
        longest = max(longest, gap)
        if gap > PAUSE_MAJOR:
            major += 1
        elif gap > PAUSE_MINOR:
            minor += 1
    span = max(0.001, words[-1]["e"] - words[0]["s"]) if words else 0.001
    n = len([t for t in toks if t])
    return {"words": n, "span": round(span, 2), "wps": round(n / span, 2) if n > 1 else 0.0, "fillers": fillers,
            "stumbles": stumbles, "minor_pauses": minor, "major_pauses": major, "longest_pause": round(longest, 2),
            "finished": bool(words) and bool(re.search(r"[.?!][\"')\]]*$", str(words[-1]["w"]).strip()))}


def pace_score(wps: float) -> float:
    if wps <= 0:
        return 0.5
    if wps < WPS_LOW:
        return max(0.0, 1 - (WPS_LOW - wps) / 1.2)
    if wps > WPS_HIGH:
        return max(0.0, 1 - (wps - WPS_HIGH) / 1.5)
    return 1.0


def score_take(stats: dict, comp: float) -> tuple[float, dict]:
    """0-100 and the five parts (each 0..1) that made it."""
    parts = {
        "complete": comp,
        "fluency": max(0.0, 1 - 0.25 * len(stats["fillers"])),
        "hesitation": max(0.0, 1 - 0.3 * stats["stumbles"] - 0.35 * stats["major_pauses"] - 0.15 * stats["minor_pauses"]),
        "pace": pace_score(stats["wps"]),
        "finish": 1.0 if stats["finished"] else 0.4,
    }
    return round(sum(WEIGHTS[k] * v for k, v in parts.items()), 1), parts


def weaknesses(stats: dict, parts: dict) -> list[str]:
    """Plain reasons a take lost points (empty when it is clean)."""
    why = []
    if parts["complete"] < 0.9:
        why.append(f"only {round(parts['complete'] * 100)}% of the line")
    if stats["fillers"]:
        why.append(f"{len(stats['fillers'])} filler{'s' if len(stats['fillers']) > 1 else ''} ({', '.join(sorted(set(stats['fillers'])))})")
    if stats["stumbles"]:
        why.append(f"{stats['stumbles']} stumble{'s' if stats['stumbles'] > 1 else ''}")
    if stats["major_pauses"]:
        why.append(f"{stats['major_pauses']} long pause{'s' if stats['major_pauses'] > 1 else ''} (longest {stats['longest_pause']:.1f} s)")
    elif stats["minor_pauses"]:
        why.append(f"{stats['minor_pauses']} hesitation{'s' if stats['minor_pauses'] > 1 else ''}")
    if stats["wps"] and stats["wps"] < WPS_LOW:
        why.append("slow delivery")
    elif stats["wps"] > WPS_HIGH:
        why.append("rushed delivery")
    if not stats["finished"]:
        why.append("does not finish the sentence")
    return why


def score_group(group: list[dict]) -> list[dict]:
    """Score every take of one line. Returns takes {sent, score, parts, stats, why, n, of}."""
    ref = max((s["tokens"] for s in group), key=len)
    takes = []
    for s in group:
        stats = delivery_stats(s["words"])
        comp = completeness(s["tokens"], ref)
        score, parts = score_take(stats, comp)
        takes.append({"sent": s, "score": score, "parts": parts, "stats": stats, "why": weaknesses(stats, parts)})
    for i, t in enumerate(takes):
        t["n"], t["of"] = i + 1, len(takes)
    return takes


def choose(takes: list[dict], keep: str = "best") -> int:
    """Index of the take to keep: best score (later wins ties), or simply the last / first."""
    if keep == "last":
        return len(takes) - 1
    if keep == "first":
        return 0
    return max(range(len(takes)), key=lambda i: (takes[i]["score"], i))


# ================================================================ ranges

def plan_ranges(clips: list[dict], losers: list[dict], fps: float = 30.0) -> list[tuple[float, float]]:
    """Time ranges (timeline seconds) to remove for the losing sentences.

    clips: [{start, end, words}] (words in timeline time). losers: sentences (clip, first, last).
    Each range is cut in the pauses beside the take (keeping up to MARGIN of silence for the neighbour), so no
    word is clipped. Losers with no kept word between them become one range; touching ranges merge."""
    per_clip: dict[int, list[tuple[float, float]]] = {}
    for s in losers:
        c = clips[s["clip"]]
        ws = c["words"]
        a, b = ws[s["first"]]["s"], ws[s["last"]]["e"]
        if s["first"] == 0:
            left = c["start"]
        else:       # keep up to MARGIN of silence after the word before; the rest of the pause goes
            prev = ws[s["first"] - 1]["e"]
            left = prev + min(max(0.0, a - prev) / 2, MARGIN)
        if s["last"] == len(ws) - 1:
            right = c["end"]
        else:
            nxt = ws[s["last"] + 1]["s"]
            right = nxt - min(max(0.0, nxt - b) / 2, MARGIN)
        left, right = max(c["start"], min(left, a)), min(c["end"], max(right, b))
        per_clip.setdefault(s["clip"], []).append((left, right))
    merged: list[tuple[float, float]] = []
    for ci, rs in per_clip.items():
        lose = {i for s in losers if s["clip"] == ci for i in range(s["first"], s["last"] + 1)}
        kept_mid = [(w["s"] + w["e"]) / 2 for i, w in enumerate(clips[ci]["words"]) if i not in lose]
        rs.sort()
        cur = list(rs[0])
        for a, b in rs[1:]:
            if not any(cur[1] <= m <= a for m in kept_mid) or a <= cur[1] + 1e-6:
                cur[1] = max(cur[1], b)
            else:
                merged.append(tuple(cur))
                cur = [a, b]
        merged.append(tuple(cur))
    merged.sort()
    out: list[list[float]] = []
    for a, b in merged:
        a, b = round(round(a * fps) / fps, 4), round(round(b * fps) / fps, 4)    # on the frame grid
        if out and a <= out[-1][1] + 1e-3:
            out[-1][1] = max(out[-1][1], b)
        elif b - a >= MIN_RANGE_FRAMES / fps:
            out.append([a, b])
    return [(a, b) for a, b in out]


# ================================================================ analysis (reads Premiere, transcribes)

def transcribe_words(ctx: Context, path: str) -> list[dict]:
    """Word transcript of a media file. A separate function so tests can replace it."""
    import video
    try:
        return video.transcribe(path, progress=ctx.progress, stopped=ctx.stopped)
    except video.VideoError as e:
        raise SkillError(str(e)) from e


def speech_clips(tl: dict, track: str | None = None) -> list[dict]:
    """The clips whose speech we read: an asked-for track, else unmuted audio, else video. One per source range."""
    from .core import track as parse_track
    kinds = []
    if track:
        t = parse_track(track)
        if not t:
            raise SkillError(f"{track!r} is not a track; say something like a1 or v2")
        kinds = [(t[0], t[1])]
    else:
        for kind in ("audio", "video"):
            idxs = [t["index"] for t in tl["tracks"][kind] if not t.get("muted") and any(c.get("enabled", True) and c.get("mediaPath") for c in t["clips"])]
            # music and effects tracks have no retakes (a sung chorus would look like one): leave them out unless that is everything
            speech = [i for i in idxs if not NOT_SPEECH.search(str(tl["tracks"][kind][i].get("name", "")))]
            idxs = speech or idxs
            if idxs:
                kinds = [(kind, i) for i in idxs]
                break
    out, seen = [], set()
    for kind, i in kinds:
        tracks = tl["tracks"][kind]
        if i >= len(tracks):
            raise SkillError(f"there is no {kind} track {i + 1}")
        for c in tracks[i]["clips"]:
            key = (c.get("mediaPath"), round(float(c.get("inPoint") or 0), 2), round(float(c.get("outPoint") or 0), 2), round(c["start"], 2))
            if not c.get("mediaPath") or not c.get("enabled", True) or key in seen:
                continue
            seen.add(key)
            out.append(dict(c, track=i, trackType=kind))
    out.sort(key=lambda c: c["start"])
    return out


def analyze(ctx: Context, track: str | None = None, sensitivity: str = "normal", keep: str = "best") -> dict:
    """Find and score retakes on the active sequence. Read-only. Returns {clips, groups, ranges, losers, notes}."""
    if sensitivity not in SENSITIVITY:
        raise SkillError("sensitivity is loose, normal or strict")
    if keep not in ("best", "last", "first"):
        raise SkillError("keep is best, last or first")
    sim, minw = SENSITIVITY[sensitivity]
    tl = ctx.timeline(fresh=True)
    found = speech_clips(tl, track)
    if not found:
        raise SkillError("no clips with speech on the timeline")
    clips, sents, notes = [], [], []
    for n, c in enumerate(found):
        ctx.progress(f"Listening to {c['name']} ({n + 1} of {len(found)})")
        try:
            words = to_timeline(transcribe_words(ctx, c["mediaPath"]), c)
        except SkillError as e:
            if str(e) == "stopped":
                raise
            notes.append(f"skipped {c['name']}: {e}")
            continue
        if not words:
            continue
        ci = len(clips)
        clips.append({"name": c["name"], "start": float(c["start"]), "end": float(c["end"]), "words": words})
        sents += build_sentences(words, ci)
    if not clips:
        raise SkillError("I could not hear any speech in those clips" + (f" ({notes[0]})" if notes else ""))
    groups = []
    for g in group_sentences(sents, sim, minw):
        takes = score_group(g)
        k = choose(takes, keep)
        for i, t in enumerate(takes):
            t["keep"] = i == k
        groups.append({"text": max((s["text"] for s in g), key=len), "takes": takes, "kept": k})
    losers = [t["sent"] for g in groups for t in g["takes"] if not t["keep"]]
    ranges = plan_ranges(clips, losers, ctx.fps) if losers else []
    return {"sequence": tl["name"], "length": float(tl.get("seconds") or 0), "clips": clips, "groups": groups,
            "ranges": ranges, "removed": round(sum(b - a for a, b in ranges), 2), "notes": notes, "sentences": len(sents)}


# ================================================================ report text

def quote(text: str, n: int = 60) -> str:
    t = text.strip()
    return "“" + (t if len(t) <= n else t[:n - 1].rstrip() + "…") + "”"


def describe_group(g: dict, i: int | None = None) -> str:
    keep = g["takes"][g["kept"]]
    bits = []
    for t in g["takes"]:
        if t["keep"]:
            continue
        why = "; ".join(t["why"]) or "scored lower"
        bits.append(f"{fmt_t(t['sent']['start'])} ({t['score']:.0f}: {why})")
    head = f"{i}. " if i else ""
    return (f"{head}{quote(g['text'])}: {len(g['takes'])} takes, kept take {keep['n']} at {fmt_t(keep['sent']['start'])} "
            f"(score {keep['score']:.0f}); dropped " + ", ".join(bits))


def report(a: dict, limit: int = 10) -> str:
    gs = a["groups"]
    if not gs:
        extra = f" ({'; '.join(a['notes'])})" if a["notes"] else ""
        return f"No line is said more than once in {len(a['clips'])} clip{'s' if len(a['clips']) != 1 else ''}.{extra}"
    n_drop = sum(len(g["takes"]) - 1 for g in gs)
    lines = [f"Found {len(gs)} line{'s' if len(gs) != 1 else ''} said more than once ({n_drop} weaker take{'s' if n_drop != 1 else ''}, "
             f"{a['removed']:.1f} s)."]
    lines += [describe_group(g, i + 1) for i, g in enumerate(gs[:limit])]
    if len(gs) > limit:
        lines.append(f"+{len(gs) - limit} more")
    lines += a["notes"]
    return "\n".join(lines)


# ================================================================ operations

def run_marks(ctx: Context, a: dict) -> int:
    """Marker per take on the active sequence: green = kept, red = dropped (with why). One bridge round trip."""
    steps = []
    for gi, g in enumerate(a["groups"], 1):
        for t in g["takes"]:
            keep = t["keep"]
            name = f"Best take {t['n']}/{t['of']}" if keep else f"Weaker take {t['n']}/{t['of']}"
            comment = f"Line {gi}: {quote(g['text'], 80)} score {t['score']:.0f}" + ("" if keep else ": " + ("; ".join(t["why"]) or "scored lower"))
            steps.append(("addSequenceMarker", {"paramsJson": json.dumps(
                {"time": t["sent"]["start"], "name": name, "comment": comment, "color": 0 if keep else 1})}))
    with ctx.group("Mark takes"):
        rows = ctx.batch(steps, stop_on_error=False)
        done = sum(1 for r in rows if isinstance(r, dict) and r.get("verified"))
        ctx.steps += done
    if done != len(steps):
        raise SkillError(f"marked {done} of {len(steps)} takes; Premiere refused the rest")
    return done


def op_find(ctx: Context, track=None, sensitivity="normal", mark=False) -> str:
    a = analyze(ctx, track, sensitivity)
    msg = report(a)
    if mark and a["groups"]:
        n = run_marks(ctx, a)
        msg += f"\nMarked {n} takes: green = best, red = weaker."
    return msg


def approval(a: dict, keep: str) -> NeedsApproval:
    n_drop = sum(len(g["takes"]) - 1 for g in a["groups"])
    share = a["removed"] / a["length"] if a["length"] else 0
    summary = (f"Remove {n_drop} weaker take{'s' if n_drop != 1 else ''} of {len(a['groups'])} repeated line"
               f"{'s' if len(a['groups']) != 1 else ''} ({a['removed']:.1f} s) on a COPY of {a['sequence']}, keeping the "
               f"{'best-scoring' if keep == 'best' else keep} take of each. Your original stays untouched.")
    if share >= BIG_SHARE:
        summary += f" That is {round(share * 100)}% of the sequence."
    return NeedsApproval(summary, [describe_group(g, i + 1) for i, g in enumerate(a["groups"])])


def op_keep(ctx: Context, track=None, sensitivity="normal", keep="best", name=None) -> str:
    a = analyze(ctx, track, sensitivity, keep)
    if not a["groups"]:
        return report(a)
    if not ctx.approved:
        raise approval(a, keep)
    new_name = (name or "").strip() or f"{a['sequence']} - best takes"
    before = float(ctx.timeline()["seconds"])
    with ctx.group("Keep best takes"):
        dup = ctx.change("nimbusTakesDuplicate", {"newName": new_name}, timeout=60)
        if not dup.get("verified"):
            raise SkillError("the copy was made but is not open: " + "; ".join(dup.get("problems") or ["Premiere did not switch to it"]) +
                             ". I changed nothing in your original.")
        r = ctx.change("nimbusTakesApply", {"planJson": json.dumps({"ranges": [{"start": s, "end": e} for s, e in a["ranges"]]})},
                       undo_steps=0, timeout=240)
        ctx.steps += int(r.get("undoSteps") or 0)
    if r.get("problems") and not r.get("verified"):
        raise SkillError(f"stopped on {dup['name']} after {r.get('done', 0)} of {r.get('total', len(a['ranges']))} cuts: " +
                         "; ".join(r["problems"]) + f". {a['sequence']} is untouched.")
    after = float(ctx.timeline(fresh=True)["seconds"])
    gone = before - after
    if abs(gone - a["removed"]) > max(0.1, 3 / ctx.fps):
        raise SkillError(f"{dup['name']} is {gone:.1f} s shorter but I expected {a['removed']:.1f} s; check it before using it. "
                         f"{a['sequence']} is untouched.")
    lines = [f"Kept the {'best' if keep == 'best' else keep} take of {len(a['groups'])} repeated line{'s' if len(a['groups']) != 1 else ''} "
             f"and removed {sum(len(g['takes']) - 1 for g in a['groups'])} others ({a['removed']:.1f} s) in {dup['name']}. "
             f"Original {a['sequence']} untouched."]
    lines += [describe_group(g, i + 1) for i, g in enumerate(a["groups"][:8])]
    return "\n".join(lines)


# ================================================================ commands (instant)

@command("takes_find",
         r"(?:find|show|list|check|scan)(?: me)?(?: all)?(?: the| my)? (?:retakes|re-takes|repeated takes|duplicate takes|repeated lines|multiple takes)(?: in (?:this|the) (?:timeline|sequence))?",
         r"which (?:takes|lines) (?:are|were) (?:repeated|said twice|said more than once)",
         r"(?:find|check|scan) (?:for )?(?:my )?(?:retakes|repeated takes)",
         r"(?:rank|score|compare) (?:my |the )?takes",
         examples=["find my retakes", "which lines were said more than once", "score my takes", "check for repeated takes"])
def takes_find_cmd(ctx):
    return op_find(ctx)


@command("takes_mark",
         r"mark (?:the |my )?(?:best |good |weaker |bad |repeated )?(?:takes|retakes)",
         r"(?:flag|label|tag) (?:the )?(?:best|good|repeated|weaker) takes",
         examples=["mark the best takes", "flag the repeated takes", "mark my retakes"])
def takes_mark_cmd(ctx):
    return op_find(ctx, mark=True)


@command("takes_keep_best",
         r"(?:keep|pick|choose|find|select) (?:only )?(?:the )?best takes?(?: of (?:each|every) (?:line|sentence))?",
         r"(?:remove|delete|cut|clear out|clean up|get rid of) (?:all )?(?:the |my )?(?:retakes|re-takes|bad takes|worse takes|weaker takes|extra takes|repeated takes|duplicate takes)",
         r"(?:keep|use) (?:only )?the best (?:take|delivery) (?:of|for) (?:each|every) (?:line|sentence)",
         r"(?:clean up|fix) (?:the |my )?(?:retakes|takes)",
         examples=["keep the best takes", "remove the retakes", "clean up my retakes", "get rid of the bad takes", "pick the best take of each line"])
def takes_keep_best_cmd(ctx):
    return op_keep(ctx)


@command("takes_keep_last",
         r"keep (?:only )?the last takes?(?: of (?:each|every) (?:line|sentence))?",
         r"(?:use|go with) the last takes?(?: of (?:each|every) (?:line|sentence))?",
         examples=["keep the last takes", "go with the last take of each line"])
def takes_keep_last_cmd(ctx):
    return op_keep(ctx, keep="last")


@command("takes_keep_first",
         r"keep (?:only )?the first takes?(?: of (?:each|every) (?:line|sentence))?",
         r"(?:use|go with) the first takes?(?: of (?:each|every) (?:line|sentence))?",
         examples=["keep the first takes", "go with the first take of each line"])
def takes_keep_first_cmd(ctx):
    return op_keep(ctx, keep="first")


# ================================================================ tools (the AI)

_PARAMS = {"track": "optional track holding the dialogue, like a1 or v1 (default: every unmuted audio track)",
           "sensitivity": "loose|normal|strict: how alike two lines must be to count as the same line"}


@tool("takes_find", "Find lines said more than once (retakes and false starts) across the timeline, score every delivery "
      "(completeness, fillers, hesitations, pace, stumbles) and report which take is best with timestamps. Read-only unless mark=true.",
      dict(_PARAMS, mark="true = add markers: green on the best take, red on weaker ones"),
      keywords=["retake", "takes", "best take", "repeated", "duplicate lines", "false start", "score", "bloopers", "outtakes"])
def takes_find_tool(ctx: Context, track=None, sensitivity="normal", mark=False) -> str:
    m = mark if isinstance(mark, bool) else str(mark).strip().lower() in ("true", "yes", "1")
    return op_find(ctx, track, str(sensitivity or "normal"), m)


@tool("takes_keep_best", "Keep the best take of every line said more than once and remove the others. Works on a DUPLICATE "
      "sequence (the original is never touched) and asks the user to approve first. keep=last or first overrides the scoring.",
      dict(_PARAMS, keep="best (default, by score)|last|first", name="optional name for the new sequence"),
      keywords=["retake", "best take", "remove takes", "clean up takes", "keep last take", "dialogue", "talking head", "interview"])
def takes_keep_best_tool(ctx: Context, track=None, sensitivity="normal", keep="best", name=None) -> str:
    return op_keep(ctx, track, str(sensitivity or "normal"), str(keep or "best").lower(), name)
