"""Local fail-closed ONNX Runtime biometric authentication package."""
from __future__ import annotations

from importlib import import_module
from typing import Any

from security.config import (
    VALID_CHALLENGES,
    BiometricConfig,
    ModelSpec,
    default_model_specs,
    load_biometric_config,
    save_biometric_config,
)

_LAZY_AUTH_ATTRS = frozenset({
    "ARCFACE_DST_112",
    "ActiveChallengeSession",
    "ArcFaceEmbedder",
    "BiometricAuthenticator",
    "BiometricLockoutError",
    "BiometricProfile",
    "BiometricSecurityError",
    "BiometricSessionManager",
    "ChallengeProgress",
    "ConsensusTracker",
    "EncryptedEmbeddingStore",
    "FaceDetection",
    "FrameGuard",
    "FrameProcessResult",
    "Landmark106Estimator",
    "LockoutManager",
    "ModelIntegrityError",
    "PassiveAntiSpoofEnsemble",
    "SCRFDDetector",
    "SecurityAuditLogger",
    "SessionLockedError",
    "VerificationResult",
    "align_face_112",
    "compute_ear_106",
    "compute_file_sha256",
    "compute_pose_metrics",
    "crop_anti_spoof",
    "estimate_similarity_matrix",
    "l2_normalize",
    "laplacian_variance",
    "select_onnx_providers",
    "softmax",
    "verify_model_checksums",
})

_LAZY_CALIBRATE_ATTRS = frozenset({
    "ThresholdReport",
    "calibrate_from_scores",
    "format_calibration_table",
})

__all__ = sorted(
    {
        "BiometricConfig",
        "ModelSpec",
        "VALID_CHALLENGES",
        "default_model_specs",
        "load_biometric_config",
        "save_biometric_config",
    }
    | _LAZY_AUTH_ATTRS
    | _LAZY_CALIBRATE_ATTRS
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_AUTH_ATTRS:
        mod = import_module("security.biometric_auth")
        return getattr(mod, name)
    if name in _LAZY_CALIBRATE_ATTRS:
        mod = import_module("security.calibrate")
        return getattr(mod, name)
    raise AttributeError(f"module 'security' has no attribute {name!r}")
