"""Real-person check: landmark geometry, step rules and the kiosk flow around them.

The geometry tests use a simulated head and simulated flat pictures. They show that the rule
separates depth from flatness when landmarks are accurate; they do NOT measure how a real
camera and detector behave with real people or real phones.
"""

from unittest import mock

import numpy as np
from django.contrib.sessions.models import Session
from django.core import signing
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from app1.models import Attendance, AuditEvent
from app1.recognition import liveness
from app1.recognition.pose import TURN_UP, TURN_YAW, HeadPose, direction, head_pose, is_front

from .fakes import HEAD, FakeFaceEngine, one_face, project
from .helpers import BLUE, RED, make_student
from .test_kiosk import KioskTestCase


class HeadGeometryTests(SimpleTestCase):
    def test_a_real_head_turn_is_seen_from_every_usual_distance(self):
        for distance in (350, 600, 1000):
            baseline = head_pose(project(HEAD, distance=distance))
            self.assertTrue(is_front(baseline))
            for wanted, angles in {"left": (22, 0), "right": (-22, 0), "up": (0, 20), "front": (4, 3)}.items():
                with self.subTest(distance=distance, wanted=wanted):
                    pose = head_pose(project(HEAD, *angles, distance=distance))
                    self.assertEqual(direction(pose, baseline), wanted)

    def test_a_tilted_head_is_still_facing_front(self):
        baseline = head_pose(project(HEAD))
        for roll in (-25, 25):
            self.assertEqual(direction(head_pose(project(HEAD, roll=roll)), baseline), "front")

    def test_mirrored_camera_swaps_left_and_right_only(self):
        baseline = head_pose(project(HEAD), mirrored=True)
        self.assertEqual(direction(head_pose(project(HEAD, 25), mirrored=True), baseline), "right")
        self.assertEqual(direction(head_pose(project(HEAD, 0, 25), mirrored=True), baseline), "up")

    def test_unusable_landmarks(self):
        self.assertIsNone(head_pose(None))
        self.assertIsNone(head_pose(np.zeros((5, 2))))
        self.assertIsNone(head_pose(np.full((5, 2), np.nan)))
        self.assertIsNone(direction(None, HeadPose(0, 0.6)))
        self.assertFalse(is_front(None))


class FlatPictureGeometryTests(SimpleTestCase):
    """A picture of a face, tilted every way in front of the camera, never counts as a turn."""

    def flat_picture(self, eye_distance_mm):
        points = project(HEAD)
        points = points - points.mean(axis=0)
        points *= eye_distance_mm / np.linalg.norm(points[1] - points[0])
        return np.column_stack([points, np.zeros(5)])

    def test_tilting_and_turning_a_flat_picture(self):
        cases = {
            "phone": (30, 250),
            "phone held very close": (30, 120),
            "tablet": (63, 350),
            "life-size print held close": (63, 250),
        }
        tilts = range(-55, 56, 11)
        for label, (eyes, distance) in cases.items():
            picture = self.flat_picture(eyes)
            poses = [
                head_pose(project(picture, yaw, pitch, roll, distance=distance, centre=(0, 0, 0)))
                for yaw in tilts
                for pitch in tilts
                for roll in (0, 25)
            ]
            poses = [pose for pose in poses if pose is not None]
            yaws = [pose.yaw for pose in poses]
            pitches = [pose.pitch for pose in poses]
            with self.subTest(case=label):
                self.assertGreater(len(poses), 200)
                # Even between the two most different tilts there is room to spare.
                self.assertLess(max(yaws) - min(yaws), 0.75 * TURN_YAW)
                self.assertLess(max(pitches) - min(pitches), TURN_UP)


class ChallengeRuleTests(SimpleTestCase):
    FRONT = HeadPose(0.0, 0.6)
    LEFT = HeadPose(0.25, 0.6)
    RIGHT = HeadPose(-0.25, 0.6)
    UP = HeadPose(0.0, 0.4)

    def challenge(self, steps=None, turns=2):
        state = liveness.new_challenge(
            student_id=1, mode="check_in", pose=self.FRONT, distance=0.5, turns=turns, now=1000.0
        )
        if steps:
            state["steps"] = list(steps)
        return state

    def test_order_is_random_and_returns_to_the_front_after_every_turn(self):
        seen = {tuple(self.challenge()["steps"]) for _ in range(300)}
        self.assertEqual(len(seen), 6)
        for steps in seen:
            self.assertEqual((steps[1], steps[3]), ("front", "front"))
            self.assertNotEqual(steps[0], steps[2])
        self.assertEqual(len(self.challenge(turns=3)["steps"]), 6)

    def test_complete_sequence_passes(self):
        state = self.challenge(["left", "front", "up", "front"])
        outcomes = [
            liveness.advance(state, pose=pose, distance=0.7) for pose in (self.LEFT, self.FRONT, self.UP, self.FRONT)
        ]
        self.assertEqual(outcomes, ["continue", "continue", "continue", "passed"])
        self.assertEqual(len(state["distances"]), 5)

    def test_a_still_picture_never_advances(self):
        state = self.challenge()
        for _ in range(50):
            self.assertEqual(liveness.advance(state, pose=self.FRONT, distance=0.1), "continue")
        self.assertEqual(state["index"], 0)

    def test_wrong_way_needs_two_frames_in_a_row(self):
        state = self.challenge(["left", "front", "up", "front"])
        self.assertEqual(liveness.advance(state, pose=self.RIGHT, distance=0.7), "continue")
        self.assertEqual(liveness.advance(state, pose=self.FRONT, distance=0.7), "continue")
        self.assertEqual(liveness.advance(state, pose=self.RIGHT, distance=0.7), "continue")
        self.assertEqual(liveness.advance(state, pose=self.UP, distance=0.7), "wrong_way")

    def test_still_turned_while_asked_to_look_straight_is_not_wrong(self):
        state = self.challenge(["left", "front", "up", "front"])
        for _ in range(5):
            self.assertEqual(liveness.advance(state, pose=self.LEFT, distance=0.7), "continue")
        self.assertEqual(state["index"], 1)

    def test_expiry(self):
        state = self.challenge()
        self.assertFalse(liveness.is_expired(state, now=1010, timeout=25))
        self.assertTrue(liveness.is_expired(state, now=1026, timeout=25))
        self.assertTrue(liveness.is_expired(state, now=900, timeout=25))  # clock went backwards

    def test_match_score_scale(self):
        self.assertEqual(liveness.match_score([0.0], 1.128), 100)
        self.assertEqual(liveness.match_score([1.128], 1.128), 50)
        self.assertEqual(liveness.match_score([0.5, 0.7], 1.2), 75)


class KioskLivenessTests(KioskTestCase):
    def test_a_still_photo_is_refused_and_cannot_be_confirmed(self):
        first = self.recognize().json()
        self.assertEqual(first["status"], "challenge")
        self.assertNotIn(self.student.name, str(first))
        self.assertNotIn("token", str(first))
        challenge = first["challenge"]["id"]
        for _ in range(10):
            data = self.recognize(challenge=challenge).json()
            self.assertEqual((data["status"], data["challenge"]["step"]), ("challenge", 1))
        with mock.patch("app1.views.kiosk.time.time", return_value=10**10):
            data = self.recognize(challenge=challenge).json()
        self.assertEqual((data["status"], data["reason"]), ("liveness_failed", "timed_out"))
        self.assertIn("Nothing was recorded", data["message"])
        self.assertEqual(Attendance.objects.count(), 0)

    def test_the_browser_only_learns_the_current_step(self):
        data = self.recognize().json()["challenge"]
        self.assertEqual(set(data), {"id", "pose", "instruction", "step", "steps"})
        self.assertNotIn(self.client.session["kiosk_challenge"]["steps"], list(data.values()))

    def test_wrong_direction_fails(self):
        data = self.recognize().json()
        wrong = {"left": "right", "right": "up", "up": "left"}[data["challenge"]["pose"]]
        FakeFaceEngine.pose = wrong
        self.assertEqual(self.recognize(challenge=data["challenge"]["id"]).json()["status"], "challenge")
        data = self.recognize(challenge=data["challenge"]["id"]).json()
        self.assertEqual((data["status"], data["reason"]), ("liveness_failed", "wrong_way"))

    def test_another_person_cannot_do_the_head_turns(self):
        make_student(name="Helper", colour=BLUE)
        data = self.recognize().json()
        FakeFaceEngine.pose = data["challenge"]["pose"]
        data = self.recognize(colour=BLUE, challenge=data["challenge"]["id"]).json()
        self.assertEqual((data["status"], data["reason"]), ("liveness_failed", "person_changed"))

    def test_an_unknown_helper_makes_no_progress(self):
        data = self.recognize().json()
        FakeFaceEngine.pose = data["challenge"]["pose"]
        data = self.recognize(colour=BLUE, challenge=data["challenge"]["id"]).json()
        self.assertEqual((data["status"], data["challenge"]["step"]), ("challenge", 1))
        self.assertIn("not recognised", data["message"])

    def test_must_start_from_the_front(self):
        FakeFaceEngine.pose = "left"
        data = self.recognize().json()
        self.assertEqual((data["status"], data["reason"]), ("unsuitable", "not_frontal"))

    def test_missing_landmarks_cannot_start_a_check(self):
        FakeFaceEngine.override = lambda image: [
            type(face)(box=face.box, score=face.score, embedding=face.embedding) for face in one_face(image)
        ]
        self.assertEqual(self.recognize().json()["reason"], "not_frontal")

    def test_restart_or_mode_change_begins_again(self):
        data = self.recognize().json()
        FakeFaceEngine.pose = data["challenge"]["pose"]
        data = self.recognize(challenge=data["challenge"]["id"]).json()
        self.assertEqual(data["challenge"]["step"], 2)
        FakeFaceEngine.pose = "front"
        for extra in ({"challenge": "made-up"}, {"challenge": data["challenge"]["id"], "mode": "check_out"}, {}):
            with self.subTest(extra=extra):
                self.assertEqual(self.recognize(**extra).json()["challenge"]["step"], 1)

    def test_person_who_leaves_is_not_counted_as_a_failure(self):
        challenge = self.recognize().json()["challenge"]["id"]
        FakeFaceEngine.override = lambda image: []
        with mock.patch("app1.views.kiosk.time.time", return_value=10**10):
            self.assertEqual(self.recognize(challenge=challenge).json()["status"], "unsuitable")
        FakeFaceEngine.override = None
        self.assertEqual(self.recognize().json()["status"], "challenge")

    def fail_once(self):
        challenge = self.recognize().json()["challenge"]["id"]
        with mock.patch("app1.views.kiosk.time.time", return_value=10**10):
            self.assertEqual(self.recognize(challenge=challenge).json()["status"], "liveness_failed")

    @override_settings(KIOSK_LIVENESS_MAX_FAILURES=2)
    def test_repeated_failures_lock_the_student_at_the_kiosk(self):
        self.fail_once()
        self.fail_once()
        self.assertEqual(self.recognize().json()["status"], "locked")
        make_student(name="Someone Else", colour=BLUE)
        self.assertEqual(self.recognize(colour=BLUE).json()["status"], "challenge")

    @override_settings(KIOSK_LIVENESS_MAX_FAILURES=2)
    def test_success_clears_earlier_failures(self):
        self.fail_once()
        self.assertEqual(self.pass_check()["status"], "candidate")
        self.fail_once()
        self.assertEqual(self.recognize().json()["status"], "challenge")

    def test_candidate_after_the_check_has_a_combined_score(self):
        candidate = self.pass_check()["candidate"]
        self.assertEqual((candidate["score"], candidate["frames"]), (100, 5))
        self.confirm(candidate["token"])
        details = AuditEvent.objects.get(action="check_in").details
        self.assertEqual(details["match_score"], 100)
        self.assertEqual(len(details["head_turns"]), 2)

    def test_tokens_from_before_the_check_existed_are_refused(self):
        old = signing.dumps({"student": self.student.pk, "user": self.staff.pk, "mode": "check_in", "distance": 0.1},
                            salt="app1.kiosk.candidate")
        self.assertEqual(self.confirm(old).json()["status"], "invalid_token")
        self.assertEqual(Attendance.objects.count(), 0)

    def test_student_enrolled_with_one_front_photo_still_works(self):
        self.assertEqual(list(self.student.embeddings.values_list("pose", flat=True)), ["front"])
        self.assertEqual(self.pass_check()["status"], "candidate")

    def test_session_holds_no_face_data(self):
        self.recognize()
        state = Session.objects.get().get_decoded()["kiosk_challenge"]
        self.assertEqual(
            set(state), {"id", "student", "mode", "steps", "index", "started", "baseline", "wrong", "distances"}
        )

    def test_anonymous_cannot_reach_the_check(self):
        self.client.logout()
        self.assertEqual(self.recognize(colour=RED).status_code, 401)
        self.assertEqual(self.client.get(reverse("kiosk-recognize")).status_code, 405)
