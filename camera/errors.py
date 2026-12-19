"""The one error the camera package raises on purpose."""


class CameraError(Exception):
    """Anything that stops the camera from being used: killed, no consent, no device, no library, bad request."""
