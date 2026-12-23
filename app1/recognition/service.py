"""High-level recognition operations used by enrolment and the kiosk."""
from dataclasses import dataclass

import numpy as np
from django.conf import settings

from . import pose as poses
from .engine import DetectedFace, get_engine
from .gallery import MatchResult, gallery


@dataclass(frozen=True)
class FaceCheck:
    status: str  # "ok", "no_face", "multiple_faces" or "face_too_small"
    face: DetectedFace | None = None


MESSAGES = {
    "no_face": "No face was found. Face the camera in good light.",
    "multiple_faces": "More than one face is visible. Only one person at a time.",
    "face_too_small": "The face is too small. Move closer to the camera.",
}


POSE_MESSAGES = {
    poses.FRONT: "Look straight at the camera for this photo.",
    poses.LEFT: "This photo should show the head turned to the person's own left. Turn a little further.",
    poses.RIGHT: "This photo should show the head turned to the person's own right. Turn a little further.",
    poses.UP: "This photo should show the chin lifted, looking up. Look up a little further.",
}
DIFFERENT_PERSON = "This photo does not look like the same person as the front photo. Take it again."


def pose_of(face):
    return poses.head_pose(face.landmarks, mirrored=settings.FACE_CAMERA_MIRRORED)


def enrolment_photo_problem(pose, face, front_face=None) -> str | None:
    """Why ``face`` is not a usable enrolment photo for ``pose``; None when it is fine.

    Side and upward photos are compared with the front photo of the same person. A flat
    picture cannot supply them, for the same reason that it cannot pass the kiosk check.
    """
    measured = pose_of(face)
    if pose == poses.FRONT:
        return None if poses.is_front(measured) else POSE_MESSAGES[pose]
    baseline = pose_of(front_face)
    if baseline is None or poses.direction(measured, baseline) != pose:
        return POSE_MESSAGES[pose]
    if float(np.linalg.norm(face.embedding - front_face.embedding)) >= settings.FACE_MATCH_THRESHOLD:
        return DIFFERENT_PERSON
    return None


def check_single_face(image_bgr) -> FaceCheck:
    """Analyse an image and require exactly one usable face."""
    faces = get_engine().analyze(image_bgr)
    if not faces:
        return FaceCheck("no_face")
    if len(faces) > 1:
        return FaceCheck("multiple_faces")
    face = faces[0]
    if min(face.box[2], face.box[3]) < settings.FACE_MIN_SIZE_PX:
        return FaceCheck("face_too_small", face)
    return FaceCheck("ok", face)


@dataclass(frozen=True)
class IdentifyResult:
    status: str  # FaceCheck statuses other than "ok", or a MatchResult status
    match: MatchResult | None = None
    face: DetectedFace | None = None


def identify(image_bgr) -> IdentifyResult:
    check = check_single_face(image_bgr)
    if check.status != "ok":
        return IdentifyResult(check.status)
    engine = get_engine()
    result = gallery.match(
        check.face.embedding,
        model_version=engine.model_version,
        threshold=settings.FACE_MATCH_THRESHOLD,
        margin=settings.FACE_MATCH_MARGIN,
    )
    return IdentifyResult(result.status, result, check.face)
