"""The pattern for a camera feature. Not registered by default: the leading underscore keeps discover() away, and
register() below is only called by tests or by someone copying this file.

Copy to camera/features/<id>.py, rename, and call register_feature(SPEC) at module level.
"""
from . import FeatureSpec, Result, register_feature


def run(ctx, text: str) -> Result:
    # One lease for the whole job: it opens the camera (indicator first), and closes it when the block ends.
    with ctx.broker.lease("example-look", "describe what the camera sees", fps=2) as lease:
        img = lease.frame(timeout_s=2.0)
        if img is None:
            ctx.status("The camera has no picture yet")
            return Result(ok=False, text="The camera has no picture yet.")
        answer = ctx.vision.ask(img.data, "Describe what you see in one sentence.", feature_id="example-look")
    ctx.say(answer)
    return Result(ok=True, text=answer, card={"type": "answer", "q": text, "text": answer})


SPEC = FeatureSpec(
    id="example-look", title="Example look", icon="visibility", default_fps=2,
    phrases=[r"^(?:what do you see|look at this)\b"], needs_vision=True, cloud_capable=True, run=run,
    description="Describe what the camera sees, once.")


def register() -> FeatureSpec:
    return register_feature(SPEC)
