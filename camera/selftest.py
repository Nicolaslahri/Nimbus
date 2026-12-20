"""python3 -m camera.selftest [seconds]: open the real camera for a few seconds and count what the hand, face, pose and
gesture detectors find. Prints counts only; no frame is saved or shown. Needs the camera to be free (stop Nimbus's
gestures, presence and posture coach first) and the MediaPipe models in <config>/models."""
import collections
import sys
import time

from . import devices, vision
from .errors import CameraError


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    secs = float(argv[0]) if argv else 5.0
    try:
        cap = devices.open_device()
    except CameraError as e:
        print(f"could not open the camera: {e}")
        return 2
    from .features import gesture_keys, presence_pause  # noqa: PLC0415
    cnt, gest, frames, shape = collections.Counter(), collections.Counter(), 0, None
    try:
        rec, det = gesture_keys.MediaPipeRecognizer(), presence_pause.load_detector()
        end = time.monotonic() + secs
        while time.monotonic() < end:
            f = cap.read()
            if f is None:
                time.sleep(0.05)
                continue
            frames += 1
            shape = f.shape
            if frames % 3:
                continue
            cnt["sampled"] += 1
            cnt["frames_with_hand"] += bool(vision.hands(f, 2))
            cnt["frames_with_face"] += bool(vision.face(f, 1))
            cnt["frames_with_pose"] += bool(vision.pose(f))
            cnt["presence_faces"] += det.count(f)
            gest[rec.recognize(f)[0]] += 1
    except CameraError as e:
        print(f"a detector is not ready: {e}")
        return 3
    finally:
        cap.close()
    print(f"frames={frames} shape={shape} {dict(cnt)} gestures={dict(gest)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
