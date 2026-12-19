"""Enrolled-user face match: NOT part of core v1. Nothing may call this, so no one wires identity by accident.

Documented API for later (embeddings in ~/.config/nimbus/face.bin, mode 600; GDPR/BIPA review required first):
  enroll() -> None        capture the user's own face with their explicit action
  forget() -> None        delete face.bin
  is_enrolled_user(frame) -> bool   True only for the enrolled user; never identifies anyone else
"""


def enroll():
    raise NotImplementedError("face enrolment is not available in camera core v1")


def forget():
    raise NotImplementedError("face enrolment is not available in camera core v1")


def is_enrolled_user(frame) -> bool:
    raise NotImplementedError("face matching is not available in camera core v1")
