"""Browser kiosk: the browser captures frames, the server analyses each one.

Each request analyses exactly one bounded-size frame and returns. Nothing here opens
a server camera, starts threads, shows windows or plays sound.

A recognised face is not enough. It starts a real-person check (``recognition.liveness``):
the kiosk asks for random head turns, and every accepted frame must match the same student.
The progress lives in the server-side session. Only a completed check produces a *candidate*
with a server-signed token, which a staff member then confirms. The browser can therefore
never assert a student ID or a match, or skip the check.
"""

import math
import threading
import time
from functools import wraps

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .. import scope
from ..forms import KioskFrameForm
from ..models import Attendance, AuditEvent, Student
from ..recognition import liveness
from ..recognition.engine import ModelUnavailable
from ..recognition.pose import is_front
from ..recognition.service import MESSAGES, identify, pose_of
from ..services.attendance import MODES, AttendanceError, record_event
from ..services.images import ImageValidationError, decode_image
from ..throttle import allow_rate
from .students import perm

# Tokens with this salt are only issued after a completed real-person check.
TOKEN_SALT = "app1.kiosk.candidate.live"
SESSION_KEY = "kiosk_challenge"

UNKNOWN_MESSAGE = "Not recognised. If this person is enrolled, use manual attendance."
AMBIGUOUS_MESSAGE = "No confident match (two enrolled students are too similar). Use manual attendance."
FAILED_MESSAGES = {
    liveness.TIMED_OUT: "Not accepted: the head turns were not seen in time. A photo or a phone screen cannot pass.",
    liveness.WRONG_WAY: "Not accepted: the head turned a different way than asked.",
    "person_changed": "Not accepted: the face changed during the check.",
}

_slots_lock = threading.Lock()
_slots = {"size": None, "semaphore": None}


def _analysis_slots():
    """Process-wide limit on simultaneous analyses (re-created if the setting changes)."""
    size = settings.KIOSK_MAX_CONCURRENT_ANALYSES
    with _slots_lock:
        if _slots["size"] != size:
            _slots["size"], _slots["semaphore"] = size, threading.BoundedSemaphore(size)
        return _slots["semaphore"]


def _json(status, http_status=200, **extra):
    response = JsonResponse({"status": status, **extra}, status=http_status)
    response["Cache-Control"] = "no-store"
    return response


def api_permission(codename):
    """JSON-friendly auth: 401/403 JSON instead of an HTML login redirect."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return _json("unauthenticated", 401, message="Your session has expired. Log in again.")
            if not request.user.has_perm(codename):
                return _json("forbidden", 403, message="You do not have permission to use the kiosk.")
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def _eligible_students(user=None):
    """Recognition needs authorisation + consent + photo, the student must be on the
    register today, and an instructor only sees students in their own batches."""
    today = timezone.localdate()
    students = scope.students_for(user) if user is not None else Student.objects.all()
    return (
        students.filter(authorized=True, consent_status=Student.Consent.GIVEN, enrolled_on__lte=today)
        .exclude(image="")
        .exclude(left_on__lte=today)
    )


@perm("app1.use_kiosk")
@require_GET
def kiosk(request):
    return render(
        request,
        "kiosk.html",
        {
            "modes": MODES.items(),
            "min_interval_ms": int(settings.KIOSK_MIN_FRAME_INTERVAL_SECONDS * 1000),
            "max_frame_bytes": settings.KIOSK_FRAME_MAX_BYTES,
        },
    )


@require_POST
@api_permission("app1.use_kiosk")
def kiosk_recognize(request):
    interval = settings.KIOSK_MIN_FRAME_INTERVAL_SECONDS
    if not allow_rate(f"kiosk:{request.user.pk}", interval):
        response = _json("throttled", 429, retry_after_ms=int(interval * 1000))
        response["Retry-After"] = str(max(1, math.ceil(interval)))
        return response

    form = KioskFrameForm(request.POST, request.FILES)
    if not form.is_valid():
        return _json("invalid_request", 400, message="A frame and a valid mode are required.")
    mode = form.cleaned_data["mode"]
    upload = form.cleaned_data["frame"]
    if upload.size > settings.KIOSK_FRAME_MAX_BYTES:
        return _json("frame_too_large", 413, message="The frame is too large.")
    try:
        image = decode_image(upload, max_bytes=settings.KIOSK_FRAME_MAX_BYTES)
    except ImageValidationError as exc:
        return _json("invalid_frame", 400, reason=exc.code, message=exc.message)

    slots = _analysis_slots()
    if not slots.acquire(blocking=False):
        return _json("busy", 503, retry_after_ms=500, message="The server is busy; retrying.")
    try:
        result = identify(image)
    except ModelUnavailable:
        return _json(
            "model_unavailable", 503, message="Face recognition is not available on this server. Use manual attendance."
        )
    finally:
        slots.release()

    challenge = request.session.get(SESSION_KEY)
    if challenge and (challenge["id"] != form.cleaned_data["challenge"] or challenge["mode"] != mode):
        challenge = None  # the kiosk was restarted or switched mode: begin again
    if challenge:
        return _continue_check(request, challenge, result)
    return _begin_check(request, mode, result)


def _failures_key(student_id):
    return f"kiosk-liveness-fail:{student_id}"


def _is_locked(student_id):
    return cache.get(_failures_key(student_id), 0) >= settings.KIOSK_LIVENESS_MAX_FAILURES


def _begin_check(request, mode, result):
    """First recognised frame: remember who it looks like and ask for the first head turn."""
    if result.status in MESSAGES:
        return _json("unsuitable", reason=result.status, message=MESSAGES[result.status])
    if result.status == "ambiguous":
        return _json("ambiguous", message=AMBIGUOUS_MESSAGE)
    if result.status != "match" or not _eligible_students(request.user).filter(pk=result.match.student_id).exists():
        return _json("unknown", message=UNKNOWN_MESSAGE)
    if _is_locked(result.match.student_id):
        return _json("locked", message="Too many failed checks for this person. Use manual attendance.")
    pose = pose_of(result.face)
    if not is_front(pose):
        return _json("unsuitable", reason="not_frontal", message="Look straight at the camera.")
    challenge = liveness.new_challenge(
        student_id=result.match.student_id,
        mode=mode,
        pose=pose,
        distance=result.match.distance,
        turns=settings.KIOSK_LIVENESS_TURNS,
        now=time.time(),
    )
    request.session[SESSION_KEY] = challenge
    return _challenge_response(challenge)


def _continue_check(request, challenge, result):
    """Next frame of a running check. Only frames of the same student make progress."""
    if liveness.is_expired(challenge, now=time.time(), timeout=settings.KIOSK_LIVENESS_TIMEOUT_SECONDS):
        if result.status == "no_face":  # the person simply left
            del request.session[SESSION_KEY]
            return _json("unsuitable", reason=result.status, message=MESSAGES[result.status])
        return _fail_check(request, challenge, liveness.TIMED_OUT)
    if result.status in MESSAGES:
        return _challenge_response(challenge, hint=MESSAGES[result.status])
    if result.status != "match":
        return _challenge_response(challenge, hint="Face not recognised at this angle. Turn back a little.")
    if result.match.student_id != challenge["student"]:
        return _fail_check(request, challenge, "person_changed")

    outcome = liveness.advance(challenge, pose=pose_of(result.face), distance=result.match.distance)
    if outcome == liveness.WRONG_WAY:
        return _fail_check(request, challenge, outcome)
    if outcome == liveness.PASSED:
        return _candidate_response(request, challenge)
    request.session[SESSION_KEY] = challenge
    return _challenge_response(challenge)


def _challenge_response(challenge, hint=""):
    pose = liveness.expected(challenge)
    return _json(
        "challenge",
        message=hint or liveness.INSTRUCTIONS[pose],
        challenge={
            "id": challenge["id"],
            "pose": pose,  # only the current step; the browser never sees the rest
            "instruction": liveness.INSTRUCTIONS[pose],
            "step": challenge["index"] + 1,
            "steps": len(challenge["steps"]),
        },
    )


def _fail_check(request, challenge, reason):
    del request.session[SESSION_KEY]
    key = _failures_key(challenge["student"])
    cache.add(key, 0, settings.KIOSK_LIVENESS_LOCK_SECONDS)
    try:
        cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, settings.KIOSK_LIVENESS_LOCK_SECONDS)
    return _json("liveness_failed", reason=reason, message=f"{FAILED_MESSAGES[reason]} Nothing was recorded.")


def _candidate_response(request, challenge):
    del request.session[SESSION_KEY]
    cache.delete(_failures_key(challenge["student"]))
    student = _eligible_students(request.user).filter(pk=challenge["student"]).first()
    if student is None:  # eligibility changed during the check
        return _json("unknown", message=UNKNOWN_MESSAGE)

    mode, distances = challenge["mode"], challenge["distances"]
    distance = round(sum(distances) / len(distances), 4)
    score = liveness.match_score(distances, settings.FACE_MATCH_THRESHOLD)
    token = signing.dumps(
        {
            "student": student.pk,
            "user": request.user.pk,
            "mode": mode,
            "distance": distance,
            "score": score,
            "turns": [step for step in challenge["steps"] if step != "front"],
        },
        salt=TOKEN_SALT,
    )
    today = Attendance.objects.filter(student=student, date=timezone.localdate()).first()
    can_view_photo = request.user.has_perm("app1.view_student_photo")
    return _json(
        "candidate",
        mode=mode,
        candidate={
            "token": token,
            "name": student.name,
            "registration_number": student.registration_number,
            "branch": student.get_branch_display(),
            "year": student.get_year_display(),
            "photo_url": reverse("student-photo", args=[student.pk]) if can_view_photo else None,
            "distance": distance,
            "threshold": settings.FACE_MATCH_THRESHOLD,
            "score": score,
            "frames": len(distances),
            "server_time": timezone.localtime().strftime("%H:%M"),
            "checked_in_at": _clock(today.check_in_time) if today else None,
            "checked_out_at": _clock(today.check_out_time) if today else None,
        },
    )


def _clock(value):
    return timezone.localtime(value).strftime("%H:%M") if value else None


@require_POST
@api_permission("app1.use_kiosk")
def kiosk_confirm(request):
    try:
        data = signing.loads(
            request.POST.get("token", ""),
            salt=TOKEN_SALT,
            max_age=settings.KIOSK_CANDIDATE_MAX_AGE_SECONDS,
        )
    except signing.SignatureExpired:
        return _json("expired", 400, message="This match has expired. Scan again.")
    except signing.BadSignature:
        return _json("invalid_token", 400, message="Invalid confirmation.")
    if data.get("user") != request.user.pk or data.get("mode") not in MODES:
        return _json("invalid_token", 400, message="Invalid confirmation.")

    student = _eligible_students(request.user).filter(pk=data.get("student")).first()
    if student is None:
        return _json("not_eligible", 409, message="This student is no longer authorized for recognition.")
    try:
        outcome = record_event(
            student,
            data["mode"],
            actor=request.user,
            source=AuditEvent.Source.KIOSK,
            details={
                "match_distance": data.get("distance"),
                "match_threshold": settings.FACE_MATCH_THRESHOLD,
                "match_score": data.get("score"),
                "head_turns": data.get("turns"),
            },
        )
    except AttendanceError as exc:
        return _json(exc.code, 409, message=exc.message)
    attendance = outcome.attendance
    return _json(
        outcome.status,
        mode=data["mode"],
        name=student.name,
        checked_in_at=_clock(attendance.check_in_time),
        checked_out_at=_clock(attendance.check_out_time),
    )
