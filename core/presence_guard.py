"""Real-time ONNX Runtime Presence Watcher: Walk-Away Auto-Lock & Shoulder-Surfer Guard.

Fail-closed behavior: never loads plaintext embeddings, never uses legacy OpenCV face detectors,
never stores raw webcam photos on disk, and treats spoofed single-face probes as stranger alerts.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from security.biometric_auth import (
    ArcFaceEmbedder,
    BiometricSecurityError,
    EncryptedEmbeddingStore,
    FaceDetection,
    PassiveAntiSpoofEnsemble,
    SCRFDDetector,
    select_onnx_providers,
    verify_model_checksums,
)
from security.config import BiometricConfig, load_biometric_config


def detect_valid_faces(
    detector: Any,
    frame_bgr: np.ndarray,
    min_face_px: int = 48,
    min_conf: float = 0.60,
) -> List[FaceDetection]:
    """Filter SCRFD face detections by size, confidence, and realistic aspect ratio."""
    raw = detector.detect(frame_bgr)
    if not raw:
        return []
    valid: List[FaceDetection] = []
    for f in raw:
        if f.confidence < min_conf:
            continue
        x1, y1, x2, y2 = [float(v) for v in f.bbox[:4]]
        fw = x2 - x1
        fh = y2 - y1
        if fw >= min_face_px and fh >= min_face_px and 0.45 <= (fw / max(1.0, fh)) <= 1.85:
            valid.append(f)
    return valid


def classify_presence(
    detector: Any,
    frame_bgr: np.ndarray,
    embedder: Any = None,
    refs: Optional[np.ndarray] = None,
    centroid: Optional[np.ndarray] = None,
    anti_spoof: Any = None,
    min_face_px: int = 48,
    min_conf: float = 0.60,
    sim_thresh: float = 0.40,
    passive_thresh: float = 0.75,
) -> Dict[str, Any]:
    """Classify presence frame as absent, owner, stranger, or surfer (multi-face)."""
    if (
        not isinstance(frame_bgr, np.ndarray)
        or frame_bgr.size == 0
        or frame_bgr.ndim != 3
        or frame_bgr.shape[2] != 3
    ):
        return {"status": "absent", "face_count": 0}
    try:
        faces = detect_valid_faces(detector, frame_bgr, min_face_px=min_face_px, min_conf=min_conf)
    except Exception:
        return {"status": "absent", "face_count": 0}
    if not faces:
        return {"status": "absent", "face_count": 0}
    if len(faces) >= 2:
        return {"status": "surfer", "face_count": len(faces)}

    face = faces[0]
    if anti_spoof is not None:
        try:
            sp = anti_spoof.predict(frame_bgr, face.bbox)
            if not sp.get("is_real_class") or float(sp.get("live_prob", 0.0)) < passive_thresh:
                return {
                    "status": "stranger",
                    "face_count": 1,
                    "reason": "spoof_detected",
                    "live_prob": float(sp.get("live_prob", 0.0)),
                }
        except Exception:
            return {"status": "stranger", "face_count": 1, "reason": "liveness_error"}

    if embedder is None or refs is None or len(refs) == 0:
        return {"status": "owner", "face_count": 1}

    try:
        emb = embedder.embed(frame_bgr, face.kps)
        if emb.ndim != 1 or refs.ndim != 2 or refs.shape[1] != emb.shape[0]:
            return {"status": "stranger", "face_count": 1, "reason": "template_mismatch"}
        max_cos = float(np.max(refs @ emb))
        cent_cos = (
            float(np.dot(centroid, emb))
            if (centroid is not None and centroid.shape == emb.shape)
            else max_cos
        )
    except Exception:
        return {"status": "absent", "face_count": 0}
    if max_cos >= sim_thresh or cent_cos >= max(0.34, sim_thresh - 0.04):
        return {
            "status": "owner",
            "face_count": 1,
            "cosine_max": max_cos,
            "cosine_centroid": cent_cos,
        }
    return {
        "status": "stranger",
        "face_count": 1,
        "reason": "identity_mismatch",
        "cosine_max": max_cos,
        "cosine_centroid": cent_cos,
    }


class PresenceWatcher:
    """Periodic ONNX Runtime camera probe for walk-away lock and shoulder-surfer alerts."""

    def __init__(
        self,
        base_dir: str,
        profile_path: Optional[str],
        is_enabled: Callable[[], bool],
        is_busy: Callable[[], bool],
        acquire_cam_mutex: Callable[[], bool],
        release_cam_mutex: Callable[[], None],
        open_cam: Optional[Callable[[], Any]],
        get_walkaway_sec: Callable[[], int],
        get_surfer_autolock: Callable[[], bool],
        get_idle_sec: Callable[[], float],
        on_walkaway: Callable[[int], None],
        on_surfer: Callable[..., None],
        on_stranger: Callable[..., None],
        cfg: Optional[BiometricConfig] = None,
        keyring_backend: Any = None,
        shared_auth: Any = None,
    ) -> None:
        self.base_dir = os.path.abspath(base_dir)
        self.cfg = cfg or load_biometric_config(base_dir=self.base_dir)
        self.profile_path = (
            profile_path
            if profile_path
            else self.cfg.resolve_path(self.cfg.profile_path, self.base_dir)
        )
        self.is_enabled = is_enabled
        self.is_busy = is_busy
        self.acquire_cam_mutex = acquire_cam_mutex
        self.release_cam_mutex = release_cam_mutex
        self.open_cam = open_cam
        self.get_walkaway_sec = get_walkaway_sec
        self.get_surfer_autolock = get_surfer_autolock
        self.get_idle_sec = get_idle_sec
        self.on_walkaway = on_walkaway
        self.on_surfer = on_surfer
        self.on_stranger = on_stranger

        self._store = (
            shared_auth.store
            if (shared_auth is not None and getattr(shared_auth, "store", None) is not None)
            else EncryptedEmbeddingStore(
                profile_path=self.profile_path,
                service_name=self.cfg.keyring_service,
                account_name=self.cfg.keyring_account,
                keyring_backend=keyring_backend,
            )
        )
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.absent_since: Optional[float] = None
        self.last_surfer_alert = 0.0
        self._det: Optional[SCRFDDetector] = getattr(shared_auth, "scrfd", None) if shared_auth is not None else None
        self._rec: Optional[ArcFaceEmbedder] = getattr(shared_auth, "arcface", None) if shared_auth is not None else None
        self._spoof: Optional[PassiveAntiSpoofEnsemble] = getattr(shared_auth, "anti_spoof", None) if shared_auth is not None else None
        self._refs: Optional[np.ndarray] = None
        self._centroid: Optional[np.ndarray] = None
        self._refs_mtime = 0.0

    def reset(self) -> None:
        self.absent_since = None

    def _ensure_models(self):
        if self._det is None or self._rec is None or self._spoof is None:
            try:
                resolved = verify_model_checksums(self.cfg, base_dir=self.base_dir)
            except Exception:
                return None, None, None, None
            providers = select_onnx_providers(prefer_cuda=self.cfg.prefer_cuda)
            if self._det is None:
                self._det = SCRFDDetector(
                    resolved["scrfd"],
                    providers=providers,
                    det_size=self.cfg.det_size,
                    raw_threshold=self.cfg.scrfd_raw_threshold,
                )
            if self._rec is None:
                self._rec = ArcFaceEmbedder(resolved["arcface"], providers=providers)
            if self._spoof is None:
                self._spoof = PassiveAntiSpoofEnsemble(
                    resolved["fas_v2"],
                    resolved["fas_v1se"],
                    providers=providers,
                    v2_scale=self.cfg.models["fas_v2"].scale or 2.7,
                    v1se_scale=self.cfg.models["fas_v1se"].scale or 4.0,
                )
        if self._store.has_profile():
            mt = os.path.getmtime(self.profile_path)
            if self._refs is None or mt != self._refs_mtime:
                try:
                    prof = self._store.load_profile()
                    self._refs = prof.embeddings
                    self._centroid = prof.centroid
                    self._refs_mtime = mt
                except BiometricSecurityError:
                    self._refs = None
                    self._centroid = None
                    return None, None, None, None
        else:
            return None, None, None, None
        return self._det, self._rec, self._spoof, self._refs

    def evaluate_probe(
        self,
        observations: List[Dict[str, Any]],
        now: float,
        win_idle_s: float,
    ) -> Optional[Dict[str, Any]]:
        """Process 1..2 sequential probe observations; return action dict or None."""
        if not observations:
            return None
        statuses = [o["status"] for o in observations]
        last = observations[-1]

        if statuses.count("surfer") >= 2 or (len(statuses) == 1 and statuses[0] == "surfer"):
            self.absent_since = None
            if len(statuses) >= 2 and statuses[-1] == "surfer":
                if now - self.last_surfer_alert >= 45.0:
                    self.last_surfer_alert = now
                    return {
                        "action": "surfer",
                        "count": last.get("face_count", 2),
                        "scores": {k: v for k, v in last.items() if isinstance(v, (int, float, str, bool))},
                    }
            return None

        if len(statuses) >= 2 and all(s == "stranger" for s in statuses[-2:]):
            self.absent_since = None
            return {
                "action": "stranger",
                "scores": {k: v for k, v in last.items() if isinstance(v, (int, float, str, bool))},
            }

        if any(s == "owner" for s in statuses) or statuses[-1] == "stranger":
            self.absent_since = None
            return None

        if win_idle_s < 8.0:
            self.absent_since = None
            return None
        if self.absent_since is None:
            self.absent_since = now
            return None
        limit = max(15, int(self.get_walkaway_sec()))
        if (now - self.absent_since) >= limit:
            self.absent_since = None
            return {"action": "walkaway", "seconds": limit}
        return None

    def _probe_once(self) -> None:
        if not self.is_enabled() or self.is_busy() or not self._store.has_profile():
            self.absent_since = None
            return
        if not self.acquire_cam_mutex():
            return
        cap = None
        try:
            det, rec, spoof, refs = self._ensure_models()
            if det is None or self.open_cam is None:
                return
            cap = self.open_cam()
            if not cap:
                return
            for _ in range(2):
                cap.read()
                time.sleep(0.03)
            ok1, f1 = cap.read()
            if not ok1 or f1 is None or not isinstance(f1, np.ndarray) or f1.size == 0:
                return
            r1 = classify_presence(
                det,
                f1,
                rec,
                refs,
                self._centroid,
                anti_spoof=spoof,
                min_conf=min(0.60, self.cfg.min_det_confidence),
                sim_thresh=self.cfg.presence_similarity_threshold,
                passive_thresh=min(0.75, self.cfg.passive_liveness_threshold),
            )
            obs = [r1]
            if r1["status"] in ("surfer", "stranger"):
                time.sleep(0.45)
                ok2, f2 = cap.read()
                if ok2 and f2 is not None and isinstance(f2, np.ndarray) and f2.size > 0:
                    r2 = classify_presence(
                        det,
                        f2,
                        rec,
                        refs,
                        self._centroid,
                        anti_spoof=spoof,
                        min_conf=min(0.60, self.cfg.min_det_confidence),
                        sim_thresh=self.cfg.presence_similarity_threshold,
                        passive_thresh=min(0.75, self.cfg.passive_liveness_threshold),
                    )
                    obs.append(r2)
        except Exception:
            return
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            self.release_cam_mutex()

        act = self.evaluate_probe(obs, time.time(), self.get_idle_sec())
        if not act:
            return
        if act["action"] == "walkaway":
            self.on_walkaway(act["seconds"])
        elif act["action"] == "surfer":
            self.on_surfer(None, act.get("count", 2), bool(self.get_surfer_autolock()), act.get("scores"))
        elif act["action"] == "stranger":
            self.on_stranger(None, act.get("scores"))

    def start(self, interval_s: float = 8.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def _loop() -> None:
            while not self._stop.wait(interval_s):
                if self.is_enabled() and not self.is_busy():
                    self._probe_once()

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
