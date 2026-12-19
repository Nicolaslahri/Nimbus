"""A stand-in for `claude -p --input-format stream-json --output-format stream-json`: a start-up delay, then one
reply per user line after a per-turn delay. Used by test_claude_warm.py and the latency benchmark.

  MOCK_SPAWN_MS  delay before it reads anything (node boot, auth)    MOCK_TURN_MS  delay per turn
  MOCK_LOG       file to append one line per start / turn to"""
import json
import os
import sys
import time

log = os.environ.get("MOCK_LOG")


def note(**kw):
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(kw) + "\n")


time.sleep(int(os.environ.get("MOCK_SPAWN_MS", "0")) / 1000)
note(ev="start", pid=os.getpid(), argv=sys.argv[1:], env={k: os.environ.get(k) for k in ("MAX_THINKING_TOKENS", "DISABLE_TELEMETRY")})
turns = 0
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    turns += 1
    text = json.dumps(msg["message"]["content"])
    time.sleep(int(os.environ.get("MOCK_TURN_MS", "0")) / 1000)
    reply = json.dumps({"see": "ok", "actions": [], "done": True, "turn_in_process": turns,
                        "saw_reset": "new_task" in text, "pid": os.getpid()})
    print(json.dumps({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": reply}}}), flush=True)
    print(json.dumps({"type": "result", "is_error": False, "result": reply}), flush=True)
    note(ev="turn", pid=os.getpid(), n=turns)
