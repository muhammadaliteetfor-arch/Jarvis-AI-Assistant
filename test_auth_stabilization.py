"""Offline stabilization tests for fail-closed single-owner biometric auth.

Verifies:
- Empty/corrupt frames fail closed without crashing
- Runtime inference exceptions fail closed without crashing
- Missing/corrupted/mismatched saved embedding metadata fails closed with --enroll hint
- Concurrent verify_from_camera() calls serialize via camera lock and always release camera
- Camera disconnect and transient empty frames are bounded (no hang / infinite loop)
- PresenceWatcher reuses shared model instances (no duplicate ONNX sessions)
- Duplicate verify_denied audit entries are eliminated

Run:  python test_auth_stabilization.py
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import numpy as np

from core.presence_guard import PresenceWatcher, classify_presence
from security.biometric_auth import (
    BiometricAuthenticator,
    BiometricSecurityError,
    EncryptedEmbeddingStore,
    FaceDetection,
    assess_stage_a,
    l2_normalize,
)
from security.config import BiometricConfig


class _MemKeyring:
    def __init__(self) -> None:
        self._data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str):
        return self._data.get((service, account))

    def set_password(self, service: str, account: str, password: str) -> None:
        self._data[(service, account)] = password


class _DummyDet:
    def __init__(self, dets=None, exc=None):
        self._dets = dets or []
        self._exc = exc

    def detect(self, frame):
        if self._exc is not None:
            raise self._exc
        return list(self._dets)


class _DummySpoof:
    def __init__(self, res=None, exc=None):
        self._res = res or {
            "pred_class": 1,
            "is_real_class": True,
            "live_prob": 0.95,
            "print_prob": 0.02,
            "replay_prob": 0.03,
            "v2_live_prob": 0.95,
            "v1se_live_prob": 0.95,
        }
        self._exc = exc

    def predict(self, frame, bbox):
        if self._exc is not None:
            raise self._exc
        return dict(self._res)


class _DummyLandmark:
    def __init__(self, exc=None):
        self._exc = exc

    def predict(self, frame, bbox):
        if self._exc is not None:
            raise self._exc
        pts = np.zeros((106, 2), dtype=np.float32)
        pts[35] = [100, 100]
        pts[39] = [130, 100]
        pts[40] = [115, 92]
        pts[41] = [110, 92]
        pts[42] = [120, 92]
        pts[33] = [115, 108]
        pts[36] = [110, 108]
        pts[37] = [120, 108]
        pts[93] = [200, 100]
        pts[89] = [170, 100]
        pts[94] = [185, 92]
        pts[95] = [180, 92]
        pts[96] = [190, 92]
        pts[87] = [185, 108]
        pts[90] = [180, 108]
        pts[91] = [190, 108]
        return pts


class _DummyArcFace:
    def __init__(self, vec=None, exc=None):
        self._vec = vec
        self._exc = exc

    def embed(self, frame, kps):
        if self._exc is not None:
            raise self._exc
        if self._vec is not None:
            return self._vec
        v = np.zeros((512,), dtype=np.float32)
        v[0] = 1.0
        return l2_normalize(v)


def _valid_frame(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = np.full((320, 320, 3), 120, dtype=np.uint8)
    noise = rng.integers(-40, 40, size=(320, 320, 3), dtype=np.int16)
    return np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def _face_det() -> FaceDetection:
    kps = np.array(
        [
            [120.0, 130.0],
            [200.0, 130.0],
            [160.0, 165.0],
            [130.0, 200.0],
            [190.0, 200.0],
        ],
        dtype=np.float32,
    )
    return FaceDetection(
        bbox=np.array([80.0, 80.0, 240.0, 240.0], dtype=np.float32),
        confidence=0.95,
        kps=kps,
    )


class _FakeCap:
    def __init__(self, reads, delay_s: float = 0.0):
        self._reads = list(reads)
        self._idx = 0
        self._delay_s = delay_s
        self.released = False

    def read(self):
        if self._delay_s > 0:
            time.sleep(self._delay_s)
        if self._idx >= len(self._reads):
            return False, None
        val = self._reads[self._idx]
        self._idx += 1
        return val

    def release(self):
        self.released = True


class TestAuthStabilization(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.kr = _MemKeyring()
        self.cfg = BiometricConfig(
            profile_path=os.path.join(self.tmp.name, "owner_biometrics.enc"),
            audit_log_path=os.path.join(self.tmp.name, "biometric_audit.jsonl"),
            lockout_state_path=os.path.join(self.tmp.name, "lockout_state.json"),
            consensus_frames=3,
            verify_timeout_s=5.0,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_auth(self, scrfd=None, spoof=None, landmark=None, arcface=None) -> BiometricAuthenticator:
        return BiometricAuthenticator(
            cfg=self.cfg,
            base_dir=self.tmp.name,
            keyring_backend=self.kr,
            scrfd=scrfd or _DummyDet([_face_det()]),
            anti_spoof=spoof or _DummySpoof(),
            landmark_est=landmark or _DummyLandmark(),
            arcface=arcface or _DummyArcFace(),
            verify_checksums=False,
        )

    def test_empty_and_corrupt_frames_fail_closed_without_crash(self):
        det = _DummyDet([_face_det()])
        for bad in (None, np.array([], dtype=np.uint8), np.zeros((10, 10), dtype=np.uint8), np.zeros((200, 200, 3), dtype=np.float32)):
            res = assess_stage_a(bad, det, self.cfg, frame_guard=None)
            self.assertFalse(res.passed)
            self.assertEqual(res.reason, "invalid_frame")

        cls_bad = classify_presence(det, np.array([], dtype=np.uint8))
        self.assertEqual(cls_bad["status"], "absent")

    def test_inference_exceptions_fail_closed(self):
        auth = self._make_auth(
            scrfd=_DummyDet(exc=RuntimeError("onnx det crash")),
        )
        owner = np.zeros((3, 512), dtype=np.float32)
        owner[:, 0] = 1.0
        auth.store.save_profile("Owner", owner)

        res = auth.verify_from_frames([_valid_frame(1)], challenge="turn_left")
        self.assertFalse(res.unlocked)
        self.assertEqual(res.reason, "detector_error")

        # Anti-spoof exception also fails closed cleanly
        auth2 = self._make_auth(spoof=_DummySpoof(exc=RuntimeError("onnx spoof crash")))
        auth2.store.save_profile("Owner", owner)
        res2 = auth2.verify_from_frames([_valid_frame(2)], challenge="turn_left")
        self.assertFalse(res2.unlocked)
        self.assertEqual(res2.stage, "B")
        self.assertEqual(res2.reason, "liveness_error")

    def test_mismatched_model_metadata_fails_closed_with_reenroll_hint(self):
        store = EncryptedEmbeddingStore(
            self.cfg.profile_path,
            service_name=self.cfg.keyring_service,
            account_name=self.cfg.keyring_account,
            keyring_backend=self.kr,
        )
        key = store._get_key(create_if_missing=True)
        bad_payload = {
            "version": 1,
            "owner_name": "Owner",
            "model_id": "legacy_sface",
            "embedding_dim": 128,
            "created_utc": "2026-01-01T00:00:00+00:00",
            "embeddings": [[0.1] * 128],
            "centroid": [0.1] * 128,
        }
        nonce = os.urandom(12)
        ct = AESGCM(key).encrypt(nonce, json.dumps(bad_payload).encode("utf-8"), store._AAD)
        with open(self.cfg.profile_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "version": 1,
                    "cipher": "AES-256-GCM",
                    "kdf": "os-keyring",
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                    "ciphertext": base64.b64encode(ct).decode("ascii"),
                },
                f,
            )
        with self.assertRaises(BiometricSecurityError) as ctx:
            store.load_profile()
        self.assertIn("--enroll", str(ctx.exception))

    def test_concurrent_verify_from_camera_serialized_and_releases_camera(self):
        auth = self._make_auth()
        owner = np.zeros((3, 512), dtype=np.float32)
        owner[:, 0] = 1.0
        auth.store.save_profile("Owner", owner)

        caps: list[_FakeCap] = []
        started = threading.Event()

        def _fake_open(_idx=0):
            started.set()
            cap = _FakeCap([(True, _valid_frame(i)) for i in range(15)], delay_s=0.04)
            caps.append(cap)
            return cap

        results: dict[str, object] = {}

        with patch("security.biometric_auth.open_camera", side_effect=_fake_open):
            t1 = threading.Thread(target=lambda: results.setdefault("r1", auth.verify_from_camera(max_frames=3)))
            t1.start()
            self.assertTrue(started.wait(timeout=2.0))
            r2 = auth.verify_from_camera(max_frames=3)
            t1.join(timeout=5.0)

        self.assertFalse(r2.unlocked)
        self.assertEqual(r2.reason, "camera_busy")
        self.assertEqual(len(caps), 1)
        self.assertTrue(caps[0].released)
        self.assertFalse(auth._cam_lock.locked())

    def test_camera_disconnect_is_bounded_and_releases_handle(self):
        auth = self._make_auth()
        owner = np.zeros((3, 512), dtype=np.float32)
        owner[:, 0] = 1.0
        auth.store.save_profile("Owner", owner)

        cap = _FakeCap([(False, None)] * 20)
        with patch("security.biometric_auth.open_camera", return_value=cap):
            res = auth.verify_from_camera(max_frames=20, max_empty_frames=3)

        self.assertFalse(res.unlocked)
        self.assertTrue(cap.released)
        self.assertFalse(auth._cam_lock.locked())

    def test_presence_watcher_reuses_shared_auth_models(self):
        auth = self._make_auth()
        watcher = PresenceWatcher(
            base_dir=self.tmp.name,
            profile_path=self.cfg.profile_path,
            is_enabled=lambda: True,
            is_busy=lambda: False,
            acquire_cam_mutex=lambda: True,
            release_cam_mutex=lambda: None,
            open_cam=lambda: None,
            get_walkaway_sec=lambda: 30,
            get_surfer_autolock=lambda: False,
            get_idle_sec=lambda: 0.0,
            on_walkaway=lambda s: None,
            on_surfer=lambda *a, **k: None,
            on_stranger=lambda *a, **k: None,
            cfg=self.cfg,
            shared_auth=auth,
        )
        self.assertIs(watcher._det, auth.scrfd)
        self.assertIs(watcher._rec, auth.arcface)
        self.assertIs(watcher._spoof, auth.anti_spoof)
        self.assertIs(watcher._store, auth.store)

    def test_verify_denied_audit_logged_once_on_spoof(self):
        auth = self._make_auth(
            spoof=_DummySpoof(
                res={
                    "pred_class": 0,
                    "is_real_class": False,
                    "live_prob": 0.10,
                    "print_prob": 0.85,
                    "replay_prob": 0.05,
                    "v2_live_prob": 0.10,
                    "v1se_live_prob": 0.10,
                }
            )
        )
        owner = np.zeros((3, 512), dtype=np.float32)
        owner[:, 0] = 1.0
        auth.store.save_profile("Owner", owner)

        res = auth.verify_from_frames([_valid_frame(1)], challenge="turn_left")
        self.assertFalse(res.unlocked)
        self.assertEqual(res.reason, "spoof_detected")
        denied_events = [e for e in auth.audit.read_recent(limit=20) if e["event"] == "verify_denied"]
        self.assertEqual(len(denied_events), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
