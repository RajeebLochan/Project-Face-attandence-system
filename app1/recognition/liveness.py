"""Real-person check: a random sequence of head turns, judged on the server.

A single frame cannot tell a person from a picture of that person, so the kiosk asks for
head turns in an order that is chosen at random for every attempt, for example
"left, straight, up, straight". A flat picture (phone, tablet, print) cannot follow, because
its nose never moves relative to its eyes and mouth (see ``pose``).

This module holds only the rules. ``views.kiosk`` keeps the state in the server-side session,
so the browser can neither read the full sequence nor skip a step.

What it does NOT stop: a video, a live video call or a set of side-on pictures that happens to
follow the requested order, and three-dimensional masks. A staff member still confirms.
"""

import secrets

from .pose import FRONT, LEFT, RIGHT, TURNS, UP, HeadPose, direction

CONTINUE, PASSED, WRONG_WAY, TIMED_OUT = "continue", "passed", "wrong_way", "timed_out"

# A looping video would pass sooner or later if wrong turns were ignored. Two frames in a
# row are needed so that one badly placed landmark does not fail a real person.
WRONG_FRAMES_TO_FAIL = 2

INSTRUCTIONS = {
    FRONT: "Look straight at the camera.",
    LEFT: "Turn your head slowly to your left.",
    RIGHT: "Turn your head slowly to your right.",
    UP: "Lift your chin and look up.",
}
_random = secrets.SystemRandom()


def new_challenge(*, student_id, mode, pose, distance, turns, now):
    """State for a new attempt (JSON-serialisable; holds no image and no face template)."""
    steps = []
    for turn in _random.sample(TURNS, turns):
        steps += [turn, FRONT]
    return {
        "id": secrets.token_hex(8),
        "student": student_id,
        "mode": mode,
        "steps": steps,
        "index": 0,
        "started": now,
        "baseline": [pose.yaw, pose.pitch],
        "wrong": 0,
        "distances": [distance],
    }


def expected(state):
    return state["steps"][state["index"]]


def is_expired(state, *, now, timeout):
    return not 0 <= now - state["started"] <= timeout


def advance(state, *, pose, distance):
    """Judge one frame of the right person. Updates ``state`` and returns the outcome."""
    seen = direction(pose, HeadPose(*state["baseline"]))
    wanted = expected(state)
    if seen == wanted:
        state["distances"].append(distance)
        state["wrong"] = 0
        state["index"] += 1
        return PASSED if state["index"] == len(state["steps"]) else CONTINUE
    if wanted != FRONT and seen in TURNS:
        state["wrong"] += 1
        if state["wrong"] >= WRONG_FRAMES_TO_FAIL:
            return WRONG_WAY
    else:
        state["wrong"] = 0
    return CONTINUE


def match_score(distances, threshold):
    """Combine the distances of all accepted frames into 0-100, where 50 is the match limit.

    This is a readable scale, NOT a probability: that would need calibration on real people.
    """
    mean = sum(distances) / len(distances)
    return max(0, min(100, round(100 * (1 - mean / (2 * threshold)))))
