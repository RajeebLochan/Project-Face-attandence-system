"""Student enrolment lifecycle: photos, embeddings, consent, authorisation and deletion.

File-system side effects are tied to the database transaction: new files are removed
again if the transaction fails, and old files are deleted only after it commits.
"""

from dataclasses import dataclass

import numpy as np
from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from ..models import AnglePhoto, AuditEvent, FaceEmbedding, FacePose, Student, student_photo_path
from ..recognition.engine import DetectedFace, get_engine
from ..storage import PrivateMediaStorage
from .images import encode_jpeg


class StudentStateError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _delete_files_on_commit(names):
    for name in filter(None, names):
        transaction.on_commit(lambda name=name: PrivateMediaStorage().delete(name))


def _write_photo(image_bgr):
    storage = PrivateMediaStorage()
    return storage.save(student_photo_path(None, "photo.jpg"), ContentFile(encode_jpeg(image_bgr)))


@dataclass(frozen=True)
class EnrolmentView:
    """One checked enrolment photo: the picture and the single face found in it."""

    image_bgr: np.ndarray
    face: DetectedFace


def store_embeddings(student, faces):
    """Replace all of the student's templates with ``faces`` (a dict of pose -> DetectedFace)."""
    engine = get_engine()
    with transaction.atomic():
        FaceEmbedding.objects.filter(student=student).delete()
        for pose, face in faces.items():
            FaceEmbedding.objects.create(
                student=student,
                model_version=engine.model_version,
                pose=pose,
                vector=face.embedding.astype("<f4").tobytes(),
            )


def _write_photos(views):
    """Write every photo and return {pose: file name}; on failure remove what was written."""
    names = {}
    try:
        for pose, view in views.items():
            names[pose] = _write_photo(view.image_bgr)
    except Exception:
        _delete_files(names.values())
        raise
    return names


def _delete_files(names):
    storage = PrivateMediaStorage()
    for name in names:
        storage.delete(name)


def _store_views(student, views, names):
    """Database rows for the photos and templates of a saved student."""
    for pose, name in names.items():
        if pose != FacePose.FRONT:
            AnglePhoto.objects.create(student=student, pose=pose, image=name)
    store_embeddings(student, {pose: view.face for pose, view in views.items()})


def _angle_photo_names(student):
    return list(student.angle_photos.values_list("image", flat=True))


def _record_consent(student, actor):
    student.consent_status = Student.Consent.GIVEN
    student.consent_recorded_at = timezone.now()
    student.consent_notice_version = settings.PRIVACY_NOTICE_VERSION
    student.consent_recorded_by = actor


def enroll_student(student, *, views, actor):
    """Save a new (unsaved) ``student`` with photos, templates and consent record.

    ``views`` maps each pose to an EnrolmentView and must include the front.
    The student starts unauthorised; an administrator must review the photos first.
    """
    names = _write_photos(views)
    try:
        with transaction.atomic():
            student.image.name = names[FacePose.FRONT]
            student.authorized = False
            _record_consent(student, actor)
            student.save()
            _store_views(student, views, names)
            AuditEvent.objects.create(
                actor=actor,
                action=AuditEvent.Action.ENROLLED,
                student=student,
                details={"privacy_notice_version": student.consent_notice_version},
            )
    except Exception:
        _delete_files(names.values())
        raise
    return student


def replace_photo(student, *, views, actor):
    """Replace all enrolment photos and templates. Authorisation must be granted again."""
    names = _write_photos(views)
    try:
        with transaction.atomic():
            locked = Student.objects.select_for_update().get(pk=student.pk)
            old_names = [locked.image.name, *_angle_photo_names(locked)]
            locked.angle_photos.all().delete()
            locked.image.name = names[FacePose.FRONT]
            locked.authorized = False
            locked.authorized_at = None
            locked.authorized_by = None
            _record_consent(locked, actor)
            locked.save()
            _store_views(locked, views, names)
            AuditEvent.objects.create(
                actor=actor,
                action=AuditEvent.Action.PHOTO_REPLACED,
                student=locked,
                details={"privacy_notice_version": locked.consent_notice_version},
            )
            _delete_files_on_commit(old_names)
    except Exception:
        _delete_files(names.values())
        raise
    return locked


def update_details(student, changed_fields, *, actor):
    with transaction.atomic():
        student.save()
        AuditEvent.objects.create(
            actor=actor,
            action=AuditEvent.Action.DETAILS_CHANGED,
            student=student,
            details={"fields": sorted(changed_fields)},
        )
    return student


def set_authorization(student, authorize, *, actor):
    with transaction.atomic():
        locked = Student.objects.select_for_update().get(pk=student.pk)
        if authorize:
            if not locked.has_consent:
                raise StudentStateError("Consent has not been recorded for this student.")
            if not locked.image:
                raise StudentStateError("This student has no enrolment photo.")
            if not locked.embeddings.filter(model_version=get_engine().model_version).exists():
                raise StudentStateError(
                    "No face template exists for the current model. Replace the photo or run "
                    "`manage.py rebuild_face_embeddings`."
                )
        if locked.authorized == authorize:
            return locked
        locked.authorized = authorize
        locked.authorized_at = timezone.now() if authorize else None
        locked.authorized_by = actor if authorize else None
        locked.save()
        AuditEvent.objects.create(
            actor=actor,
            action=AuditEvent.Action.AUTHORIZED if authorize else AuditEvent.Action.AUTHORIZATION_REVOKED,
            student=locked,
        )
    return locked


def remove_biometrics(student, *, actor, reason):
    """Withdraw consent: delete all photos and face templates; keep attendance history."""
    with transaction.atomic():
        locked = Student.objects.select_for_update().get(pk=student.pk)
        old_names = [name for name in (locked.image.name, *_angle_photo_names(locked)) if name]
        locked.angle_photos.all().delete()
        deleted, _ = locked.embeddings.all().delete()
        locked.image.name = ""
        locked.authorized = False
        locked.authorized_at = None
        locked.authorized_by = None
        locked.consent_status = Student.Consent.WITHDRAWN
        locked.consent_recorded_at = timezone.now()
        locked.consent_recorded_by = actor
        locked.save()
        AuditEvent.objects.create(
            actor=actor,
            action=AuditEvent.Action.BIOMETRICS_REMOVED,
            student=locked,
            reason=reason,
            details={"photos_removed": len(old_names), "templates_removed": deleted},
        )
        _delete_files_on_commit(old_names)
    return locked


def delete_student(student, *, actor):
    """Delete a student who has no attendance history, including photo and templates."""
    with transaction.atomic():
        locked = Student.objects.select_for_update().get(pk=student.pk)
        records = locked.attendance_set.count()
        if records:
            raise StudentStateError(
                f"This student has {records} attendance record(s), which are kept. Use “Remove biometric data” instead."
            )
        old_names = [locked.image.name, *_angle_photo_names(locked)]
        student_id = locked.pk
        locked.delete()
        AuditEvent.objects.create(
            actor=actor,
            action=AuditEvent.Action.STUDENT_DELETED,
            details={"student_id": student_id},
        )
        _delete_files_on_commit(old_names)
