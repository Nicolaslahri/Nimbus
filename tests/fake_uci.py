"""A stand-in UCI engine for tests: a real separate process that can be killed, like Stockfish.
FAKE_UCI_MOVE: the move to answer with. FAKE_UCI_SLOW: when set, 'go' never answers (a long search)."""
import os
import sys
import time

for line in sys.stdin:
    line = line.strip()
    if line == "uci":
        print("id name fake", flush=True)
        print("option name UCI_Elo type spin default 1500 min 1320 max 3190", flush=True)
        print("uciok", flush=True)
    elif line == "isready":
        print("readyok", flush=True)
    elif line.startswith("go"):
        if os.environ.get("FAKE_UCI_SLOW") and not os.path.exists(os.environ["FAKE_UCI_SLOW"] + ".fast"):
            for _ in range(600):
                print("info depth 1 score cp 10 pv e2e4", flush=True)
                time.sleep(0.1)
        print(f"bestmove {os.environ.get('FAKE_UCI_MOVE', 'e2e4')}", flush=True)
    elif line == "quit":
        break
