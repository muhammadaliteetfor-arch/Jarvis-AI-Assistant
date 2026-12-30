"""Comprehensive unit & mocked security tests for security.biometric_auth and session gating.

Run:  python test_biometric_auth.py
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

import numpy as np

from core.agent_tools import _exec_tool
from core.laptop_ops import create_file_smart
from core.permissions import PermissionPolicy
from core.privacy import is_sensitive_path
from security.biometric_auth import (
    ActiveChallengeSession,
    ArcFaceEmbedder,
    BiometricAuthenticator,
    BiometricSessionManager,
    EncryptedEmbeddingStore,
    FaceDetection,
    Landmark106Estimator,
    LockoutManager,
    ModelIntegrityError,
    PassiveAntiSpoofEnsemble,
    SCRFDDetector,
    SecurityAuditLogger,
    SessionLockedError,
    assess_stage_a,
    compute_pose_metrics,
    crop_anti_spoof,
    diagnose_frames,
    l2_normalize,
    main as biometric_cli_main,
    select_onnx_providers,
    verify_model_checksums,
)
from security.calibrate import calibrate_from_scores, format_calibration_table
from security.config import BiometricConfig, load_biometric_config


class _MemoryKeyring:
    """Thread-safe in-memory keyring stub for offline tests."""

    def __init__(self) -> None:
        self._data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str):
        return self._data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self._data.pop((service, username), None)


def _sharp_frame(seed: int = 0, w: int = 480, h: int = 360) -> np.ndarray:
    """Create a deterministic high-frequency well-lit synthetic BGR frame."""
    rng = np.random.default_rng(seed)
    base = np.zeros((h, w, 3), dtype=np.uint8)
    # Checkerboard high-frequency texture across the whole face box for sharp Laplacian variance
    yy, xx = np.mgrid[0:h, 0:w]
    pattern = (((xx // 4) + (yy // 4)) % 2) * 80 + 85
    base[:, :, 0] = pattern
    base[:, :, 1] = pattern
    base[:, :, 2] = pattern
    noise = rng.integers(0, 12, size=(h, w, 3), dtype=np.uint8)
    return np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def _frontal_kps(dx: float = 0.0, dy_nose: float = 0.0, cx: float = 240.0, cy: float = 180.0) -> np.ndarray:
    return np.array(
        [
            [cx - 35.0, cy - 25.0],
            [cx + 35.0, cy - 25.0],
            [cx + dx, cy + 5.0 + dy_nose],
            [cx - 25.0, cy + 35.0],
            [cx + 25.0, cy + 35.0],
        ],
        dtype=np.float32,
    )


def _landmarks_106(ear: float = 0.30) -> np.ndarray:
    pts = np.zeros((106, 2), dtype=np.float32)
    # Left eye: outer=35, inner=39, upper=[41,40,42], lower=[36,33,37]
    pts[35] = [190.0, 155.0]
    pts[39] = [210.0, 155.0]
    half_v_l = 10.0 * ear
    for idx in (41, 40, 42):
        pts[idx] = [200.0, 155.0 - half_v_l]
    for idx in (36, 33, 37):
        pts[idx] = [200.0, 155.0 + half_v_l]
    # Right eye: inner=89, outer=93, upper=[95,94,96], lower=[90,87,91]
    pts[89] = [270.0, 155.0]
    pts[93] = [290.0, 155.0]
    half_v_r = 10.0 * ear
    for idx in (95, 94, 96):
        pts[idx] = [280.0, 155.0 - half_v_r]
    for idx in (90, 87, 91):
        pts[idx] = [280.0, 155.0 + half_v_r]
    return pts


class _MockClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += dt
        return self.t


class _MockSCRFD:
    def __init__(self) -> None:
        self.calls = 0
        self.per_call: list[list[FaceDetection]] = []
        self.default = [
            FaceDetection(
                bbox=np.array([140.0, 80.0, 340.0, 290.0], dtype=np.float32),
                confidence=0.95,
                kps=_frontal_kps(),
            )
        ]

    def detect(self, frame_bgr):
        idx = self.calls
        self.calls += 1
        if idx < len(self.per_call):
            return self.per_call[idx]
        return list(self.default)


class _MockSpoof:
    def __init__(self) -> None:
        self.calls = 0
        self.per_call: list[dict] = []
        self.default = {
            "pred_class": 1,
            "is_real_class": True,
            "live_prob": 0.96,
            "print_prob": 0.02,
            "replay_prob": 0.02,
            "v2_live_prob": 0.95,
            "v1se_live_prob": 0.97,
            "avg_probs": [0.02, 0.96, 0.02],
        }

    def predict(self, frame_bgr, bbox):
        idx = self.calls
        self.calls += 1
        if idx < len(self.per_call):
            return self.per_call[idx]
        return dict(self.default)


class _MockLandmark106:
    def __init__(self) -> None:
        self.calls = 0
        self.ears: list[float] = []

    def predict(self, frame_bgr, bbox):
        idx = self.calls
        self.calls += 1
        ear = self.ears[idx] if idx < len(self.ears) else 0.30
        return _landmarks_106(ear=ear)


class _MockArcFace:
    def __init__(self, embedding: np.ndarray | None = None) -> None:
        self.calls = 0
        if embedding is None:
            v = np.zeros((512,), dtype=np.float32)
            v[0] = 1.0
            embedding = l2_normalize(v)
        self.embedding = embedding

    def embed(self, frame_bgr, kps5):
        self.calls += 1
        return self.embedding.copy()


class _FakeORTInput:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeORTSession:
    def __init__(self, output: np.ndarray) -> None:
        self._out = output

    def get_inputs(self):
        return [_FakeORTInput("input")]

    def run(self, _outputs, _inputs):
        return [self._out]


class TestBiometricAuthSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="jarvis_bio_test_")
        self.keyring = _MemoryKeyring()
        self.clock = _MockClock(1000.0)
        self.owner_vec = np.zeros((512,), dtype=np.float32)
        self.owner_vec[0] = 1.0
        self.owner_vec = l2_normalize(self.owner_vec)

        self.cfg = BiometricConfig(
            profile_path=os.path.join(self.tmp, "owner_biometrics.enc"),
            audit_log_path=os.path.join(self.tmp, "biometric_audit.jsonl"),
            lockout_state_path=os.path.join(self.tmp, "lockout_state.json"),
            consensus_frames=5,
            consensus_window_s=2.0,
            challenge_timeout_s=4.5,
            lockout_base_failures=3,
            lockout_base_s=15.0,
            lockout_max_s=900.0,
            session_ttl_s=120.0,
            session_idle_timeout_s=30.0,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_auth(
        self,
        scrfd=None,
        spoof=None,
        lm=None,
        arcface=None,
        enroll_owner: bool = True,
    ) -> BiometricAuthenticator:
        auth = BiometricAuthenticator(
            cfg=self.cfg,
            base_dir=self.tmp,
            keyring_backend=self.keyring,
            clock=self.clock,
            wall_clock=self.clock,
            scrfd=scrfd or _MockSCRFD(),
            anti_spoof=spoof or _MockSpoof(),
            landmark_est=lm or _MockLandmark106(),
            arcface=arcface or _MockArcFace(self.owner_vec),
            verify_checksums=False,
        )
        if enroll_owner:
            auth.store.save_profile("Muhammad Ali", np.repeat(self.owner_vec[None, :], 4, axis=0))
        return auth

    def test_spoof_rejection_print_and_replay_blocks_arcface(self):
        # Test averaged softmax ensemble math directly first
        v2_sess = _FakeORTSession(np.array([[4.0, 0.2, 0.1]], dtype=np.float32))  # print attack
        v1_sess = _FakeORTSession(np.array([[0.2, 0.4, 3.8]], dtype=np.float32))  # replay attack
        ens = PassiveAntiSpoofEnsemble("", "", ["CPUExecutionProvider"], v2_session=v2_sess, v1se_session=v1_sess)
        sp_real = ens.predict(_sharp_frame(1), [100, 60, 260, 240])
        self.assertFalse(sp_real["is_real_class"])
        self.assertLess(sp_real["live_prob"], 0.5)

        spoof = _MockSpoof()
        spoof.per_call = [
            {"pred_class": 0, "is_real_class": False, "live_prob": 0.11, "print_prob": 0.87, "replay_prob": 0.02, "v2_live_prob": 0.10, "v1se_live_prob": 0.12},
        ]
        arc = _MockArcFace(self.owner_vec)
        lm = _MockLandmark106()
        auth = self._make_auth(spoof=spoof, lm=lm, arcface=arc)

        res = auth.verify_from_frames([_sharp_frame(1), _sharp_frame(2)], challenge="blink")
        self.assertFalse(res.unlocked)
        self.assertEqual(res.stage, "B")
        self.assertEqual(res.reason, "spoof_detected")
        # Fail-closed order guarantee: Stage C & Stage D never invoked!
        self.assertEqual(lm.calls, 0)
        self.assertEqual(arc.calls, 0)

    def test_multi_face_rejection_before_liveness_or_matching(self):
        scrfd = _MockSCRFD()
        f1 = FaceDetection(np.array([80, 60, 220, 220], dtype=np.float32), 0.96, _frontal_kps(cx=150, cy=140))
        f2 = FaceDetection(np.array([250, 60, 390, 220], dtype=np.float32), 0.92, _frontal_kps(cx=320, cy=140))
        scrfd.per_call = [[f1, f2]]
        spoof = _MockSpoof()
        arc = _MockArcFace(self.owner_vec)
        auth = self._make_auth(scrfd=scrfd, spoof=spoof, arcface=arc)

        res = auth.verify_from_frames([_sharp_frame(5)], challenge="blink")
        self.assertFalse(res.unlocked)
        self.assertEqual(res.stage, "A")
        self.assertEqual(res.reason, "multi_face")
        self.assertEqual(spoof.calls, 0)
        self.assertEqual(arc.calls, 0)

    def test_frozen_frame_black_frame_and_blur_rejection(self):
        # 1. Black frame rejected before SCRFD
        scrfd = _MockSCRFD()
        auth = self._make_auth(scrfd=scrfd)
        res_black = auth.verify_from_frames([np.zeros((360, 480, 3), dtype=np.uint8)], challenge="blink")
        self.assertFalse(res_black.unlocked)
        self.assertEqual(res_black.reason, "black_or_flat_frame")
        self.assertEqual(scrfd.calls, 0)

        # 2. Frozen/identical virtual feed hash check
        identical = _sharp_frame(7)
        arc = _MockArcFace(self.owner_vec)
        auth2 = self._make_auth(arcface=arc)
        res_freeze = auth2.verify_from_frames([identical, identical.copy()], challenge="blink")
        self.assertFalse(res_freeze.unlocked)
        self.assertEqual(res_freeze.stage, "A")
        self.assertEqual(res_freeze.reason, "frozen_feed")
        self.assertEqual(arc.calls, 0)

        # 3. Blurry frame (smooth low-frequency gradient across whole image: std > 16, Laplacian var < 45)
        yy, xx = np.mgrid[0:360, 0:480]
        smooth = (128.0 + 60.0 * np.sin(xx / 40.0)).clip(0, 255).astype(np.uint8)
        blur = np.repeat(smooth[:, :, None], 3, axis=2)
        res_blur = auth2.verify_from_frames([blur], challenge="blink")
        self.assertFalse(res_blur.unlocked)
        self.assertEqual(res_blur.stage, "A")
        self.assertEqual(res_blur.reason, "blurry_frame")

    def test_missing_or_tampered_model_checksum_fails_closed(self):
        cfg = BiometricConfig()
        # Copy real config with intentionally corrupted digest -> must fail closed immediately
        bad_models = dict(cfg.models)
        real_path = os.path.abspath(os.path.join(".", bad_models["scrfd"].path))
        if not os.path.isfile(real_path):
            self.skipTest("Local ONNX models not present on disk")
        from security.config import ModelSpec

        bad_models["scrfd"] = ModelSpec(
            path=real_path,
            sha256="0" * 64,
        )
        bad_cfg = BiometricConfig(
            models=bad_models,
            profile_path=os.path.join(self.tmp, "p.enc"),
            audit_log_path=os.path.join(self.tmp, "audit.jsonl"),
            lockout_state_path=os.path.join(self.tmp, "lockout.json"),
        )
        with self.assertRaises(ModelIntegrityError):
            verify_model_checksums(bad_cfg, base_dir=".")
        with self.assertRaises(ModelIntegrityError):
            BiometricAuthenticator(cfg=bad_cfg, base_dir=".", keyring_backend=self.keyring)

        # Missing weight file -> ModelIntegrityError
        missing_models = dict(cfg.models)
        missing_models["arcface"] = ModelSpec(path=os.path.join(self.tmp, "missing.onnx"), sha256="a" * 64)
        miss_cfg = BiometricConfig(
            models=missing_models,
            profile_path=os.path.join(self.tmp, "p2.enc"),
            audit_log_path=os.path.join(self.tmp, "audit2.jsonl"),
            lockout_state_path=os.path.join(self.tmp, "lockout2.json"),
        )
        with self.assertRaises(ModelIntegrityError):
            verify_model_checksums(miss_cfg, base_dir=self.tmp)

    def test_active_challenge_and_multiframe_consensus_unlock_and_impostor_denial(self):
        # Sequence for "blink":
        # frame 0: baseline EAR 0.30
        # frame 1: blink closed EAR 0.14
        # frame 2: reopen EAR 0.31 -> Challenge PASSES + frame counts as consensus 1/5
        # frames 3..6: 4 more live frames -> consensus 5/5 within 2.0s -> UNLOCK + session token issued!
        lm = _MockLandmark106()
        lm.ears = [0.30, 0.14, 0.31] + [0.30] * 10
        arc = _MockArcFace(self.owner_vec)
        auth = self._make_auth(lm=lm, arcface=arc)

        def _gen_frames(n: int):
            for i in range(n):
                self.clock.advance(0.15)
                yield _sharp_frame(100 + i)

        res = auth.verify_from_frames(_gen_frames(7), challenge="blink")
        self.assertTrue(res.unlocked)
        self.assertEqual(res.stage, "E")
        self.assertIsNotNone(res.session_token)
        self.assertTrue(auth.session_manager.authorize(res.session_token, action="test"))
        self.assertEqual(arc.calls, 5)  # Stage D only ran AFTER Stage C passed on frame 2 (frames 2..6)

        # Verify impostor embedding fails at Stage D and denies unlock
        imp_vec = np.zeros((512,), dtype=np.float32)
        imp_vec[1] = 1.0  # orthogonal (cos=0.0)
        imp_lm = _MockLandmark106()
        imp_lm.ears = [0.30, 0.14, 0.31] + [0.30] * 10
        auth_imp = self._make_auth(lm=imp_lm, arcface=_MockArcFace(l2_normalize(imp_vec)))
        res_imp = auth_imp.verify_from_frames((_sharp_frame(200 + i) for i in range(7)), challenge="blink")
        self.assertFalse(res_imp.unlocked)
        self.assertEqual(res_imp.stage, "D")
        self.assertEqual(res_imp.reason, "identity_mismatch")

    def test_slide_spoof_rejected_in_turn_challenge(self):
        scrfd = _MockSCRFD()
        # Shift bbox horizontally across frame > 38% of diagonal while keeping nose/eyes fixed (planar card slide)
        scrfd.per_call = [
            [FaceDetection(np.array([100, 80, 280, 260], dtype=np.float32), 0.95, _frontal_kps(cx=190, cy=170))],
            [FaceDetection(np.array([250, 80, 430, 260], dtype=np.float32), 0.95, _frontal_kps(cx=340, cy=170))],
        ]
        arc = _MockArcFace(self.owner_vec)
        auth = self._make_auth(scrfd=scrfd, arcface=arc)
        res = auth.verify_from_frames([_sharp_frame(301), _sharp_frame(302)], challenge="turn_left")
        self.assertFalse(res.unlocked)
        self.assertEqual(res.stage, "C")
        self.assertEqual(res.reason, "challenge_slide_spoof")
        self.assertEqual(arc.calls, 0)

    def test_encrypted_storage_no_plaintext_and_tamper_fails_closed(self):
        store = EncryptedEmbeddingStore(self.cfg.profile_path, keyring_backend=self.keyring)
        store.save_profile("Muhammad Ali", np.repeat(self.owner_vec[None, :], 3, axis=0))
        raw_disk = open(self.cfg.profile_path, "r", encoding="utf-8").read()
        data = json.loads(raw_disk)
        self.assertEqual(data["cipher"], "AES-256-GCM")
        self.assertNotIn("embeddings", raw_disk)
        self.assertNotIn("Muhammad Ali", raw_disk)

        prof = store.load_profile()
        self.assertEqual(prof.owner_name, "Muhammad Ali")
        self.assertEqual(prof.embeddings.shape, (3, 512))

        # Tamper ciphertext -> fail closed
        data["ciphertext"] = "AAAA" + data["ciphertext"][4:]
        with open(self.cfg.profile_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        with self.assertRaises(Exception):
            store.load_profile()

        # Verify sensitive path firewall covers new encrypted artifacts
        self.assertTrue(is_sensitive_path(self.cfg.profile_path))
        self.assertTrue(is_sensitive_path(self.cfg.audit_log_path))

    def test_exponential_lockout_backoff_and_tamper_lock_and_audit_no_images(self):
        lockout = LockoutManager(
            self.cfg.lockout_state_path,
            base_failures=3,
            base_s=10.0,
            max_s=100.0,
            keyring_backend=self.keyring,
            clock=self.clock,
        )
        self.assertEqual(lockout.record_failure("mismatch"), (1, 0.0))
        self.assertEqual(lockout.record_failure("mismatch"), (2, 0.0))
        c3, b3 = lockout.record_failure("spoof")
        self.assertEqual((c3, b3), (3, 10.0))
        self.assertTrue(lockout.is_locked())

        self.clock.advance(5.0)
        self.assertTrue(lockout.is_locked())
        c4, b4 = lockout.record_failure("spoof")
        self.assertEqual((c4, b4), (4, 20.0))

        # Tampering with lockout JSON fails closed into max penalty
        with open(self.cfg.lockout_state_path, "w", encoding="utf-8") as f:
            json.dump({"consecutive_failures": 0, "locked_until": 0.0, "hmac": "deadbeef"}, f)
        self.assertEqual(lockout.remaining_lockout_s(), 100.0)

        # Audit logger records numeric scores & strips forbidden binary/image/token fields
        audit = SecurityAuditLogger(self.cfg.audit_log_path)
        audit.log_event(
            "verify_denied",
            "B",
            "spoof_detected",
            scores={"spoof_live_prob": 0.12, "image": b"rawjpeg", "token": "secret"},
        )
        rows = audit.read_recent(5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["scores"], {"spoof_live_prob": 0.12})

    def test_session_token_gating_expiry_idle_and_manual_lock(self):
        from unittest.mock import patch

        audit = SecurityAuditLogger(self.cfg.audit_log_path)
        sess = BiometricSessionManager(ttl_s=60.0, idle_timeout_s=20.0, audit_logger=audit, clock=self.clock)
        perm = PermissionPolicy(workspace_dir=self.tmp)

        # Denied when locked
        self.assertFalse(sess.authorize(None, action="file_write"))
        ok_pre, msg_pre = create_file_smart(
            "blocked.txt",
            "hi",
            location_hint=self.tmp,
            project_dir=self.tmp,
            permission_policy=perm,
            session_manager=sess,
            session_token=None,
        )
        self.assertFalse(ok_pre)
        self.assertIn("blocked", msg_pre.lower())

        opened_urls = []
        ctx = {
            "project_dir": self.tmp,
            "permission_policy": perm,
            "session_manager": sess,
            "get_session_token": sess.current_token,
            "enforce_biometric_session": True,
            "open_url": lambda u: opened_urls.append(u),
        }
        res_locked = json.loads(_exec_tool("workspace_command", {"cmd": "git status"}, ctx))
        self.assertFalse(res_locked["ok"])
        self.assertEqual(res_locked["error"], "biometric_session_locked")

        res_app_locked = json.loads(
            _exec_tool("app_control", {"action": "open_url", "target": "https://example.com"}, ctx)
        )
        self.assertFalse(res_app_locked["ok"])
        self.assertEqual(res_app_locked["error"], "biometric_session_locked")
        self.assertEqual(opened_urls, [])

        res_file_locked = json.loads(
            _exec_tool("create_folder_or_file", {"kind": "file", "name": "blocked.txt", "content": "x"}, ctx)
        )
        self.assertFalse(res_file_locked["ok"])
        self.assertEqual(res_file_locked["error"], "biometric_session_locked")

        # Unlock with session token -> allowed
        tok = sess.issue_session("Muhammad Ali", {"cosine_max": 0.72})
        app_ok = _exec_tool("app_control", {"action": "open_url", "target": "https://example.com"}, ctx)
        self.assertIn("Opened https://example.com", app_ok)
        self.assertEqual(opened_urls, ["https://example.com"])
        with patch("core.laptop_ops.os.startfile", create=True):
            ok_post, path_post = create_file_smart(
                "allowed.txt",
                "secure",
                location_hint=self.tmp,
                project_dir=self.tmp,
                permission_policy=perm,
                session_manager=sess,
                session_token=tok,
            )
        self.assertTrue(ok_post, msg=path_post)
        self.assertEqual(os.path.dirname(os.path.abspath(path_post)), os.path.abspath(self.tmp))
        with self.assertRaises(SessionLockedError):
            sess.require_authorized("wrong-token", action="app_control")

        # Manual lock immediately revokes token
        sess.lock("manual_lock")
        self.assertFalse(sess.is_unlocked())
        self.assertFalse(sess.authorize(tok, action="file_write"))

        # Idle timeout re-locks automatically
        tok2 = sess.issue_session("Muhammad Ali")
        self.assertTrue(sess.authorize(tok2, action="touch", touch=False))
        self.clock.advance(25.0)
        self.assertFalse(sess.is_unlocked())
        self.assertFalse(sess.authorize(tok2, action="app_control"))

        # TTL expiration re-locks even if kept active
        tok3 = sess.issue_session("Muhammad Ali")
        self.clock.advance(15.0)
        self.assertTrue(sess.touch())
        self.clock.advance(50.0)  # total 65s > ttl 60s
        self.assertFalse(sess.is_unlocked())

    def test_real_onnx_models_checksum_and_inference_and_calibration(self):
        real_cfg = load_biometric_config(base_dir=".")
        if not all(os.path.isfile(real_cfg.resolve_path(spec.path, ".")) for spec in real_cfg.models.values()):
            self.skipTest("Local ONNX models not present on disk")
        paths = verify_model_checksums(real_cfg, base_dir=".")
        self.assertEqual(len(paths), 5)
        self.assertIn("CPUExecutionProvider", select_onnx_providers(prefer_cuda=False))

        # Threshold calibration report verification
        rep = calibrate_from_scores(
            genuine_scores=[0.62, 0.68, 0.74, 0.79],
            impostor_scores=[-0.05, 0.08, 0.14, 0.21, 0.26],
        )
        self.assertGreater(rep.separation_gap, 0.30)
        self.assertGreaterEqual(rep.recommended_threshold, 0.45)
        table = format_calibration_table(rep)
        self.assertIn("Separation gap", table)

        # CLI --status offline exit code 0 check
        rc = biometric_cli_main(["--base-dir", ".", "--status"])
        self.assertEqual(rc, 0)

    def test_crop_anti_spoof_edge_reflection_keeps_face_centered(self):
        frame = np.full((480, 640, 3), 20, dtype=np.uint8)
        # Off-center face near bottom-right corner where clamping used to slide & de-center
        bbox = [250.0, 240.0, 420.0, 450.0]
        cx, cy = 335, 345
        frame[cy - 6 : cy + 7, cx - 6 : cx + 7] = 255
        crop = crop_anti_spoof(frame, bbox, scale=4.0, out_size=(80, 80))
        self.assertEqual(crop.shape, (80, 80, 3))
        cy_peak, cx_peak = np.unravel_index(np.argmax(crop[:, :, 0]), (80, 80))
        self.assertLessEqual(abs(int(cx_peak) - 40), 3)
        self.assertLessEqual(abs(int(cy_peak) - 40), 3)

    def test_hooded_eye_blink_and_physical_head_turns_pass_challenge(self):
        lm = _MockLandmark106()
        lm.ears = [0.20, 0.14, 0.20]
        det = FaceDetection(
            bbox=np.array([140.0, 80.0, 340.0, 290.0], dtype=np.float32),
            confidence=0.90,
            kps=_frontal_kps(),
        )
        pose = compute_pose_metrics(det.kps)
        sess_blink = ActiveChallengeSession(challenge="blink", timeout_s=6.0, clock=self.clock)
        self.assertEqual(sess_blink.update(_sharp_frame(1), det, pose, lm).status, "pending")
        self.assertEqual(sess_blink.update(_sharp_frame(2), det, pose, lm).status, "pending")
        self.assertEqual(sess_blink.update(_sharp_frame(3), det, pose, lm).status, "passed")

        # Unmirrored camera coordinates: physical left -> nose shifts +x -> delta_yaw > 0
        det_left = FaceDetection(det.bbox.copy(), 0.90, _frontal_kps(dx=10.0))
        det_right = FaceDetection(det.bbox.copy(), 0.90, _frontal_kps(dx=-10.0))
        sess_left = ActiveChallengeSession(challenge="turn_left", timeout_s=6.0, clock=self.clock)
        self.assertEqual(sess_left.update(_sharp_frame(4), det, pose, lm).status, "pending")
        opp = sess_left.update(_sharp_frame(5), det_right, compute_pose_metrics(det_right.kps), lm)
        self.assertEqual(opp.status, "pending")
        self.assertEqual(opp.reason, "turn_opposite_left")
        self.assertEqual(sess_left.update(_sharp_frame(6), det_left, compute_pose_metrics(det_left.kps), lm).status, "passed")

        sess_right = ActiveChallengeSession(challenge="turn_right", timeout_s=6.0, clock=self.clock)
        self.assertEqual(sess_right.update(_sharp_frame(7), det, pose, lm).status, "pending")
        self.assertEqual(sess_right.update(_sharp_frame(8), det_right, compute_pose_metrics(det_right.kps), lm).status, "passed")

        det_down = FaceDetection(det.bbox.copy(), 0.90, _frontal_kps(dy_nose=8.0))
        sess_down = ActiveChallengeSession(challenge="nod_down", timeout_s=6.0, clock=self.clock)
        self.assertEqual(sess_down.update(_sharp_frame(9), det, pose, lm).status, "pending")
        self.assertEqual(sess_down.update(_sharp_frame(10), det_down, compute_pose_metrics(det_down.kps), lm).status, "passed")

    def test_enrollment_tolerates_single_transient_spoof_but_blocks_sustained_spoof(self):
        spoof_good = _MockSpoof()
        spoof_good.per_call = [
            {"pred_class": 2, "is_real_class": False, "live_prob": 0.30, "print_prob": 0.10, "replay_prob": 0.60, "v2_live_prob": 0.30, "v1se_live_prob": 0.30},
        ]
        lm = _MockLandmark106()
        lm.ears = [0.22, 0.14, 0.22] + [0.24] * 25
        auth = self._make_auth(spoof=spoof_good, lm=lm, enroll_owner=False)
        ok, msg = auth.enroll_from_frames(
            (_sharp_frame(400 + i) for i in range(20)),
            owner_name="Muhammad Ali",
            challenge="blink",
        )
        self.assertTrue(ok, msg=msg)
        self.assertTrue(auth.has_enrolled_profile())

        # Sustained spoof (3 consecutive frames) must fail closed and NOT save profile
        bad_cfg = BiometricConfig(
            profile_path=os.path.join(self.tmp, "bad_owner_biometrics.enc"),
            audit_log_path=os.path.join(self.tmp, "bad_audit.jsonl"),
            lockout_state_path=os.path.join(self.tmp, "bad_lockout.json"),
        )
        spoof_bad = _MockSpoof()
        spoof_bad.per_call = [
            {"pred_class": 0, "is_real_class": False, "live_prob": 0.15, "print_prob": 0.80, "replay_prob": 0.05, "v2_live_prob": 0.15, "v1se_live_prob": 0.15},
            {"pred_class": 0, "is_real_class": False, "live_prob": 0.18, "print_prob": 0.77, "replay_prob": 0.05, "v2_live_prob": 0.18, "v1se_live_prob": 0.18},
            {"pred_class": 0, "is_real_class": False, "live_prob": 0.12, "print_prob": 0.82, "replay_prob": 0.06, "v2_live_prob": 0.12, "v1se_live_prob": 0.12},
        ]
        auth_bad = BiometricAuthenticator(
            cfg=bad_cfg,
            base_dir=self.tmp,
            keyring_backend=self.keyring,
            clock=self.clock,
            wall_clock=self.clock,
            scrfd=_MockSCRFD(),
            anti_spoof=spoof_bad,
            landmark_est=_MockLandmark106(),
            arcface=_MockArcFace(self.owner_vec),
            verify_checksums=False,
        )
        ok_bad, msg_bad = auth_bad.enroll_from_frames(
            (_sharp_frame(500 + i) for i in range(10)),
            owner_name="Muhammad Ali",
            challenge="blink",
        )
        self.assertFalse(ok_bad)
        self.assertIn("spoof", msg_bad.lower())
        self.assertFalse(auth_bad.has_enrolled_profile())

    def test_assess_stage_a_bottom_chin_clip_allowed_but_core_offscreen_rejected(self):
        cfg = BiometricConfig()
        frame = _sharp_frame(77, w=640, h=480)

        # Chin slightly below bottom edge (77% visible height, eyes & nose inside frame) -> passes
        kps_low = _frontal_kps(cx=340.0, cy=405.0)
        det_low = FaceDetection(
            bbox=np.array([260.0, 330.0, 440.0, 520.0], dtype=np.float32),
            confidence=0.55,
            kps=kps_low,
        )
        scrfd_low = _MockSCRFD()
        scrfd_low.per_call = [[det_low]]
        res_ok = assess_stage_a(frame, scrfd_low, cfg)
        self.assertTrue(res_ok.passed, msg=res_ok.reason)

        # Half face offscreen (<75% visible or nose out of bounds) -> face_out_of_bounds
        kps_off = _frontal_kps(cx=340.0, cy=485.0)
        det_off = FaceDetection(
            bbox=np.array([260.0, 410.0, 440.0, 610.0], dtype=np.float32),
            confidence=0.80,
            kps=kps_off,
        )
        scrfd_off = _MockSCRFD()
        scrfd_off.per_call = [[det_off]]
        res_bad = assess_stage_a(frame, scrfd_off, cfg)
        self.assertFalse(res_bad.passed)
        self.assertEqual(res_bad.reason, "face_out_of_bounds")

    def test_closeup_crop_preserves_4x_context_and_cpu_consensus_window(self):
        # Close-up laptop face (260x300 in 640x480) must keep true 4.0x context (not shrink scale)
        frame = np.full((480, 640, 3), 30, dtype=np.uint8)
        bbox = [190.0, 90.0, 450.0, 390.0]  # 260x300 box centered at (320, 240)
        frame[215:265, 295:345] = 250
        # Marker at x=10..55 (265..310px left of center): inside 4.0x (half-width=520px), outside 2.0x (half-width=260px)
        frame[215:265, 10:55] = 180
        crop_4x = crop_anti_spoof(frame, bbox, scale=4.0, out_size=(80, 80))
        self.assertEqual(crop_4x.shape, (80, 80, 3))
        self.assertGreater(int(np.max(crop_4x[36:45, 14:22, 0])), 120)

        # Default config consensus_window_s must accommodate real ~0.85s/frame CPU ArcFace latency
        default_cfg = load_biometric_config(base_dir=".")
        self.assertGreaterEqual(default_cfg.consensus_window_s, 6.0)
        lm = _MockLandmark106()
        lm.ears = [0.30, 0.14, 0.31] + [0.30] * 10
        slow_cfg = BiometricConfig(
            profile_path=os.path.join(self.tmp, "cpu_owner.enc"),
            audit_log_path=os.path.join(self.tmp, "cpu_audit.jsonl"),
            lockout_state_path=os.path.join(self.tmp, "cpu_lockout.json"),
            consensus_frames=default_cfg.consensus_frames,
            consensus_window_s=default_cfg.consensus_window_s,
            verify_timeout_s=default_cfg.verify_timeout_s,
            challenge_timeout_s=default_cfg.challenge_timeout_s,
        )
        auth = BiometricAuthenticator(
            cfg=slow_cfg,
            base_dir=self.tmp,
            keyring_backend=self.keyring,
            clock=self.clock,
            wall_clock=self.clock,
            scrfd=_MockSCRFD(),
            anti_spoof=_MockSpoof(),
            landmark_est=lm,
            arcface=_MockArcFace(self.owner_vec),
            verify_checksums=False,
        )
        auth.store.save_profile("Muhammad Ali", np.repeat(self.owner_vec[None, :], 3, axis=0))

        def _slow_cpu_frames():
            for i in range(8):
                self.clock.advance(0.85)
                yield _sharp_frame(700 + i)

        res = auth.verify_from_frames(_slow_cpu_frames(), challenge="blink")
        self.assertTrue(res.unlocked, msg=f"Failed at {res.stage}: {res.reason}")
        self.assertEqual(res.stage, "E")

    def test_verify_tolerates_borderline_stage_b_flicker_but_blocks_sustained_borderline(self):
        # Explicitly configure passive_liveness_threshold=0.70 to test borderline [0.50, 0.70) handling
        self.cfg.passive_liveness_threshold = 0.70

        # 1 borderline real-class flicker (live_prob=0.60, pred_class=1) recovers and unlocks
        spoof_flicker = _MockSpoof()
        spoof_flicker.per_call = [
            {"pred_class": 1, "is_real_class": True, "live_prob": 0.60, "print_prob": 0.30, "replay_prob": 0.10, "v2_live_prob": 0.35, "v1se_live_prob": 0.85},
        ]
        lm1 = _MockLandmark106()
        lm1.ears = [0.30, 0.14, 0.31] + [0.30] * 10
        auth1 = self._make_auth(spoof=spoof_flicker, lm=lm1)
        res1 = auth1.verify_from_frames((_sharp_frame(750 + i) for i in range(10)), challenge="blink")
        self.assertTrue(res1.unlocked, msg=f"Failed at {res1.stage}: {res1.reason}")

        # 3 consecutive borderline frames must fail closed at Stage B without running Stage C/D
        spoof_sustained = _MockSpoof()
        spoof_sustained.per_call = [
            {"pred_class": 1, "is_real_class": True, "live_prob": 0.60, "print_prob": 0.30, "replay_prob": 0.10, "v2_live_prob": 0.40, "v1se_live_prob": 0.80},
            {"pred_class": 1, "is_real_class": True, "live_prob": 0.58, "print_prob": 0.32, "replay_prob": 0.10, "v2_live_prob": 0.38, "v1se_live_prob": 0.78},
            {"pred_class": 1, "is_real_class": True, "live_prob": 0.59, "print_prob": 0.31, "replay_prob": 0.10, "v2_live_prob": 0.39, "v1se_live_prob": 0.79},
        ]
        lm2 = _MockLandmark106()
        arc2 = _MockArcFace(self.owner_vec)
        auth2 = self._make_auth(spoof=spoof_sustained, lm=lm2, arcface=arc2)
        res2 = auth2.verify_from_frames((_sharp_frame(780 + i) for i in range(8)), challenge="blink")
        self.assertFalse(res2.unlocked)
        self.assertEqual(res2.stage, "B")
        self.assertEqual(res2.reason, "spoof_detected")
        self.assertEqual(lm2.calls, 0)
        self.assertEqual(arc2.calls, 0)

    def test_diagnose_frames_reports_stage_metrics_without_mutating_lockout(self):
        auth = self._make_auth()
        lines: list[str] = []
        rep = diagnose_frames(
            auth,
            (_sharp_frame(810 + i) for i in range(3)),
            max_frames=3,
            out_fn=lines.append,
        )
        self.assertEqual(rep["counts"]["total"], 3)
        self.assertEqual(rep["counts"]["stage_a_ok"], 3)
        self.assertEqual(rep["counts"]["stage_b_ok"], 3)
        self.assertEqual(rep["counts"]["stage_d_ok"], 3)
        self.assertEqual(auth.lockout.remaining_lockout_s(), 0.0)
        self.assertTrue(any("Summary:" in ln for ln in lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
