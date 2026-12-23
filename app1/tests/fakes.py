"""Deterministic stand-ins for the face engine. Used only by tests.

``FakeFaceEngine`` derives a one-hot "embedding" from an image's average colour, so
synthetic solid-colour images behave like distinct (or identical) faces without any
real face data or model download. This exercises the real pipeline wiring (decoding,
gallery, matching, attendance) but says NOTHING about real-world recognition accuracy.

The head direction is simulated too: landmarks come from a simple 3D head seen by a pinhole
camera. An image whose width is in ``POSE_WIDTHS`` shows that direction (enrolment photos);
any other image shows ``FakeFaceEngine.pose`` (kiosk frames).
"""
import numpy as np

from app1.recognition.engine import DetectedFace, FaceEngine, ModelUnavailable
from app1.recognition.model_files import EMBEDDING_DIM

# Eyes, nose tip and mouth corners in millimetres: x to the person's left, y down, z towards
# the camera. Rounded average adult proportions.
HEAD = np.array([[-31.5, 0, 0], [31.5, 0, 0], [0, 42, 27], [-25, 70, 2], [25, 70, 2]], dtype=float)
ANGLES = {"front": (0, 0), "left": (28, 0), "right": (-28, 0), "up": (0, 25)}  # yaw, pitch in degrees
POSE_WIDTHS = {324: "left", 328: "right", 332: "up"}


def project(points, yaw=0.0, pitch=0.0, roll=0.0, distance=600.0, centre=(0, 35, 0)):
    """Pixel positions of ``points`` after turning them in front of a pinhole camera."""
    y, x, r = np.radians([yaw, pitch, roll])
    turn = np.array([[np.cos(y), 0, np.sin(y)], [0, 1, 0], [-np.sin(y), 0, np.cos(y)]])
    lift = np.array([[1, 0, 0], [0, np.cos(x), -np.sin(x)], [0, np.sin(x), np.cos(x)]])
    tilt = np.array([[np.cos(r), -np.sin(r), 0], [np.sin(r), np.cos(r), 0], [0, 0, 1]])
    moved = (points - np.array(centre)) @ (tilt @ turn @ lift).T
    depth = distance - moved[:, 2]
    return np.column_stack([600 * moved[:, 0] / depth + 320, 600 * moved[:, 1] / depth + 240])


def landmarks_for(pose):
    yaw, pitch = ANGLES[pose]
    return project(HEAD, yaw, pitch)


def colour_embedding(image_bgr):
    b, g, r = (int(v) // 64 for v in image_bgr.reshape(-1, 3).mean(axis=0))
    vector = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    vector[b * 16 + g * 4 + r] = 1.0
    return vector


def one_face(image_bgr, size=150, pose=None):
    pose = pose or POSE_WIDTHS.get(image_bgr.shape[1], FakeFaceEngine.pose)
    return [DetectedFace(box=(10, 10, size, size), score=0.99, embedding=colour_embedding(image_bgr),
                         landmarks=landmarks_for(pose))]


class FakeFaceEngine(FaceEngine):
    model_version = "fake-colour-engine-v1"
    calls = 0
    pose = "front"  # what the person in front of the camera is doing
    override = None  # optional callable(image) -> list[DetectedFace]

    def analyze(self, image_bgr):
        type(self).calls += 1
        if type(self).override is not None:
            return type(self).override(image_bgr)
        return one_face(image_bgr)

    @classmethod
    def reset(cls):
        cls.calls = 0
        cls.pose = "front"
        cls.override = None


class UnavailableFaceEngine(FaceEngine):
    def __init__(self):
        raise ModelUnavailable("Face models are not ready (test).")
