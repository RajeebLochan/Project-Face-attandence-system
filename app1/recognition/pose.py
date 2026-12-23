"""Head direction from the detector's five landmarks (right eye, left eye, nose, mouth corners).

The nose tip sticks out of the plane through the eyes and mouth. When a real head turns, the
nose therefore moves *relative to* the eyes and mouth. In a flat picture every landmark lies
in one plane, so tilting, turning, moving or stretching the picture moves them all together.

``head_pose`` measures the nose in a coordinate system built from the eyes and mouth:

* ``yaw``   - 0 when facing the camera, positive when the person turns to their own left
* ``pitch`` - position between eye line (0) and mouth line (1); it falls when looking up

These coordinates do not change under any affine transformation. That is what makes them a
test of depth: a phone or a print can only change them through perspective, which is small
(see ``test_liveness.FlatPictureGeometryTests``).

They are ratios, not degrees. A turn of about 20 degrees changes yaw by about 0.15.
"""

from dataclasses import dataclass

import numpy as np

FRONT, LEFT, RIGHT, UP = "front", "left", "right", "up"
POSES = (FRONT, LEFT, RIGHT, UP)
TURNS = (LEFT, RIGHT, UP)

# Change from the person's own straight-ahead position that counts as a turn.
TURN_YAW = 0.15
TURN_UP = 0.12
# "Straight ahead" when there is an earlier straight-ahead frame to compare with...
NEUTRAL_YAW = 0.10
NEUTRAL_PITCH = 0.09
# ...and when there is none. Pitch is wide because cameras sit above or below the face.
FRONT_YAW = 0.10
FRONT_PITCH = (0.25, 0.90)


@dataclass(frozen=True)
class HeadPose:
    yaw: float
    pitch: float


def head_pose(landmarks, *, mirrored=False) -> HeadPose | None:
    """Return the head pose, or None if the landmarks are missing or too degenerate to use."""
    if landmarks is None:
        return None
    points = np.asarray(landmarks, dtype=np.float64)
    if points.shape != (5, 2) or not np.isfinite(points).all():
        return None
    right_eye, left_eye, nose, right_mouth, left_mouth = points
    across = left_eye - right_eye
    eye_middle = (right_eye + left_eye) / 2
    down = (right_mouth + left_mouth) / 2 - eye_middle
    lengths = float(np.linalg.norm(across) * np.linalg.norm(down))
    determinant = float(across[0] * down[1] - across[1] * down[0])
    if lengths < 1.0 or abs(determinant) < 0.2 * lengths:
        return None
    offset = nose - eye_middle
    yaw = float(offset[0] * down[1] - offset[1] * down[0]) / determinant
    pitch = float(across[0] * offset[1] - across[1] * offset[0]) / determinant
    return HeadPose(-yaw if mirrored else yaw, pitch)


def is_front(pose) -> bool:
    """Facing the camera, judged from one picture alone."""
    return pose is not None and abs(pose.yaw) <= FRONT_YAW and FRONT_PITCH[0] <= pose.pitch <= FRONT_PITCH[1]


def direction(pose, baseline) -> str | None:
    """Which way the head points compared with ``baseline``; None when it is in between."""
    if pose is None:
        return None
    yaw, pitch = pose.yaw - baseline.yaw, pose.pitch - baseline.pitch
    if abs(yaw) >= TURN_YAW:
        return LEFT if yaw > 0 else RIGHT
    if pitch <= -TURN_UP:
        return UP
    if abs(yaw) <= NEUTRAL_YAW and abs(pitch) <= NEUTRAL_PITCH:
        return FRONT
    return None
