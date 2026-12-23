"""Immediate feedback for the guided enrolment photos.

The browser sends each photo as it is taken, so that a wrong angle can be retaken while the
student is still there. Nothing is stored, and passing here grants nothing: the enrolment form
repeats the same checks on all photos when it is submitted.
"""

from django.conf import settings
from django.views.decorators.http import require_POST

from ..forms import PhotoCheckForm
from ..models import FacePose
from ..recognition.engine import ModelUnavailable
from ..recognition.service import MESSAGES, check_single_face, enrolment_photo_problem
from ..services.images import ImageValidationError, decode_image
from .kiosk import _analysis_slots, _json


def _face(upload):
    """(face, None) or (None, message) for one uploaded photo."""
    try:
        image = decode_image(upload, max_bytes=settings.ENROLMENT_PHOTO_MAX_BYTES)
    except ImageValidationError as exc:
        return None, exc.message
    check = check_single_face(image)
    return (check.face, None) if check.status == "ok" else (None, MESSAGES[check.status])


@require_POST
def photo_check(request):
    user = request.user
    if not user.is_authenticated:
        return _json("unauthenticated", 401, message="Your session has expired. Log in again.")
    if not (user.has_perm("app1.add_student") or user.has_perm("app1.change_student")):
        return _json("forbidden", 403, message="You do not have permission to enrol students.")
    form = PhotoCheckForm(request.POST, request.FILES)
    if not form.is_valid():
        return _json("invalid_request", 400, message="A photo and a valid direction are required.")
    pose, front_upload = form.cleaned_data["pose"], form.cleaned_data["front"]
    if pose != FacePose.FRONT and not front_upload:
        return _json("invalid_request", 400, message="Take the front photo first.")

    slots = _analysis_slots()
    if not slots.acquire(timeout=5):
        return _json("busy", 503, message="The server is busy. Try again.")
    try:
        face, message = _face(form.cleaned_data["photo"])
        front = None
        if face is not None and pose != FacePose.FRONT:
            front, message = _face(front_upload)
        if message is None:
            message = enrolment_photo_problem(pose, face, front)
    except ModelUnavailable:
        return _json("model_unavailable", 503, message="Face recognition models are not installed on this server.")
    finally:
        slots.release()
    if message:
        return _json("retake", message=message)
    return _json("ok")
