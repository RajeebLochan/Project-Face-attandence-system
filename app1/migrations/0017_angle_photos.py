import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

import app1.models
import app1.storage

POSES = [
    ("front", "Front"),
    ("left", "Turned left"),
    ("right", "Turned right"),
    ("up", "Looking up"),
]


class Migration(migrations.Migration):
    """Several enrolment photos per student. Existing templates are kept as front views."""

    dependencies = [
        ("app1", "0016_operations_and_notifications"),
    ]

    operations = [
        migrations.CreateModel(
            name="AnglePhoto",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("pose", models.CharField(choices=POSES, max_length=8)),
                (
                    "image",
                    models.ImageField(storage=app1.storage.private_storage, upload_to=app1.models.student_photo_path),
                ),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "student",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="angle_photos", to="app1.student"
                    ),
                ),
            ],
            options={"ordering": ["pk"]},
        ),
        migrations.AddConstraint(
            model_name="anglephoto",
            constraint=models.UniqueConstraint(fields=("student", "pose"), name="uniq_angle_photo_student_pose"),
        ),
        migrations.AddField(
            model_name="faceembedding",
            name="pose",
            field=models.CharField(choices=POSES, default="front", max_length=8),
        ),
        migrations.RemoveConstraint(model_name="faceembedding", name="uniq_embedding_student_model"),
        migrations.AddConstraint(
            model_name="faceembedding",
            constraint=models.UniqueConstraint(
                fields=("student", "model_version", "pose"), name="uniq_embedding_student_pose"
            ),
        ),
    ]
