"""Capture speed benchmark for Windows: python bench_capture.py [runs]

Times every available backend on the full virtual desktop, a 1280x720 region and a 4x-reduced probe, plus
PrintWindow of the front window. Prints milliseconds per grab (median of N). Run it on the real PC and send the
numbers if a screenshot feels slow."""
import statistics
import sys
import time

import win_capture as wc


def timed(fn, n):
    fn()  # warm up (creates the per-thread handles)
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t) * 1000)
    return statistics.median(ts)


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    import ctypes
    u = ctypes.WinDLL("user32")
    l, t = u.GetSystemMetrics(76), u.GetSystemMetrics(77)  # virtual screen origin
    w, h = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
    cases = {"full desktop": (l, t, l + w, t + h), "1280x720": (l, t, l + 1280, t + 720)}
    for name in ("pillow", "mss", "dxcam"):
        wc.reset()
        import os
        os.environ["NIMBUS_CAPTURE"] = name
        for label, bb in cases.items():
            try:
                ms = timed(lambda: wc.grab(bb), n)
                print(f"{name:7s} {label:13s} {ms:7.1f} ms  (used {wc.last_backend})")
            except Exception as e:  # noqa: BLE001
                print(f"{name:7s} {label:13s} unavailable: {e}")
        try:
            ms = timed(lambda: wc.grab_scaled(cases["full desktop"], 4), n)
            print(f"{name:7s} {'probe /4':13s} {ms:7.1f} ms")
        except Exception:  # noqa: BLE001
            pass
    hwnd = u.GetForegroundWindow()
    print(f"PrintWindow front window {timed(lambda: wc.grab_window(hwnd), n):7.1f} ms")


if __name__ == "__main__":
    main()
