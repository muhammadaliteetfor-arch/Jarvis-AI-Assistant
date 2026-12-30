"""Configuration schema, defaults, and strict validation for ONNX biometric authentication."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
import re
from typing import Any, Dict, Tuple


VALID_CHALLENGES = frozenset({"blink", "turn_left", "turn_right", "nod_down"})
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


@dataclass(frozen=True)
class ModelSpec:
    """Path and pinned SHA-256 integrity checksum for a local ONNX model."""

    path: str
    sha256: str
    scale: float | None = None

    def validate(self, name: str) -> None:
        if not self.path or not str(self.path).strip():
            raise ValueError(f"Model '{name}' path must be non-empty.")
        digest = str(self.sha256 or "").strip().lower()
        if not _SHA256_RE.match(digest):
            raise ValueError(f"Model '{name}' sha256 must be a 64-char hex digest.")
        if self.scale is not None and not (1.0 <= float(self.scale) <= 6.0):
            raise ValueError(f"Model '{name}' scale must be between 1.0 and 6.0.")


def default_model_specs() -> Dict[str, ModelSpec]:
    """Return pinned SHA-256 checksums for InsightFace buffalo_l and Silent-Face ONNX models."""
    return {
        "scrfd": ModelSpec(
            path="models/buffalo_l/det_10g.onnx",
            sha256="5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
        ),
        "arcface": ModelSpec(
            path="models/buffalo_l/w600k_r50.onnx",
            sha256="4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
        ),
        "landmark_2d": ModelSpec(
            path="models/buffalo_l/2d106det.onnx",
            sha256="f001b856447c413801ef5c42091ed0cd516fcd21f2d6b79635b1e733a7109dbf",
        ),
        "fas_v2": ModelSpec(
            path="models/anti_spoof/2.7_80x80_MiniFASNetV2.onnx",
            sha256="0cbe5caec95c31de9d2ef845cb85407d76aecd1b6a2c0e343f7d35306bfbccb8",
            scale=2.7,
        ),
        "fas_v1se": ModelSpec(
            path="models/anti_spoof/4_0_0_80x80_MiniFASNetV1SE.onnx",
            sha256="a25886a85cdcfa2c4ea23edb71de35f250c17827b4cadd253a972b28c80fdf1e",
            scale=4.0,
        ),
    }


@dataclass
class BiometricConfig:
    """Validated runtime configuration for the fail-closed ONNX biometric pipeline."""

    owner_name: str = "Muhammad Ali"
    models: Dict[str, ModelSpec] = field(default_factory=default_model_specs)
    prefer_cuda: bool = True
    camera_index: int = 0
    det_size: Tuple[int, int] = (480, 480)
    scrfd_raw_threshold: float = 0.35
    min_det_confidence: float = 0.50
    min_face_px: int = 80
    min_laplacian_var: float = 16.0
    min_brightness: float = 32.0
    max_brightness: float = 225.0
    min_luma_std: float = 14.0
    frame_min_brightness: float = 18.0
    frame_max_brightness: float = 245.0
    frame_min_std: float = 10.0
    max_roll_deg: float = 30.0
    max_yaw_ratio: float = 0.32
    max_pitch_offset: float = 0.30
    challenge_max_yaw: float = 0.48
    challenge_max_pitch: float = 0.48
    passive_liveness_threshold: float = 0.50
    challenge_timeout_s: float = 8.0
    challenge_pool: Tuple[str, ...] = ("blink", "turn_left", "turn_right", "nod_down")
    similarity_threshold: float = 0.50
    centroid_threshold: float = 0.46
    consensus_frames: int = 5
    consensus_window_s: float = 6.5
    verify_timeout_s: float = 20.0
    max_identical_frames: int = 2
    enroll_poses: int = 5
    enroll_samples_per_pose: int = 2
    enroll_min_consistency: float = 0.45
    lockout_base_failures: int = 3
    lockout_base_s: float = 15.0
    lockout_max_s: float = 900.0
    session_ttl_s: float = 900.0
    session_idle_timeout_s: float = 300.0
    presence_check_interval_s: float = 8.0
    presence_similarity_threshold: float = 0.40
    profile_path: str = "security/owner_biometrics.enc"
    audit_log_path: str = ".jarvis_logs/biometric_audit.jsonl"
    lockout_state_path: str = "security/lockout_state.json"
    keyring_service: str = "JARVIS_BiometricAuth"
    keyring_account: str = "owner_aes_gcm_key_v1"

    def validate(self) -> "BiometricConfig":
        required_models = ("scrfd", "arcface", "landmark_2d", "fas_v2", "fas_v1se")
        for key in required_models:
            if key not in self.models:
                raise ValueError(f"Missing required model specification '{key}'.")
            self.models[key].validate(key)
        if len(self.det_size) != 2 or any(int(v) < 160 or int(v) > 1280 for v in self.det_size):
            raise ValueError("det_size must be two integers in [160, 1280].")
        if not (0.1 <= self.scrfd_raw_threshold <= 0.95):
            raise ValueError("scrfd_raw_threshold out of range [0.1, 0.95].")
        if not (0.5 <= self.min_det_confidence <= 0.99):
            raise ValueError("min_det_confidence out of range [0.5, 0.99].")
        if self.min_face_px < 48:
            raise ValueError("min_face_px must be >= 48.")
        if self.min_laplacian_var < 5.0:
            raise ValueError("min_laplacian_var must be >= 5.0.")
        if self.min_brightness >= self.max_brightness:
            raise ValueError("min_brightness must be < max_brightness.")
        if self.frame_min_brightness >= self.frame_max_brightness:
            raise ValueError("frame_min_brightness must be < frame_max_brightness.")
        if not (0.5 <= self.passive_liveness_threshold <= 0.999):
            raise ValueError("passive_liveness_threshold out of range [0.5, 0.999].")
        if not (2.0 <= self.challenge_timeout_s <= 15.0):
            raise ValueError("challenge_timeout_s out of range [2.0, 15.0].")
        if not self.challenge_pool or not set(self.challenge_pool).issubset(VALID_CHALLENGES):
            raise ValueError(f"challenge_pool must be a non-empty subset of {sorted(VALID_CHALLENGES)}.")
        if not (0.25 <= self.similarity_threshold <= 0.95):
            raise ValueError("similarity_threshold out of range [0.25, 0.95].")
        if not (0.20 <= self.centroid_threshold <= 0.95):
            raise ValueError("centroid_threshold out of range [0.20, 0.95].")
        if self.consensus_frames < 2:
            raise ValueError("consensus_frames must be >= 2.")
        if self.consensus_window_s < 0.5:
            raise ValueError("consensus_window_s must be >= 0.5.")
        if self.max_identical_frames < 2:
            raise ValueError("max_identical_frames must be >= 2.")
        if self.lockout_base_failures < 1 or self.lockout_base_s < 1.0 or self.lockout_max_s < self.lockout_base_s:
            raise ValueError("Invalid lockout backoff parameters.")
        if self.session_ttl_s < 30.0 or self.session_idle_timeout_s < 15.0:
            raise ValueError("Invalid session timeout configuration.")
        for name in ("profile_path", "audit_log_path", "lockout_state_path", "keyring_service", "keyring_account"):
            if not str(getattr(self, name) or "").strip():
                raise ValueError(f"{name} must be non-empty.")
        return self

    def resolve_path(self, rel_or_abs: str, base_dir: str = ".") -> str:
        p = str(rel_or_abs)
        return p if os.path.isabs(p) else os.path.abspath(os.path.join(base_dir, p))

    def to_dict(self) -> Dict[str, Any]:
        raw = asdict(self)
        raw["det_size"] = list(self.det_size)
        raw["challenge_pool"] = list(self.challenge_pool)
        for k, v in list(raw["models"].items()):
            if v.get("scale") is None:
                v.pop("scale", None)
        return raw


def _parse_models(raw_models: Dict[str, Any]) -> Dict[str, ModelSpec]:
    defaults = default_model_specs()
    out: Dict[str, ModelSpec] = {}
    for key, def_spec in defaults.items():
        item = raw_models.get(key)
        if not isinstance(item, dict):
            raise ValueError(f"Invalid or missing model config for '{key}'.")
        out[key] = ModelSpec(
            path=str(item.get("path") or def_spec.path),
            sha256=str(item.get("sha256") or "").strip().lower(),
            scale=(float(item["scale"]) if "scale" in item and item["scale"] is not None else def_spec.scale),
        )
    return out


def load_biometric_config(
    config_path: str | None = None,
    base_dir: str = ".",
) -> BiometricConfig:
    """Load and strictly validate biometric configuration JSON (fail-closed on corruption)."""
    path = config_path or os.path.join(base_dir, "security", "biometric_config.json")
    if not config_path and not os.path.isfile(path):
        alt = os.path.join(base_dir, "src", "security", "biometric_config.json")
        if os.path.isfile(alt):
            path = alt
    if not os.path.isfile(path):
        return BiometricConfig().validate()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse biometric config '{path}': {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Biometric config root must be a JSON object.")

    models = _parse_models(data["models"]) if "models" in data else default_model_specs()
    det_sz = data.get("det_size", [480, 480])
    ch_pool = data.get("challenge_pool", ["blink", "turn_left", "turn_right", "nod_down"])

    cfg = BiometricConfig(
        owner_name=str(data.get("owner_name", "Muhammad Ali")),
        models=models,
        prefer_cuda=bool(data.get("prefer_cuda", True)),
        camera_index=int(data.get("camera_index", 0)),
        det_size=(int(det_sz[0]), int(det_sz[1])),
        scrfd_raw_threshold=float(data.get("scrfd_raw_threshold", 0.35)),
        min_det_confidence=float(data.get("min_det_confidence", 0.50)),
        min_face_px=int(data.get("min_face_px", 80)),
        min_laplacian_var=float(data.get("min_laplacian_var", 16.0)),
        min_brightness=float(data.get("min_brightness", 32.0)),
        max_brightness=float(data.get("max_brightness", 225.0)),
        min_luma_std=float(data.get("min_luma_std", 14.0)),
        frame_min_brightness=float(data.get("frame_min_brightness", 18.0)),
        frame_max_brightness=float(data.get("frame_max_brightness", 245.0)),
        frame_min_std=float(data.get("frame_min_std", 10.0)),
        max_roll_deg=float(data.get("max_roll_deg", 30.0)),
        max_yaw_ratio=float(data.get("max_yaw_ratio", 0.32)),
        max_pitch_offset=float(data.get("max_pitch_offset", 0.30)),
        challenge_max_yaw=float(data.get("challenge_max_yaw", 0.48)),
        challenge_max_pitch=float(data.get("challenge_max_pitch", 0.48)),
        passive_liveness_threshold=float(data.get("passive_liveness_threshold", 0.50)),
        challenge_timeout_s=float(data.get("challenge_timeout_s", 8.0)),
        challenge_pool=tuple(str(c) for c in ch_pool),
        similarity_threshold=float(data.get("similarity_threshold", 0.50)),
        centroid_threshold=float(data.get("centroid_threshold", 0.46)),
        consensus_frames=int(data.get("consensus_frames", 5)),
        consensus_window_s=float(data.get("consensus_window_s", 6.5)),
        verify_timeout_s=float(data.get("verify_timeout_s", 20.0)),
        max_identical_frames=int(data.get("max_identical_frames", 2)),
        enroll_poses=int(data.get("enroll_poses", 5)),
        enroll_samples_per_pose=int(data.get("enroll_samples_per_pose", 2)),
        enroll_min_consistency=float(data.get("enroll_min_consistency", 0.45)),
        lockout_base_failures=int(data.get("lockout_base_failures", 3)),
        lockout_base_s=float(data.get("lockout_base_s", 15.0)),
        lockout_max_s=float(data.get("lockout_max_s", 900.0)),
        session_ttl_s=float(data.get("session_ttl_s", 900.0)),
        session_idle_timeout_s=float(data.get("session_idle_timeout_s", 300.0)),
        presence_check_interval_s=float(data.get("presence_check_interval_s", 8.0)),
        presence_similarity_threshold=float(data.get("presence_similarity_threshold", 0.40)),
        profile_path=str(data.get("profile_path", "security/owner_biometrics.enc")),
        audit_log_path=str(data.get("audit_log_path", ".jarvis_logs/biometric_audit.jsonl")),
        lockout_state_path=str(data.get("lockout_state_path", "security/lockout_state.json")),
        keyring_service=str(data.get("keyring_service", "JARVIS_BiometricAuth")),
        keyring_account=str(data.get("keyring_account", "owner_aes_gcm_key_v1")),
    )
    return cfg.validate()


def save_biometric_config(cfg: BiometricConfig, config_path: str) -> None:
    """Validate and atomically save a BiometricConfig to JSON."""
    cfg.validate()
    os.makedirs(os.path.dirname(os.path.abspath(config_path)), exist_ok=True)
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg.to_dict(), f, indent=2)
    os.replace(tmp, config_path)
