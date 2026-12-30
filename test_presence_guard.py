"""Offline unit tests for core.presence_guard (no webcam required).

Run:  python test_presence_guard.py
"""
import unittest
import numpy as np

from core.presence_guard import PresenceWatcher, classify_presence, detect_valid_faces
from security.biometric_auth import FaceDetection, l2_normalize


def _det(x1, y1, x2, y2, conf=0.92, tag=1.0):
    kps = np.array(
        [
            [x1 + tag, y1 + 10.0],
            [x2 - 10.0, y1 + 10.0],
            [0.5 * (x1 + x2), 0.5 * (y1 + y2)],
            [x1 + 12.0, y2 - 10.0],
            [x2 - 12.0, y2 - 10.0],
        ],
        dtype=np.float32,
    )
    return FaceDetection(
        bbox=np.array([x1, y1, x2, y2], dtype=np.float32),
        confidence=conf,
        kps=kps,
    )


class _FakeSCRFD:
    def __init__(self, detections):
        self._detections = detections

    def detect(self, frame):
        return list(self._detections)


class _FakeEmbedder:
    def embed(self, frame, kps):
        # Use kps[0, 0] marker to separate owner vs stranger embeddings cleanly
        val = 1.0 if kps[0, 0] >= 15.0 else -1.0
        vec = np.zeros((512,), dtype=np.float32)
        vec[0] = val
        return l2_normalize(vec)


class _FakeSpoof:
    def __init__(self, is_real=True, live_prob=0.95):
        self.is_real = is_real
        self.live_prob = live_prob

    def predict(self, frame, bbox):
        return {"is_real_class": self.is_real, "live_prob": self.live_prob}


def _make_watcher(walkaway_sec=45, surfer_autolock=False):
    return PresenceWatcher(
        base_dir=".",
        profile_path="nonexistent_profile.enc",
        is_enabled=lambda: True,
        is_busy=lambda: False,
        acquire_cam_mutex=lambda: True,
        release_cam_mutex=lambda: None,
        open_cam=lambda: None,
        get_walkaway_sec=lambda: walkaway_sec,
        get_surfer_autolock=lambda: surfer_autolock,
        get_idle_sec=lambda: 0.0,
        on_walkaway=lambda s: None,
        on_surfer=lambda f, c, l, s=None: None,
        on_stranger=lambda f, s=None: None,
    )


class TestDetectAndClassify(unittest.TestCase):
    def test_detect_valid_faces_filters_small_low_conf_and_skewed(self):
        det = _FakeSCRFD([
            _det(10, 10, 30, 30, conf=0.95),     # too small (20x20)
            _det(10, 10, 190, 60, conf=0.95),    # aspect ratio 3.6 -> invalid
            _det(40, 40, 140, 160, conf=0.30),   # low confidence
            _det(50, 50, 130, 150, conf=0.91),   # valid (80x100)
        ])
        frame = np.zeros((240, 320, 3), dtype="uint8")
        faces = detect_valid_faces(det, frame)
        self.assertEqual(len(faces), 1)

    def test_classify_absent_and_surfer(self):
        frame = np.zeros((240, 320, 3), dtype="uint8")
        r_abs = classify_presence(_FakeSCRFD([]), frame)
        self.assertEqual(r_abs["status"], "absent")

        r_surf = classify_presence(
            _FakeSCRFD([_det(10, 10, 90, 100), _det(150, 20, 230, 110)]),
            frame,
        )
        self.assertEqual(r_surf["status"], "surfer")
        self.assertEqual(r_surf["face_count"], 2)

    def test_classify_owner_vs_stranger_and_spoof(self):
        frame = np.zeros((240, 320, 3), dtype="uint8")
        rec = _FakeEmbedder()
        ref = np.zeros((1, 512), dtype=np.float32)
        ref[0, 0] = 1.0
        centroid = ref[0]

        owner_res = classify_presence(
            _FakeSCRFD([_det(10, 10, 100, 110, tag=10.0)]),
            frame,
            rec,
            ref,
            centroid,
            anti_spoof=_FakeSpoof(is_real=True, live_prob=0.94),
        )
        self.assertEqual(owner_res["status"], "owner")

        stranger_res = classify_presence(
            _FakeSCRFD([_det(10, 10, 100, 110, tag=1.0)]),
            frame,
            rec,
            ref,
            centroid,
            anti_spoof=_FakeSpoof(is_real=True, live_prob=0.94),
        )
        self.assertEqual(stranger_res["status"], "stranger")

        spoof_res = classify_presence(
            _FakeSCRFD([_det(10, 10, 100, 110, tag=10.0)]),
            frame,
            rec,
            ref,
            centroid,
            anti_spoof=_FakeSpoof(is_real=False, live_prob=0.12),
        )
        self.assertEqual(spoof_res["status"], "stranger")
        self.assertEqual(spoof_res["reason"], "spoof_detected")


class TestEvaluateProbe(unittest.TestCase):
    def test_walkaway_requires_idle_and_duration(self):
        w = _make_watcher(walkaway_sec=30)
        self.assertIsNone(w.evaluate_probe([{"status": "absent"}], now=100.0, win_idle_s=2.0))
        self.assertIsNone(w.absent_since)

        self.assertIsNone(w.evaluate_probe([{"status": "absent"}], now=110.0, win_idle_s=10.0))
        self.assertEqual(w.absent_since, 110.0)

        self.assertIsNone(w.evaluate_probe([{"status": "absent"}], now=135.0, win_idle_s=35.0))

        act = w.evaluate_probe([{"status": "absent"}], now=140.0, win_idle_s=40.0)
        self.assertEqual(act, {"action": "walkaway", "seconds": 30})
        self.assertIsNone(w.absent_since)

    def test_owner_resets_absent_timer(self):
        w = _make_watcher(walkaway_sec=30)
        w.evaluate_probe([{"status": "absent"}], now=100.0, win_idle_s=12.0)
        self.assertEqual(w.absent_since, 100.0)
        self.assertIsNone(w.evaluate_probe([{"status": "owner"}], now=115.0, win_idle_s=20.0))
        self.assertIsNone(w.absent_since)

    def test_surfer_requires_two_frames_and_respects_cooldown(self):
        w = _make_watcher()
        self.assertIsNone(w.evaluate_probe([{"status": "surfer", "face_count": 2}], now=100.0, win_idle_s=0.0))
        act = w.evaluate_probe(
            [{"status": "surfer", "face_count": 2}, {"status": "surfer", "face_count": 2}],
            now=100.0,
            win_idle_s=0.0,
        )
        self.assertIsNotNone(act)
        self.assertEqual(act["action"], "surfer")
        self.assertEqual(act["count"], 2)

        self.assertIsNone(
            w.evaluate_probe(
                [{"status": "surfer", "face_count": 2}, {"status": "surfer", "face_count": 2}],
                now=120.0,
                win_idle_s=0.0,
            )
        )
        act2 = w.evaluate_probe(
            [{"status": "surfer", "face_count": 2}, {"status": "surfer", "face_count": 2}],
            now=150.0,
            win_idle_s=0.0,
        )
        self.assertEqual(act2["action"], "surfer")

    def test_stranger_requires_two_frames_and_single_does_not_mark_absent(self):
        w = _make_watcher(walkaway_sec=30)
        self.assertIsNone(w.evaluate_probe([{"status": "stranger"}], now=100.0, win_idle_s=20.0))
        self.assertIsNone(w.absent_since)

        act = w.evaluate_probe([{"status": "stranger"}, {"status": "stranger"}], now=105.0, win_idle_s=25.0)
        self.assertEqual(act["action"], "stranger")


if __name__ == "__main__":
    unittest.main(verbosity=2)
