"""Regenerate face templates from stored enrolment photos for the current model version."""
from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.management.base import BaseCommand, CommandError

from app1.models import FaceEmbedding, FacePose, Student
from app1.recognition.engine import ModelUnavailable, get_engine
from app1.recognition.service import check_single_face
from app1.services.images import ImageValidationError, decode_image
from app1.services.students import store_embeddings
from app1.storage import PrivateMediaStorage

UNREADABLE = "photo missing or unreadable"


class Command(BaseCommand):
    help = (
        "Recompute face templates for consenting students after a model or preprocessing "
        "change, and delete templates that are stale or no longer allowed."
    )

    def handle(self, *args, **options):
        try:
            engine = get_engine()
        except ModelUnavailable as exc:
            raise CommandError(str(exc)) from None
        storage = PrivateMediaStorage()

        withdrawn = FaceEmbedding.objects.exclude(student__consent_status=Student.Consent.GIVEN).delete()[0]
        stale = FaceEmbedding.objects.exclude(model_version=engine.model_version).delete()[0]

        rebuilt, failed, angles_failed = 0, [], []
        students = Student.objects.filter(consent_status=Student.Consent.GIVEN).exclude(image="")
        for student in students.prefetch_related("angle_photos").iterator(chunk_size=200):
            front, reason = self._analyse(storage, student.image.name)
            if reason == UNREADABLE:
                failed.append((student.pk, reason))
                continue
            if front is None:
                failed.append((student.pk, reason))
                FaceEmbedding.objects.filter(student=student).delete()
                continue
            faces = {FacePose.FRONT: front}
            for photo in student.angle_photos.all():
                face, reason = self._analyse(storage, photo.image.name)
                if face is None:
                    angles_failed.append((student.pk, photo.pose, reason))
                else:
                    faces[photo.pose] = face
            store_embeddings(student, faces)
            rebuilt += 1

        self.stdout.write(f"Model version: {engine.model_version}")
        self.stdout.write(f"Students rebuilt: {rebuilt}")
        self.stdout.write(f"Stale-version templates removed: {stale}")
        self.stdout.write(f"Templates removed for students without consent: {withdrawn}")
        if failed:
            self.stdout.write(self.style.WARNING(
                f"{len(failed)} student(s) have no usable template and will not be recognised "
                "until their photo is replaced:"
            ))
            for pk, reason in failed:
                self.stdout.write(f"  student #{pk}: {reason}")
        for pk, pose, reason in angles_failed:
            self.stdout.write(self.style.WARNING(f"  student #{pk}: {pose} photo skipped ({reason})"))

    @staticmethod
    def _analyse(storage, name):
        """Return (face, None), or (None, reason) when the stored photo gives no template."""
        try:
            with storage.open(name, "rb") as handle:
                image = decode_image(handle, max_bytes=settings.ENROLMENT_PHOTO_MAX_BYTES)
        except (FileNotFoundError, SuspiciousFileOperation, ImageValidationError):
            return None, UNREADABLE
        check = check_single_face(image)
        return (check.face, None) if check.status == "ok" else (None, check.status)
