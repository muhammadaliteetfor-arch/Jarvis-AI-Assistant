"""Fail-closed local ONNX Runtime biometric authentication pipeline for JARVIS.

Implements a strict, fail-closed 5-stage verification pipeline:
  Stage A: SCRFD face detection, 5-point landmarks, quality/blur/lighting/pose & freeze guards
  Stage B: Silent-Face-Anti-Spoofing multi-scale ensemble (MiniFASNetV2 + MiniFASNetV1SE)
  Stage C: Randomized active challenge-response tracked via 106-pt + 5-pt landmarks
  Stage D: ResNet-50 ArcFace L2-normalized 512-D embedding cosine matching
  Stage E: Multi-frame consensus before issuing an expiring in-memory session token

OpenCV (`cv2`) is strictly restricted to camera frame capture, color conversion, and resizing.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import keyring
import numpy as np
import onnxruntime as ort
from scipy import ndimage

from security.config import (
    BiometricConfig,
    ModelSpec,
    load_biometric_config,
    save_biometric_config,
)


ARCFACE_DST_112 = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


class BiometricSecurityError(RuntimeError):
    """Base fail-closed security exception."""


class ModelIntegrityError(BiometricSecurityError):
    """Raised when an ONNX model is missing or fails SHA-256 verification."""


class SessionLockedError(BiometricSecurityError):
    """Raised when a privileged action is attempted without a valid session token."""


class BiometricLockoutError(BiometricSecurityError):
    """Raised when brute-force exponential backoff lockout is active."""


def select_onnx_providers(prefer_cuda: bool = True) -> List[str]:
    """Select local ONNX Runtime execution providers (CUDA if available, else CPU)."""
    available = set(ort.get_available_providers())
    providers: List[str] = []
    if prefer_cuda and "CUDAExecutionProvider" in available:
        providers.append("CUDAExecutionProvider")
    if "CPUExecutionProvider" in available or not providers:
        providers.append("CPUExecutionProvider")
    return providers


def compute_file_sha256(path: str) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_model_checksums(
    cfg: BiometricConfig,
    base_dir: str = ".",
) -> Dict[str, str]:
    """Verify presence and SHA-256 integrity of every required ONNX model.

    Raises ModelIntegrityError immediately on any missing or mismatched weight file.
    """
    resolved: Dict[str, str] = {}
    for name, spec in cfg.models.items():
        spec.validate(name)
        model_path = cfg.resolve_path(spec.path, base_dir=base_dir)
        if not os.path.isfile(model_path):
            raise ModelIntegrityError(
                f"Required ONNX model '{name}' is missing at '{model_path}'."
            )
        actual = compute_file_sha256(model_path)
        expected = spec.sha256.lower()
        if not hmac.compare_digest(actual, expected):
            raise ModelIntegrityError(
                f"SHA-256 checksum mismatch for model '{name}' at '{model_path}': "
                f"expected {expected}, got {actual}."
            )
        resolved[name] = model_path
    return resolved


# ---------------------------------------------------------------------------
# Restricted OpenCV helpers: ONLY VideoCapture, cvtColor, and resize
# ---------------------------------------------------------------------------


def _import_cv2():
    import cv2

    return cv2


def _cv2_bgr_to_rgb(img_bgr: np.ndarray) -> np.ndarray:
    cv2 = _import_cv2()
    return cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)


def _cv2_bgr_to_gray(img_bgr: np.ndarray) -> np.ndarray:
    cv2 = _import_cv2()
    return cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)


def _cv2_resize(img: np.ndarray, size_wh: Tuple[int, int]) -> np.ndarray:
    cv2 = _import_cv2()
    return cv2.resize(img, size_wh)


def open_camera(camera_index: int = 0) -> Any:
    """Open local webcam device strictly for capture using OpenCV VideoCapture."""
    cv2 = _import_cv2()
    if os.name == "nt":
        cap = cv2.VideoCapture(int(camera_index), cv2.CAP_DSHOW)
        if not cap or not cap.isOpened():
            if cap is not None:
                cap.release()
            cap = cv2.VideoCapture(int(camera_index))
    else:
        cap = cv2.VideoCapture(int(camera_index))
    if cap is None or not cap.isOpened():
        if cap is not None:
            cap.release()
        raise BiometricSecurityError(
            f"Camera device index {camera_index} unavailable (fail-closed)."
        )
    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    except Exception:
        pass
    return cap


# ---------------------------------------------------------------------------
# Pure-NumPy / SciPy image geometry, focus, pose & math primitives
# ---------------------------------------------------------------------------


def softmax(logits: np.ndarray) -> np.ndarray:
    """Numerically stable 1-D or batch softmax over the last axis."""
    arr = np.asarray(logits, dtype=np.float64)
    shifted = arr - np.max(arr, axis=-1, keepdims=True)
    exp_vals = np.exp(shifted)
    return (exp_vals / np.sum(exp_vals, axis=-1, keepdims=True)).astype(np.float32)


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    """L2-normalize a 1-D or 2-D vector array; raises if zero-norm."""
    arr = np.asarray(vec, dtype=np.float32)
    if arr.ndim == 1:
        norm = float(np.linalg.norm(arr))
        if norm <= 1e-8 or not np.isfinite(norm):
            raise BiometricSecurityError("Zero or non-finite embedding vector.")
        return (arr / norm).astype(np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    if np.any(norms <= 1e-8) or not np.all(np.isfinite(norms)):
        raise BiometricSecurityError("Zero or non-finite embedding batch.")
    return (arr / norms).astype(np.float32)


def laplacian_variance(gray_img: np.ndarray) -> float:
    """Compute discrete 4-neighbor Laplacian variance for sharpness/blur detection."""
    gray = np.asarray(gray_img, dtype=np.float64)
    if gray.ndim != 2 or gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    lap = (
        -4.0 * gray[1:-1, 1:-1]
        + gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
    )
    return float(np.var(lap))


def estimate_similarity_matrix(
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
) -> np.ndarray:
    """Estimate 2x3 2-D similarity transform matrix (Umeyama) from N point pairs."""
    src = np.asarray(src_pts, dtype=np.float64)
    dst = np.asarray(dst_pts, dtype=np.float64)
    if src.shape != dst.shape or src.ndim != 2 or src.shape[1] != 2 or src.shape[0] < 2:
        raise ValueError("Expected matching (N, 2) point arrays with N >= 2.")

    num = src.shape[0]
    src_mean = src.mean(axis=0)
    dst_mean = dst.mean(axis=0)
    src_demean = src - src_mean
    dst_demean = dst - dst_mean

    cov = (dst_demean.T @ src_demean) / float(num)
    d = np.ones((2,), dtype=np.float64)
    if np.linalg.det(cov) < 0:
        d[1] = -1.0

    u, s, vt = np.linalg.svd(cov)
    rank = int(np.linalg.matrix_rank(cov))
    t = np.eye(3, dtype=np.float64)
    if rank == 0:
        raise BiometricSecurityError("Degenerate landmark geometry for alignment.")
    if rank == 1:
        if np.linalg.det(u) * np.linalg.det(vt) > 0:
            t[:2, :2] = u @ vt
        else:
            s_bak = d[1]
            d[1] = -1.0
            t[:2, :2] = u @ np.diag(d) @ vt
            d[1] = s_bak
    else:
        t[:2, :2] = u @ np.diag(d) @ vt

    src_var = float(np.sum(src_demean**2) / float(num))
    if src_var <= 1e-9:
        raise BiometricSecurityError("Degenerate zero-spread landmarks.")
    scale = float(np.sum(s * d) / src_var)
    t[:2, :2] *= scale
    t[:2, 2] = dst_mean - (t[:2, :2] @ src_mean)
    return t[:2, :].astype(np.float32)


def _warp_affine_bgr(
    img_bgr: np.ndarray,
    m_2x3: np.ndarray,
    out_wh: Tuple[int, int],
) -> np.ndarray:
    """Warp a BGR image via 2x3 forward affine matrix using SciPy ndimage."""
    out_w, out_h = int(out_wh[0]), int(out_wh[1])
    m_3x3 = np.eye(3, dtype=np.float64)
    m_3x3[:2, :] = np.asarray(m_2x3, dtype=np.float64)
    inv_xy = np.linalg.inv(m_3x3)
    # scipy.ndimage.affine_transform indexes (row=y, col=x)
    swap = np.array([[0, 1, 0], [1, 0, 0], [0, 0, 1]], dtype=np.float64)
    inv_yx = swap @ inv_xy @ swap
    mat_yx = inv_yx[:2, :2]
    off_yx = inv_yx[:2, 2]

    channels = []
    img_f = np.asarray(img_bgr, dtype=np.float32)
    for c in range(3):
        warped = ndimage.affine_transform(
            img_f[:, :, c],
            mat_yx,
            offset=off_yx,
            output_shape=(out_h, out_w),
            order=1,
            mode="constant",
            cval=0.0,
        )
        channels.append(np.clip(np.rint(warped), 0, 255).astype(np.uint8))
    return np.stack(channels, axis=-1)


def align_face_112(
    frame_bgr: np.ndarray,
    kps5: np.ndarray,
    image_size: int = 112,
) -> np.ndarray:
    """Align face to ArcFace 112x112 canonical template using 5 facial keypoints."""
    dst = ARCFACE_DST_112.copy()
    if image_size != 112:
        dst = dst * (float(image_size) / 112.0)
    m = estimate_similarity_matrix(np.asarray(kps5, dtype=np.float32), dst)
    return _warp_affine_bgr(frame_bgr, m, (image_size, image_size))


def crop_anti_spoof(
    frame_bgr: np.ndarray,
    bbox_xyxy: Sequence[float],
    scale: float,
    out_size: Tuple[int, int] = (80, 80),
) -> np.ndarray:
    """Extract centered Silent-Face multi-scale BGR crop resized to 80x80 via cv2.resize.

    Preserves the model's exact training scale (e.g. 2.7x / 4.0x) and keeps the
    face centered using border-replicated padding (`edge`) when the expanded box
    extends outside frame bounds, preventing close-up laptop webcam failures.
    """
    src_h, src_w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox_xyxy[:4]]
    box_w = max(1.0, x2 - x1)
    box_h = max(1.0, y2 - y1)

    new_w = box_w * float(scale)
    new_h = box_h * float(scale)
    cx = x1 + box_w / 2.0
    cy = y1 + box_h / 2.0

    lx = int(round(cx - new_w / 2.0))
    ly = int(round(cy - new_h / 2.0))
    rx = int(round(cx + new_w / 2.0))
    ry = int(round(cy + new_h / 2.0))
    if rx <= lx:
        rx = lx + 1
    if ry <= ly:
        ry = ly + 1

    ix1 = max(0, lx)
    iy1 = max(0, ly)
    ix2 = min(src_w, rx)
    iy2 = min(src_h, ry)
    if ix2 <= ix1 or iy2 <= iy1:
        raise BiometricSecurityError("Invalid anti-spoof crop dimensions.")
    patch = frame_bgr[iy1:iy2, ix1:ix2]

    pad_left = max(0, -lx)
    pad_top = max(0, -ly)
    pad_right = max(0, rx - src_w)
    pad_bottom = max(0, ry - src_h)
    if pad_left or pad_top or pad_right or pad_bottom:
        patch = np.pad(
            patch,
            ((pad_top, pad_bottom), (pad_left, pad_right), (0, 0)),
            mode="edge",
        )
    return _cv2_resize(patch, (int(out_size[0]), int(out_size[1])))


@dataclass(frozen=True)
class PoseMetrics:
    roll_deg: float
    yaw_signed: float
    yaw_ratio: float
    pitch_signed: float
    pitch_offset: float
    valid_geometry: bool


def compute_pose_metrics(kps5: np.ndarray) -> PoseMetrics:
    """Compute roll angle, signed yaw ratio, and normalized pitch ratio from 5 keypoints."""
    pts = np.asarray(kps5, dtype=np.float64)
    if pts.shape != (5, 2) or not np.all(np.isfinite(pts)):
        return PoseMetrics(999.0, 0.0, 999.0, 0.5, 999.0, False)

    left_eye, right_eye, nose, mouth_left, mouth_right = pts
    if right_eye[0] <= left_eye[0]:
        return PoseMetrics(999.0, 0.0, 999.0, 0.5, 999.0, False)

    dx = right_eye[0] - left_eye[0]
    dy = right_eye[1] - left_eye[1]
    eye_dist = math.hypot(dx, dy)
    if eye_dist < 8.0:
        return PoseMetrics(999.0, 0.0, 999.0, 0.5, 999.0, False)

    roll_deg = abs(math.degrees(math.atan2(dy, dx)))
    eye_mid = 0.5 * (left_eye + right_eye)
    mouth_mid = 0.5 * (mouth_left + mouth_right)
    vertical_span = mouth_mid[1] - eye_mid[1]
    if vertical_span < 8.0:
        return PoseMetrics(roll_deg, 0.0, 999.0, 0.5, 999.0, False)

    yaw_signed = float((nose[0] - eye_mid[0]) / eye_dist)
    pitch_signed = float((nose[1] - eye_mid[1]) / vertical_span)
    pitch_offset = abs(pitch_signed - 0.50)
    return PoseMetrics(
        roll_deg=float(roll_deg),
        yaw_signed=yaw_signed,
        yaw_ratio=abs(yaw_signed),
        pitch_signed=pitch_signed,
        pitch_offset=float(pitch_offset),
        valid_geometry=True,
    )


def compute_ear_106(landmarks_106: np.ndarray) -> float:
    """Compute Eye Aspect Ratio (EAR) from InsightFace 106-point 2D landmarks."""
    pts = np.asarray(landmarks_106, dtype=np.float64)
    if pts.shape != (106, 2) or not np.all(np.isfinite(pts)):
        raise BiometricSecurityError("Invalid 106-point landmark array.")

    def _eye_ear(outer_idx: int, inner_idx: int, upper: Sequence[int], lower: Sequence[int]) -> float:
        horiz = float(np.linalg.norm(pts[outer_idx] - pts[inner_idx]))
        if horiz <= 1e-6:
            return 0.0
        verts = [float(np.linalg.norm(pts[u] - pts[l])) for u, l in zip(upper, lower)]
        return float(sum(verts) / (len(verts) * horiz))

    left_ear = _eye_ear(35, 39, (41, 40, 42), (36, 33, 37))
    right_ear = _eye_ear(93, 89, (95, 94, 96), (90, 87, 91))
    return 0.5 * (left_ear + right_ear)


# ---------------------------------------------------------------------------
# ONNX Runtime Model Wrappers (SCRFD, MiniFASNet ensemble, 2d106det, ArcFace)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FaceDetection:
    bbox: np.ndarray  # shape (4,) [x1, y1, x2, y2]
    confidence: float
    kps: np.ndarray  # shape (5, 2)


def _nms_xyxy(dets: np.ndarray, thresh: float = 0.4) -> List[int]:
    """Pure-NumPy Non-Maximum Suppression on [x1, y1, x2, y2, score] rows."""
    x1, y1, x2, y2, scores = (dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4])
    areas = np.maximum(0.0, x2 - x1 + 1.0) * np.maximum(0.0, y2 - y1 + 1.0)
    order = scores.argsort()[::-1]
    keep: List[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1 + 1.0) * np.maximum(0.0, yy2 - yy1 + 1.0)
        iou = inter / np.maximum(1e-6, areas[i] + areas[order[1:]] - inter)
        inds = np.where(iou <= thresh)[0]
        order = order[inds + 1]
    return keep


class SCRFDDetector:
    """Direct ONNX Runtime wrapper for InsightFace SCRFD det_10g."""

    def __init__(
        self,
        model_path: str,
        providers: Sequence[str],
        det_size: Tuple[int, int] = (480, 480),
        raw_threshold: float = 0.40,
        nms_thresh: float = 0.40,
        session: Any = None,
    ) -> None:
        self.model_path = model_path
        self.det_size = (int(det_size[0]), int(det_size[1]))
        self.raw_threshold = float(raw_threshold)
        self.nms_thresh = float(nms_thresh)
        self._feat_strides = (8, 16, 32)
        self._num_anchors = 2
        self._center_cache: Dict[Tuple[int, int, int], np.ndarray] = {}

        if session is not None:
            self.session = session
        else:
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            self.session = ort.InferenceSession(
                model_path, sess_options=opts, providers=list(providers)
            )
        self.input_name = self.session.get_inputs()[0].name
        self.output_names = [o.name for o in self.session.get_outputs()]

    def _anchor_centers(self, height: int, width: int, stride: int) -> np.ndarray:
        key = (height, width, stride)
        cached = self._center_cache.get(key)
        if cached is not None:
            return cached
        centers = np.stack(np.mgrid[:height, :width][::-1], axis=-1).astype(np.float32)
        centers = (centers * float(stride)).reshape((-1, 2))
        centers = np.stack([centers] * self._num_anchors, axis=1).reshape((-1, 2))
        if len(self._center_cache) < 32:
            self._center_cache[key] = centers
        return centers

    def detect(self, frame_bgr: np.ndarray) -> List[FaceDetection]:
        """Detect faces and 5-point landmarks in a BGR image."""
        h, w = frame_bgr.shape[:2]
        in_w, in_h = self.det_size
        im_ratio = float(h) / float(w)
        model_ratio = float(in_h) / float(in_w)
        if im_ratio > model_ratio:
            new_h = in_h
            new_w = max(1, int(new_h / im_ratio))
        else:
            new_w = in_w
            new_h = max(1, int(new_w * im_ratio))
        det_scale = float(new_h) / float(h)

        resized = _cv2_resize(frame_bgr, (new_w, new_h))
        canvas = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        canvas[:new_h, :new_w, :] = resized
        rgb = _cv2_bgr_to_rgb(canvas).astype(np.float32)
        blob = np.transpose((rgb - 127.5) / 128.0, (2, 0, 1))[None, ...].astype(np.float32)

        net_outs = self.session.run(self.output_names, {self.input_name: blob})
        fmc = len(self._feat_strides)
        scores_list: List[np.ndarray] = []
        bboxes_list: List[np.ndarray] = []
        kpss_list: List[np.ndarray] = []

        for idx, stride in enumerate(self._feat_strides):
            scores = np.asarray(net_outs[idx], dtype=np.float32)
            bbox_preds = np.asarray(net_outs[idx + fmc], dtype=np.float32) * float(stride)
            kps_preds = np.asarray(net_outs[idx + fmc * 2], dtype=np.float32) * float(stride)
            if scores.ndim == 3:
                scores = scores[0]
            if bbox_preds.ndim == 3:
                bbox_preds = bbox_preds[0]
            if kps_preds.ndim == 3:
                kps_preds = kps_preds[0]

            feat_h = in_h // stride
            feat_w = in_w // stride
            centers = self._anchor_centers(feat_h, feat_w, stride)

            x1 = centers[:, 0] - bbox_preds[:, 0]
            y1 = centers[:, 1] - bbox_preds[:, 1]
            x2 = centers[:, 0] + bbox_preds[:, 2]
            y2 = centers[:, 1] + bbox_preds[:, 3]
            bboxes = np.stack([x1, y1, x2, y2], axis=-1)

            kps = np.empty((centers.shape[0], 5, 2), dtype=np.float32)
            for p_idx in range(5):
                kps[:, p_idx, 0] = centers[:, 0] + kps_preds[:, p_idx * 2]
                kps[:, p_idx, 1] = centers[:, 1] + kps_preds[:, p_idx * 2 + 1]

            pos = np.where(scores.reshape(-1) >= self.raw_threshold)[0]
            if pos.size == 0:
                continue
            scores_list.append(scores[pos].reshape(-1, 1))
            bboxes_list.append(bboxes[pos])
            kpss_list.append(kps[pos])

        if not scores_list:
            return []

        all_scores = np.vstack(scores_list).reshape(-1)
        all_bboxes = np.vstack(bboxes_list) / det_scale
        all_kps = np.vstack(kpss_list) / det_scale

        order = all_scores.argsort()[::-1]
        pre_dets = np.hstack([all_bboxes, all_scores[:, None]]).astype(np.float32)[order]
        all_kps = all_kps[order]
        keep = _nms_xyxy(pre_dets, thresh=self.nms_thresh)

        detections: List[FaceDetection] = []
        for k in keep:
            detections.append(
                FaceDetection(
                    bbox=pre_dets[k, :4].astype(np.float32),
                    confidence=float(pre_dets[k, 4]),
                    kps=all_kps[k].astype(np.float32),
                )
            )
        return detections


class PassiveAntiSpoofEnsemble:
    """Silent-Face-Anti-Spoofing ensemble averaging MiniFASNetV2 & MiniFASNetV1SE softmax."""

    def __init__(
        self,
        v2_path: str,
        v1se_path: str,
        providers: Sequence[str],
        v2_scale: float = 2.7,
        v1se_scale: float = 4.0,
        v2_session: Any = None,
        v1se_session: Any = None,
    ) -> None:
        self.v2_scale = float(v2_scale)
        self.v1se_scale = float(v1se_scale)
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self.v2_sess = v2_session or ort.InferenceSession(
            v2_path, sess_options=opts, providers=list(providers)
        )
        self.v1se_sess = v1se_session or ort.InferenceSession(
            v1se_path, sess_options=opts, providers=list(providers)
        )
        self.v2_in = self.v2_sess.get_inputs()[0].name
        self.v1se_in = self.v1se_sess.get_inputs()[0].name

    @staticmethod
    def _to_tensor_bgr(crop_bgr_80: np.ndarray) -> np.ndarray:
        return np.transpose(crop_bgr_80, (2, 0, 1))[None, ...].astype(np.float32)

    def predict(
        self,
        frame_bgr: np.ndarray,
        bbox_xyxy: Sequence[float],
    ) -> Dict[str, Any]:
        """Run both scales, compute per-model softmax, average probabilities, classify."""
        crop_v2 = crop_anti_spoof(frame_bgr, bbox_xyxy, scale=self.v2_scale, out_size=(80, 80))
        crop_v1 = crop_anti_spoof(frame_bgr, bbox_xyxy, scale=self.v1se_scale, out_size=(80, 80))

        logits_v2 = self.v2_sess.run(None, {self.v2_in: self._to_tensor_bgr(crop_v2)})[0][0]
        logits_v1 = self.v1se_sess.run(None, {self.v1se_in: self._to_tensor_bgr(crop_v1)})[0][0]

        probs_v2 = softmax(logits_v2)
        probs_v1 = softmax(logits_v1)
        avg_probs = ((probs_v2 + probs_v1) / 2.0).astype(np.float32)
        pred_class = int(np.argmax(avg_probs))
        return {
            "pred_class": pred_class,
            "is_real_class": pred_class == 1,
            "live_prob": float(avg_probs[1]),
            "print_prob": float(avg_probs[0]),
            "replay_prob": float(avg_probs[2]),
            "v2_live_prob": float(probs_v2[1]),
            "v1se_live_prob": float(probs_v1[1]),
            "avg_probs": [float(x) for x in avg_probs],
        }


class Landmark106Estimator:
    """Direct ONNX Runtime wrapper for InsightFace 2d106det 106-point landmarks."""

    def __init__(
        self,
        model_path: str,
        providers: Sequence[str],
        session: Any = None,
    ) -> None:
        if session is not None:
            self.session = session
        else:
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            self.session = ort.InferenceSession(
                model_path, sess_options=opts, providers=list(providers)
            )
        self.input_name = self.session.get_inputs()[0].name

    def predict(self, frame_bgr: np.ndarray, bbox_xyxy: Sequence[float]) -> np.ndarray:
        """Predict (106, 2) landmarks in original frame pixel coordinates."""
        x1, y1, x2, y2 = [float(v) for v in bbox_xyxy[:4]]
        w = max(1.0, x2 - x1)
        h = max(1.0, y2 - y1)
        cx = (x1 + x2) * 0.5
        cy = (y1 + y2) * 0.5
        scale = 192.0 / (max(w, h) * 1.5)
        m = np.array(
            [[scale, 0.0, 96.0 - scale * cx], [0.0, scale, 96.0 - scale * cy]],
            dtype=np.float32,
        )
        warped_bgr = _warp_affine_bgr(frame_bgr, m, (192, 192))
        rgb = _cv2_bgr_to_rgb(warped_bgr).astype(np.float32)
        blob = np.transpose(rgb, (2, 0, 1))[None, ...].astype(np.float32)
        out = np.asarray(self.session.run(None, {self.input_name: blob})[0], dtype=np.float32)
        pred = out.reshape((-1, 2))
        if pred.shape[0] < 106:
            raise BiometricSecurityError("2d106det returned fewer than 106 landmarks.")
        pred_192 = (pred[:106] + 1.0) * 96.0
        pts = (pred_192 - 96.0) / scale + np.array([cx, cy], dtype=np.float32)
        return pts.astype(np.float32)


class ArcFaceEmbedder:
    """Direct ONNX Runtime wrapper for InsightFace w600k_r50 ArcFace embedder."""

    def __init__(
        self,
        model_path: str,
        providers: Sequence[str],
        session: Any = None,
    ) -> None:
        if session is not None:
            self.session = session
        else:
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            self.session = ort.InferenceSession(
                model_path, sess_options=opts, providers=list(providers)
            )
        self.input_name = self.session.get_inputs()[0].name

    def embed_from_aligned(self, aligned_bgr_112: np.ndarray) -> np.ndarray:
        """Compute L2-normalized 512-D embedding from an already aligned 112x112 BGR crop."""
        if aligned_bgr_112.shape != (112, 112, 3):
            raise BiometricSecurityError("ArcFace requires a 112x112x3 BGR face alignment.")
        rgb = _cv2_bgr_to_rgb(aligned_bgr_112).astype(np.float32)
        normed = (rgb - 127.5) / 127.5
        blob = np.transpose(normed, (2, 0, 1))[None, ...].astype(np.float32)
        feat = np.asarray(self.session.run(None, {self.input_name: blob})[0], dtype=np.float32)
        vec = feat.reshape(-1)
        if vec.shape[0] != 512:
            raise BiometricSecurityError(
                f"Expected 512-D ArcFace embedding, got {vec.shape[0]}-D."
            )
        return l2_normalize(vec)

    def embed(self, frame_bgr: np.ndarray, kps5: np.ndarray) -> np.ndarray:
        """Align face via 5 keypoints to 112x112 and return L2-normalized 512-D embedding."""
        aligned = align_face_112(frame_bgr, kps5, image_size=112)
        return self.embed_from_aligned(aligned)


# ---------------------------------------------------------------------------
# Stage A & Stage C State Trackers (Freeze guard, Quality gate, Challenge, Consensus)
# ---------------------------------------------------------------------------


class FrameGuard:
    """Rejects malformed, black/flat, or frozen/identical virtual camera frames."""

    def __init__(self, max_identical_frames: int = 2) -> None:
        self.max_identical_frames = max(2, int(max_identical_frames))
        self._last_hash: Optional[str] = None
        self._identical_streak: int = 0

    def reset(self) -> None:
        self._last_hash = None
        self._identical_streak = 0

    def check(self, frame_bgr: Any, cfg: BiometricConfig) -> Optional[str]:
        if not isinstance(frame_bgr, np.ndarray) or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            return "invalid_frame"
        h, w = frame_bgr.shape[:2]
        if h < 120 or w < 120 or frame_bgr.dtype != np.uint8:
            return "invalid_frame"

        gray = _cv2_bgr_to_gray(frame_bgr)
        mean_luma = float(np.mean(gray))
        std_luma = float(np.std(gray))
        if (
            mean_luma < cfg.frame_min_brightness
            or mean_luma > cfg.frame_max_brightness
            or std_luma < cfg.frame_min_std
        ):
            return "black_or_flat_frame"

        digest = hashlib.sha256(np.ascontiguousarray(frame_bgr).tobytes()).hexdigest()
        if self._last_hash == digest:
            self._identical_streak += 1
        else:
            self._last_hash = digest
            self._identical_streak = 1

        if self._identical_streak >= self.max_identical_frames:
            return "frozen_feed"
        return None


@dataclass
class StageAResult:
    passed: bool
    reason: str
    detection: Optional[FaceDetection] = None
    pose: Optional[PoseMetrics] = None
    laplacian_var: float = 0.0
    face_brightness: float = 0.0
    face_luma_std: float = 0.0
    face_count: int = 0


def assess_stage_a(
    frame_bgr: np.ndarray,
    detector: SCRFDDetector,
    cfg: BiometricConfig,
    frame_guard: Optional[FrameGuard] = None,
    during_challenge: bool = False,
) -> StageAResult:
    """Execute Stage A fail-closed quality, freeze, single-face, blur, lighting & pose gates."""
    if (
        not isinstance(frame_bgr, np.ndarray)
        or frame_bgr.size == 0
        or frame_bgr.ndim != 3
        or frame_bgr.shape[2] != 3
        or frame_bgr.dtype != np.uint8
    ):
        return StageAResult(passed=False, reason="invalid_frame")

    if frame_guard is not None:
        guard_err = frame_guard.check(frame_bgr, cfg)
        if guard_err is not None:
            return StageAResult(passed=False, reason=guard_err)

    try:
        detections = detector.detect(frame_bgr)
    except Exception:
        return StageAResult(passed=False, reason="detector_error", face_count=0)
    if not isinstance(detections, (list, tuple)):
        return StageAResult(passed=False, reason="detector_error", face_count=0)
    if len(detections) == 0:
        return StageAResult(passed=False, reason="no_face", face_count=0)
    if len(detections) > 1:
        return StageAResult(passed=False, reason="multi_face", face_count=len(detections))

    det = detections[0]
    if det.confidence < cfg.min_det_confidence:
        return StageAResult(
            passed=False,
            reason="low_det_confidence",
            detection=det,
            face_count=1,
        )

    h, w = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in det.bbox]
    bw = x2 - x1
    bh = y2 - y1
    if bw < cfg.min_face_px or bh < cfg.min_face_px:
        return StageAResult(
            passed=False, reason="face_too_small", detection=det, face_count=1
        )

    cx1, cy1 = max(0, int(x1)), max(0, int(y1))
    cx2, cy2 = min(w, int(x2)), min(h, int(y2))
    vis_w = cx2 - cx1
    vis_h = cy2 - cy1
    # Require >= 75% of face box and core eyes+nose keypoints inside frame bounds.
    eyes_nose = np.asarray(det.kps[:3], dtype=np.float64)
    core_in_bounds = bool(
        np.all(eyes_nose[:, 0] >= 0.0)
        and np.all(eyes_nose[:, 0] < float(w))
        and np.all(eyes_nose[:, 1] >= 0.0)
        and np.all(eyes_nose[:, 1] < float(h))
    )
    if (
        not core_in_bounds
        or vis_w < max(24.0, 0.75 * bw)
        or vis_h < max(24.0, 0.75 * bh)
    ):
        return StageAResult(
            passed=False, reason="face_out_of_bounds", detection=det, face_count=1
        )

    crop_gray = _cv2_bgr_to_gray(frame_bgr[cy1:cy2, cx1:cx2])
    lap_var = laplacian_variance(crop_gray)
    face_bright = float(np.mean(crop_gray))
    face_std = float(np.std(crop_gray))

    lap_min = max(12.0, cfg.min_laplacian_var * 0.80) if during_challenge else cfg.min_laplacian_var
    if lap_var < lap_min:
        return StageAResult(
            passed=False,
            reason="blurry_frame",
            detection=det,
            laplacian_var=lap_var,
            face_brightness=face_bright,
            face_luma_std=face_std,
            face_count=1,
        )

    if (
        face_bright < cfg.min_brightness
        or face_bright > cfg.max_brightness
        or face_std < cfg.min_luma_std
    ):
        return StageAResult(
            passed=False,
            reason="bad_lighting",
            detection=det,
            laplacian_var=lap_var,
            face_brightness=face_bright,
            face_luma_std=face_std,
            face_count=1,
        )

    pose = compute_pose_metrics(det.kps)
    roll_lim = max(cfg.max_roll_deg, 32.0) if during_challenge else cfg.max_roll_deg
    yaw_lim = cfg.challenge_max_yaw if during_challenge else cfg.max_yaw_ratio
    pitch_lim = cfg.challenge_max_pitch if during_challenge else cfg.max_pitch_offset
    if (
        not pose.valid_geometry
        or pose.roll_deg > roll_lim
        or pose.yaw_ratio > yaw_lim
        or pose.pitch_offset > pitch_lim
    ):
        return StageAResult(
            passed=False,
            reason="extreme_pose",
            detection=det,
            pose=pose,
            laplacian_var=lap_var,
            face_brightness=face_bright,
            face_luma_std=face_std,
            face_count=1,
        )

    return StageAResult(
        passed=True,
        reason="ok",
        detection=det,
        pose=pose,
        laplacian_var=lap_var,
        face_brightness=face_bright,
        face_luma_std=face_std,
        face_count=1,
    )


CHALLENGE_PROMPTS = {
    "blink": "Blink naturally once",
    "turn_left": "Turn head slightly LEFT",
    "turn_right": "Turn head slightly RIGHT",
    "nod_down": "Nod head slightly DOWN",
}


@dataclass(frozen=True)
class ChallengeProgress:
    challenge: str
    prompt: str
    status: str  # "pending", "passed", "failed"
    reason: str
    ear: Optional[float] = None
    delta_yaw: Optional[float] = None
    delta_pitch: Optional[float] = None


class ActiveChallengeSession:
    """Randomized quick active liveness challenge tracked over consecutive live frames."""

    def __init__(
        self,
        challenge: Optional[str] = None,
        pool: Sequence[str] = ("blink", "turn_left", "turn_right", "nod_down"),
        timeout_s: float = 8.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.challenge = challenge or secrets.choice(list(pool))
        self.prompt = CHALLENGE_PROMPTS.get(self.challenge, f"Perform {self.challenge}")
        self.timeout_s = float(timeout_s)
        self._clock = clock
        self._started_at: Optional[float] = None
        self.passed = False
        self.failed_reason: Optional[str] = None
        self._baseline_ear: Optional[float] = None
        self._min_closed_ear: Optional[float] = None
        self._baseline_yaw: Optional[float] = None
        self._baseline_pitch: Optional[float] = None
        self._baseline_center: Optional[Tuple[float, float]] = None
        self._baseline_diag: Optional[float] = None
        self._blink_saw_closed = False

    def remaining_s(self) -> float:
        if self._started_at is None:
            return self.timeout_s
        return max(0.0, self.timeout_s - (float(self._clock()) - self._started_at))

    def update(
        self,
        frame_bgr: np.ndarray,
        det: FaceDetection,
        pose: PoseMetrics,
        landmark_est: Landmark106Estimator,
    ) -> ChallengeProgress:
        """Update challenge tracker after Stage A & Stage B have passed."""
        if self.passed:
            return ChallengeProgress(
                self.challenge, self.prompt, "passed", "challenge_passed"
            )
        if self.failed_reason is not None:
            return ChallengeProgress(
                self.challenge, self.prompt, "failed", self.failed_reason
            )
        now = float(self._clock())
        if self._started_at is not None and (now - self._started_at) > self.timeout_s:
            self.failed_reason = "challenge_timeout"
            return ChallengeProgress(
                self.challenge, self.prompt, "failed", "challenge_timeout"
            )

        pts_106 = landmark_est.predict(frame_bgr, det.bbox)
        ear = compute_ear_106(pts_106)

        x1, y1, x2, y2 = [float(v) for v in det.bbox]
        cx = 0.5 * (x1 + x2)
        cy = 0.5 * (y1 + y2)
        diag = max(1.0, math.hypot(x2 - x1, y2 - y1))

        if self._baseline_center is None:
            self._started_at = now
            self._baseline_ear = ear
            self._baseline_yaw = pose.yaw_signed
            self._baseline_pitch = pose.pitch_signed
            self._baseline_center = (cx, cy)
            self._baseline_diag = diag
            return ChallengeProgress(
                self.challenge,
                self.prompt,
                "pending",
                "baseline_captured",
                ear=ear,
                delta_yaw=0.0,
                delta_pitch=0.0,
            )

        center_shift = math.hypot(
            cx - self._baseline_center[0], cy - self._baseline_center[1]
        ) / max(1.0, self._baseline_diag or diag)
        delta_yaw = pose.yaw_signed - float(self._baseline_yaw or 0.0)
        delta_pitch = pose.pitch_signed - float(self._baseline_pitch or 0.0)

        # Rigid planar sliding of a printed card shifts bbox strongly without internal 3D parallax.
        if (
            self.challenge in ("turn_left", "turn_right", "nod_down")
            and center_shift > 0.38
            and abs(delta_yaw) < 0.06
            and abs(delta_pitch) < 0.05
        ):
            self.failed_reason = "challenge_slide_spoof"
            return ChallengeProgress(
                self.challenge,
                self.prompt,
                "failed",
                "challenge_slide_spoof",
                ear=ear,
                delta_yaw=delta_yaw,
                delta_pitch=delta_pitch,
            )

        if self.challenge == "blink":
            base_ear = max(float(self._baseline_ear or ear), 0.16)
            if not self._blink_saw_closed:
                # Raise open baseline before blink occurs so slight squinting initially won't lock low.
                if ear > base_ear:
                    self._baseline_ear = ear
                    base_ear = ear
                close_thresh = min(0.20, base_ear * 0.78)
                if ear <= close_thresh or (base_ear - ear) >= 0.040:
                    self._blink_saw_closed = True
                    self._min_closed_ear = ear
                    return ChallengeProgress(
                        self.challenge, self.prompt, "pending", "blink_closing", ear=ear
                    )
            else:
                if self._min_closed_ear is None or ear < self._min_closed_ear:
                    self._min_closed_ear = ear
                reopen_thresh = max(
                    float(self._min_closed_ear) + 0.030,
                    min(0.20, base_ear * 0.84),
                )
                if ear >= reopen_thresh:
                    self.passed = True
                    return ChallengeProgress(
                        self.challenge, self.prompt, "passed", "challenge_passed", ear=ear
                    )
                return ChallengeProgress(
                    self.challenge, self.prompt, "pending", "blink_reopening", ear=ear
                )

        elif self.challenge == "turn_left":
            # Unmirrored camera coordinates: physical left turn shifts nose toward +x.
            if delta_yaw >= 0.065:
                self.passed = True
                return ChallengeProgress(
                    self.challenge,
                    self.prompt,
                    "passed",
                    "challenge_passed",
                    ear=ear,
                    delta_yaw=delta_yaw,
                )
            reason = (
                "turn_opposite_left"
                if delta_yaw <= -0.05
                else ("turn_more" if delta_yaw >= 0.025 else "challenge_in_progress")
            )
            return ChallengeProgress(
                self.challenge,
                self.prompt,
                "pending",
                reason,
                ear=ear,
                delta_yaw=delta_yaw,
                delta_pitch=delta_pitch,
            )

        elif self.challenge == "turn_right":
            # Unmirrored camera coordinates: physical right turn shifts nose toward -x.
            if delta_yaw <= -0.065:
                self.passed = True
                return ChallengeProgress(
                    self.challenge,
                    self.prompt,
                    "passed",
                    "challenge_passed",
                    ear=ear,
                    delta_yaw=delta_yaw,
                )
            reason = (
                "turn_opposite_right"
                if delta_yaw >= 0.05
                else ("turn_more" if delta_yaw <= -0.025 else "challenge_in_progress")
            )
            return ChallengeProgress(
                self.challenge,
                self.prompt,
                "pending",
                reason,
                ear=ear,
                delta_yaw=delta_yaw,
                delta_pitch=delta_pitch,
            )

        elif self.challenge == "nod_down":
            if delta_pitch >= 0.055:
                self.passed = True
                return ChallengeProgress(
                    self.challenge,
                    self.prompt,
                    "passed",
                    "challenge_passed",
                    ear=ear,
                    delta_pitch=delta_pitch,
                )
            if delta_pitch >= 0.02:
                return ChallengeProgress(
                    self.challenge,
                    self.prompt,
                    "pending",
                    "nod_more",
                    ear=ear,
                    delta_yaw=delta_yaw,
                    delta_pitch=delta_pitch,
                )

        return ChallengeProgress(
            self.challenge,
            self.prompt,
            "pending",
            "challenge_in_progress",
            ear=ear,
            delta_yaw=delta_yaw,
            delta_pitch=delta_pitch,
        )


class ConsensusTracker:
    """Stage E tracker requiring N consecutive valid live frames within time window W."""

    def __init__(
        self,
        required_frames: int = 5,
        window_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.required_frames = max(2, int(required_frames))
        self.window_s = float(window_s)
        self._clock = clock
        self._timestamps: List[float] = []

    def reset(self) -> None:
        self._timestamps.clear()

    @property
    def count(self) -> int:
        return len(self._timestamps)

    def record_valid_frame(self) -> Tuple[int, bool]:
        """Record a Stage A+B+C+D passing frame; returns (streak_len, reached_consensus)."""
        now = float(self._clock())
        self._timestamps.append(now)
        cutoff = now - self.window_s
        self._timestamps = [t for t in self._timestamps if t >= cutoff]
        return len(self._timestamps), len(self._timestamps) >= self.required_frames


# ---------------------------------------------------------------------------
# Encrypted Owner Embedding Storage (AES-256-GCM + OS Keyring)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BiometricProfile:
    owner_name: str
    embeddings: np.ndarray  # shape (N, 512), L2-normalized
    centroid: np.ndarray  # shape (512,), L2-normalized
    created_utc: str
    model_id: str = "w600k_r50"


class EncryptedEmbeddingStore:
    """Encrypts owner embeddings at rest with AES-256-GCM using an OS keyring secret."""

    _AAD = b"JARVIS-BIOMETRIC-PROFILE-V1"

    def __init__(
        self,
        profile_path: str,
        service_name: str = "JARVIS_BiometricAuth",
        account_name: str = "owner_aes_gcm_key_v1",
        keyring_backend: Any = None,
    ) -> None:
        self.profile_path = profile_path
        self.service_name = service_name
        self.account_name = account_name
        self._keyring = keyring_backend if keyring_backend is not None else keyring

    def _get_key(self, create_if_missing: bool) -> bytes:
        raw_b64 = self._keyring.get_password(self.service_name, self.account_name)
        if raw_b64:
            try:
                key = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
            except Exception as exc:
                raise BiometricSecurityError(
                    "Corrupted biometric encryption key in OS keyring."
                ) from exc
            if len(key) != 32:
                raise BiometricSecurityError(
                    "Invalid AES-256 key length retrieved from OS keyring."
                )
            return key
        if not create_if_missing:
            raise BiometricSecurityError(
                "Biometric encryption key not found in OS keyring (fail-closed)."
            )
        key = os.urandom(32)
        self._keyring.set_password(
            self.service_name,
            self.account_name,
            base64.urlsafe_b64encode(key).decode("ascii"),
        )
        return key

    def has_profile(self) -> bool:
        return os.path.isfile(self.profile_path)

    def save_profile(
        self,
        owner_name: str,
        embeddings: np.ndarray,
    ) -> BiometricProfile:
        """Encrypt and atomically persist owner multi-pose embeddings and centroid."""
        arr = np.asarray(embeddings, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr[None, :]
        if arr.ndim != 2 or arr.shape[0] < 1 or arr.shape[1] != 512:
            raise ValueError("Embeddings must have shape (N, 512) with N >= 1.")
        normed = l2_normalize(arr)
        centroid = l2_normalize(np.mean(normed, axis=0))
        created_utc = datetime.now(timezone.utc).isoformat()

        payload = {
            "version": 1,
            "owner_name": str(owner_name),
            "model_id": "w600k_r50",
            "embedding_dim": 512,
            "created_utc": created_utc,
            "embeddings": [[float(x) for x in row] for row in normed],
            "centroid": [float(x) for x in centroid],
        }
        key = self._get_key(create_if_missing=True)
        nonce = os.urandom(12)
        ciphertext = AESGCM(key).encrypt(
            nonce,
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            self._AAD,
        )
        envelope = {
            "version": 1,
            "cipher": "AES-256-GCM",
            "kdf": "os-keyring",
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }
        parent = os.path.dirname(os.path.abspath(self.profile_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.profile_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(envelope, f, indent=2)
        os.replace(tmp, self.profile_path)
        return BiometricProfile(
            owner_name=str(owner_name),
            embeddings=normed,
            centroid=centroid,
            created_utc=created_utc,
        )

    def load_profile(self) -> BiometricProfile:
        """Decrypt and validate stored biometric profile; fails closed on any error."""
        if not os.path.isfile(self.profile_path):
            raise BiometricSecurityError(
                f"Enrolled biometric profile not found at '{self.profile_path}'."
            )
        try:
            with open(self.profile_path, "r", encoding="utf-8") as f:
                envelope = json.load(f)
            if not isinstance(envelope, dict) or envelope.get("version") != 1:
                raise BiometricSecurityError("Unsupported encrypted profile format.")
            nonce = base64.b64decode(envelope["nonce"])
            ciphertext = base64.b64decode(envelope["ciphertext"])
        except BiometricSecurityError:
            raise
        except Exception as exc:
            raise BiometricSecurityError(
                f"Corrupted biometric profile envelope: {exc}"
            ) from exc

        key = self._get_key(create_if_missing=False)
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, self._AAD)
            data = json.loads(plaintext.decode("utf-8"))
        except InvalidTag as exc:
            raise BiometricSecurityError(
                "Biometric profile authentication tag verification failed (tampered or wrong key)."
            ) from exc
        except Exception as exc:
            raise BiometricSecurityError(
                f"Failed to parse decrypted biometric profile: {exc}"
            ) from exc

        try:
            model_id = str(data.get("model_id", "w600k_r50"))
            emb_dim = int(data.get("embedding_dim", 512))
            if model_id != "w600k_r50" or emb_dim != 512:
                raise ValueError(
                    f"Incompatible stored template metadata (model_id={model_id!r}, dim={emb_dim}). "
                    "Re-enroll with: python -m security.biometric_auth --enroll"
                )
            embs = l2_normalize(np.asarray(data["embeddings"], dtype=np.float32))
            centroid = l2_normalize(np.asarray(data["centroid"], dtype=np.float32))
            if embs.ndim != 2 or embs.shape[0] < 1 or embs.shape[1] != 512 or centroid.shape != (512,):
                raise ValueError(
                    "Unexpected embedding dimension. "
                    "Re-enroll with: python -m security.biometric_auth --enroll"
                )
        except Exception as exc:
            raise BiometricSecurityError(
                f"Invalid decrypted embedding payload: {exc}"
            ) from exc

        return BiometricProfile(
            owner_name=str(data.get("owner_name", "Owner")),
            embeddings=embs,
            centroid=centroid,
            created_utc=str(data.get("created_utc", "")),
            model_id=model_id,
        )


# ---------------------------------------------------------------------------
# Append-Only Numeric Security Audit Logger (Never Stores Images)
# ---------------------------------------------------------------------------


class SecurityAuditLogger:
    """Append-only JSONL security audit log recording events and numeric scores only."""

    _FORBIDDEN_SCORE_KEYS = frozenset({"image", "frame", "embedding", "token", "key"})

    def __init__(self, log_path: str) -> None:
        self.log_path = log_path
        self._lock = threading.Lock()

    def log_event(
        self,
        event: str,
        stage: str,
        reason: str,
        scores: Optional[Dict[str, Any]] = None,
    ) -> None:
        clean_scores: Dict[str, Any] = {}
        for k, v in (scores or {}).items():
            kl = str(k).lower()
            if any(bad in kl for bad in self._FORBIDDEN_SCORE_KEYS):
                continue
            if isinstance(v, (bool, int, float, str)):
                clean_scores[str(k)] = v

        entry = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "event": str(event),
            "stage": str(stage),
            "reason": str(reason),
            "scores": clean_scores,
        }
        line = json.dumps(entry, separators=(",", ":")) + "\n"
        parent = os.path.dirname(os.path.abspath(self.log_path))
        with self._lock:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass

    def read_recent(self, limit: int = 50) -> List[Dict[str, Any]]:
        if not os.path.isfile(self.log_path):
            return []
        out: List[Dict[str, Any]] = []
        try:
            with open(self.log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()[-max(1, int(limit)) :]
            for line in reversed(lines):
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except OSError:
            return []
        return out


# ---------------------------------------------------------------------------
# Exponential Backoff Brute-Force Lockout Manager (HMAC-protected persistence)
# ---------------------------------------------------------------------------


class LockoutManager:
    """Persistent exponential-backoff lockout manager protecting against repeated failures."""

    def __init__(
        self,
        state_path: str,
        base_failures: int = 3,
        base_s: float = 15.0,
        max_s: float = 900.0,
        service_name: str = "JARVIS_BiometricAuth",
        hmac_account: str = "lockout_hmac_key_v1",
        keyring_backend: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state_path = state_path
        self.base_failures = max(1, int(base_failures))
        self.base_s = float(base_s)
        self.max_s = float(max_s)
        self.service_name = service_name
        self.hmac_account = hmac_account
        self._keyring = keyring_backend if keyring_backend is not None else keyring
        self._clock = clock
        self._lock = threading.Lock()

    def _get_hmac_key(self, create_if_missing: bool) -> Optional[bytes]:
        raw = self._keyring.get_password(self.service_name, self.hmac_account)
        if raw:
            try:
                key = base64.urlsafe_b64decode(raw.encode("ascii"))
                if len(key) >= 16:
                    return key
            except Exception:
                return None
        if not create_if_missing:
            return None
        key = os.urandom(32)
        self._keyring.set_password(
            self.service_name,
            self.hmac_account,
            base64.urlsafe_b64encode(key).decode("ascii"),
        )
        return key

    @staticmethod
    def _canonical_body(state: Dict[str, Any]) -> bytes:
        body = {
            "consecutive_failures": int(state.get("consecutive_failures", 0)),
            "locked_until": float(state.get("locked_until", 0.0)),
            "last_seen_ts": float(state.get("last_seen_ts", 0.0)),
            "last_reason": str(state.get("last_reason", "")),
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _load_state(self) -> Tuple[Dict[str, Any], bool]:
        if not os.path.isfile(self.state_path):
            return {
                "consecutive_failures": 0,
                "locked_until": 0.0,
                "last_seen_ts": 0.0,
                "last_reason": "",
            }, True
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            key = self._get_hmac_key(create_if_missing=False)
            if not key or not isinstance(raw, dict):
                return {}, False
            sig = str(raw.get("hmac", ""))
            expected = hmac.new(key, self._canonical_body(raw), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return {}, False
            return {
                "consecutive_failures": int(raw.get("consecutive_failures", 0)),
                "locked_until": float(raw.get("locked_until", 0.0)),
                "last_seen_ts": float(raw.get("last_seen_ts", 0.0)),
                "last_reason": str(raw.get("last_reason", "")),
            }, True
        except Exception:
            return {}, False

    def _save_state(self, state: Dict[str, Any]) -> None:
        key = self._get_hmac_key(create_if_missing=True)
        if not key:
            return
        body = {
            "consecutive_failures": int(state["consecutive_failures"]),
            "locked_until": float(state["locked_until"]),
            "last_seen_ts": float(state["last_seen_ts"]),
            "last_reason": str(state["last_reason"]),
        }
        sig = hmac.new(key, self._canonical_body(body), hashlib.sha256).hexdigest()
        body["hmac"] = sig
        parent = os.path.dirname(os.path.abspath(self.state_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(body, f, indent=2)
        os.replace(tmp, self.state_path)

    def remaining_lockout_s(self) -> float:
        with self._lock:
            now = float(self._clock())
            state, ok = self._load_state()
            if not ok:
                # Fail closed on tampered lockout file: engage full backoff penalty.
                tamper_state = {
                    "consecutive_failures": self.base_failures + 3,
                    "locked_until": now + self.max_s,
                    "last_seen_ts": now,
                    "last_reason": "lockout_state_tampered",
                }
                self._save_state(tamper_state)
                return self.max_s
            eff_now = max(now, float(state.get("last_seen_ts", 0.0)))
            if float(state.get("locked_until", 0.0)) > eff_now:
                return float(state["locked_until"] - eff_now)
            return 0.0

    def is_locked(self) -> bool:
        return self.remaining_lockout_s() > 0.0

    def record_failure(self, reason: str = "verify_failed") -> Tuple[int, float]:
        """Increment failure counter and apply exponential backoff once threshold reached."""
        with self._lock:
            now = float(self._clock())
            state, ok = self._load_state()
            if not ok:
                failures = self.base_failures + 3
                backoff = self.max_s
            else:
                failures = int(state.get("consecutive_failures", 0)) + 1
                backoff = 0.0
                if failures >= self.base_failures:
                    exp = failures - self.base_failures
                    backoff = min(self.max_s, self.base_s * (2.0**exp))
            locked_until = max(
                float(state.get("locked_until", 0.0)) if ok else 0.0,
                now + backoff,
            )
            new_state = {
                "consecutive_failures": failures,
                "locked_until": locked_until,
                "last_seen_ts": max(now, float(state.get("last_seen_ts", 0.0)) if ok else now),
                "last_reason": str(reason),
            }
            self._save_state(new_state)
            return failures, max(0.0, locked_until - now)

    def reset(self) -> None:
        with self._lock:
            now = float(self._clock())
            self._save_state(
                {
                    "consecutive_failures": 0,
                    "locked_until": 0.0,
                    "last_seen_ts": now,
                    "last_reason": "ok",
                }
            )


# ---------------------------------------------------------------------------
# Expiring In-Memory Privileged Session Manager
# ---------------------------------------------------------------------------


class BiometricSessionManager:
    """Holds an expiring in-memory session token gating privileged JARVIS actions."""

    def __init__(
        self,
        ttl_s: float = 900.0,
        idle_timeout_s: float = 300.0,
        audit_logger: Optional[SecurityAuditLogger] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_s = float(ttl_s)
        self.idle_timeout_s = float(idle_timeout_s)
        self._audit = audit_logger
        self._clock = clock
        self._lock = threading.RLock()
        self._token: Optional[str] = None
        self._subject: str = ""
        self._issued_at: float = 0.0
        self._last_activity: float = 0.0
        self._expires_at: float = 0.0
        self._last_reason: str = "never_unlocked"

    def issue_session(
        self,
        subject: str,
        auth_scores: Optional[Dict[str, Any]] = None,
    ) -> str:
        with self._lock:
            now = float(self._clock())
            token = secrets.token_urlsafe(32)
            self._token = token
            self._subject = str(subject)
            self._issued_at = now
            self._last_activity = now
            self._expires_at = now + self.ttl_s
            self._last_reason = "active"
            if self._audit is not None:
                self._audit.log_event(
                    "session_issued",
                    "session",
                    "biometric_unlock",
                    scores=auth_scores,
                )
            return token

    def _check_expiry_locked(self, now: float) -> bool:
        if self._token is None:
            return False
        if now >= self._expires_at:
            self._token = None
            self._last_reason = "session_ttl_expired"
            if self._audit is not None:
                self._audit.log_event("session_revoked", "session", "session_ttl_expired")
            return False
        if (now - self._last_activity) > self.idle_timeout_s:
            self._token = None
            self._last_reason = "session_idle_expired"
            if self._audit is not None:
                self._audit.log_event("session_revoked", "session", "session_idle_expired")
            return False
        return True

    def is_unlocked(self) -> bool:
        with self._lock:
            return self._check_expiry_locked(float(self._clock()))

    def touch(self) -> bool:
        with self._lock:
            now = float(self._clock())
            if not self._check_expiry_locked(now):
                return False
            self._last_activity = now
            return True

    def lock(self, reason: str = "manual_lock") -> None:
        with self._lock:
            was_unlocked = self._token is not None
            self._token = None
            self._last_reason = str(reason)
            if was_unlocked and self._audit is not None:
                self._audit.log_event("session_revoked", "session", str(reason))

    def authorize(
        self,
        token: Optional[str],
        action: str = "",
        touch: bool = True,
    ) -> bool:
        """Return True iff session is unexpired and `token` matches in constant time."""
        with self._lock:
            now = float(self._clock())
            if not self._check_expiry_locked(now):
                if self._audit is not None:
                    self._audit.log_event(
                        "session_denied",
                        "session",
                        self._last_reason or "session_locked",
                        scores={"action": str(action)} if action else None,
                    )
                return False
            if not token or not isinstance(token, str) or not self._token:
                if self._audit is not None:
                    self._audit.log_event(
                        "session_denied",
                        "session",
                        "missing_token",
                        scores={"action": str(action)} if action else None,
                    )
                return False
            if not secrets.compare_digest(token, self._token):
                if self._audit is not None:
                    self._audit.log_event(
                        "session_denied",
                        "session",
                        "invalid_token",
                        scores={"action": str(action)} if action else None,
                    )
                return False
            if touch:
                self._last_activity = now
            return True

    def require_authorized(self, token: Optional[str], action: str = "") -> None:
        if not self.authorize(token=token, action=action, touch=True):
            raise SessionLockedError(
                f"Privileged action '{action or 'unknown'}' denied: biometric session locked or expired "
                f"({self._last_reason})."
            )

    def current_token(self) -> Optional[str]:
        """Return in-memory session token ONLY while unlocked (for trusted host controller)."""
        with self._lock:
            if not self._check_expiry_locked(float(self._clock())):
                return None
            return self._token

    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = float(self._clock())
            unlocked = self._check_expiry_locked(now)
            if not unlocked:
                return {
                    "unlocked": False,
                    "subject": "",
                    "remaining_ttl_s": 0.0,
                    "remaining_idle_s": 0.0,
                    "last_reason": self._last_reason,
                }
            return {
                "unlocked": True,
                "subject": self._subject,
                "remaining_ttl_s": max(0.0, self._expires_at - now),
                "remaining_idle_s": max(0.0, self.idle_timeout_s - (now - self._last_activity)),
                "last_reason": "active",
            }


# ---------------------------------------------------------------------------
# Complete Fail-Closed 5-Stage Authenticator
# ---------------------------------------------------------------------------


@dataclass
class FrameProcessResult:
    ok: bool
    stage: str
    reason: str
    scores: Dict[str, Any] = field(default_factory=dict)
    challenge_progress: Optional[ChallengeProgress] = None
    unlocked: bool = False
    session_token: Optional[str] = None
    consensus_count: int = 0
    consensus_required: int = 5


@dataclass
class VerificationResult:
    unlocked: bool
    reason: str
    stage: str
    session_token: Optional[str] = None
    scores: Dict[str, Any] = field(default_factory=dict)
    lockout_remaining_s: float = 0.0


class BiometricAuthenticator:
    """Orchestrates fail-closed Stages A -> B -> C -> D -> E on local ONNX Runtime."""

    def __init__(
        self,
        cfg: Optional[BiometricConfig] = None,
        base_dir: str = ".",
        keyring_backend: Any = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        scrfd: Optional[SCRFDDetector] = None,
        anti_spoof: Optional[PassiveAntiSpoofEnsemble] = None,
        landmark_est: Optional[Landmark106Estimator] = None,
        arcface: Optional[ArcFaceEmbedder] = None,
        verify_checksums: bool = True,
        cam_lock: Optional[threading.Lock] = None,
    ) -> None:
        self.base_dir = os.path.abspath(base_dir)
        self.cfg = (cfg or load_biometric_config(base_dir=self.base_dir)).validate()
        self._clock = clock
        self._cam_lock = cam_lock if cam_lock is not None else threading.Lock()

        self.audit = SecurityAuditLogger(
            self.cfg.resolve_path(self.cfg.audit_log_path, self.base_dir)
        )
        self.store = EncryptedEmbeddingStore(
            profile_path=self.cfg.resolve_path(self.cfg.profile_path, self.base_dir),
            service_name=self.cfg.keyring_service,
            account_name=self.cfg.keyring_account,
            keyring_backend=keyring_backend,
        )
        self.lockout = LockoutManager(
            state_path=self.cfg.resolve_path(self.cfg.lockout_state_path, self.base_dir),
            base_failures=self.cfg.lockout_base_failures,
            base_s=self.cfg.lockout_base_s,
            max_s=self.cfg.lockout_max_s,
            service_name=self.cfg.keyring_service,
            hmac_account=f"{self.cfg.keyring_account}_lockout_hmac",
            keyring_backend=keyring_backend,
            clock=wall_clock,
        )
        self.session_manager = BiometricSessionManager(
            ttl_s=self.cfg.session_ttl_s,
            idle_timeout_s=self.cfg.session_idle_timeout_s,
            audit_logger=self.audit,
            clock=clock,
        )
        self.providers = select_onnx_providers(prefer_cuda=self.cfg.prefer_cuda)

        if verify_checksums:
            try:
                resolved_models = verify_model_checksums(self.cfg, base_dir=self.base_dir)
            except ModelIntegrityError as exc:
                self.audit.log_event("startup_integrity_fail", "startup", str(exc))
                raise
        else:
            resolved_models = {
                k: self.cfg.resolve_path(spec.path, self.base_dir)
                for k, spec in self.cfg.models.items()
            }

        self.scrfd = scrfd or SCRFDDetector(
            resolved_models["scrfd"],
            providers=self.providers,
            det_size=self.cfg.det_size,
            raw_threshold=self.cfg.scrfd_raw_threshold,
        )
        self.anti_spoof = anti_spoof or PassiveAntiSpoofEnsemble(
            v2_path=resolved_models["fas_v2"],
            v1se_path=resolved_models["fas_v1se"],
            providers=self.providers,
            v2_scale=self.cfg.models["fas_v2"].scale or 2.7,
            v1se_scale=self.cfg.models["fas_v1se"].scale or 4.0,
        )
        self.landmark_est = landmark_est or Landmark106Estimator(
            resolved_models["landmark_2d"], providers=self.providers
        )
        self.arcface = arcface or ArcFaceEmbedder(
            resolved_models["arcface"], providers=self.providers
        )

    def has_enrolled_profile(self) -> bool:
        return self.store.has_profile()

    def process_frame(
        self,
        frame_bgr: np.ndarray,
        profile: BiometricProfile,
        frame_guard: FrameGuard,
        challenge_session: ActiveChallengeSession,
        consensus: ConsensusTracker,
    ) -> FrameProcessResult:
        """Process one webcam frame in strict Stage A -> B -> C -> D -> E fail-closed sequence."""
        # Stage A: Face detection & quality/pose/freeze checks
        stage_a = assess_stage_a(
            frame_bgr,
            self.scrfd,
            self.cfg,
            frame_guard=frame_guard,
            during_challenge=not challenge_session.passed,
        )
        if not stage_a.passed or stage_a.detection is None or stage_a.pose is None:
            consensus.reset()
            scores = {
                "face_count": stage_a.face_count,
                "det_conf": float(stage_a.detection.confidence) if stage_a.detection else 0.0,
                "laplacian_var": float(stage_a.laplacian_var),
                "face_brightness": float(stage_a.face_brightness),
                "face_luma_std": float(stage_a.face_luma_std),
            }
            return FrameProcessResult(
                ok=False,
                stage="A",
                reason=stage_a.reason,
                scores=scores,
                consensus_required=self.cfg.consensus_frames,
            )

        det = stage_a.detection
        pose = stage_a.pose
        scores: Dict[str, Any] = {
            "det_conf": float(det.confidence),
            "laplacian_var": float(stage_a.laplacian_var),
            "face_brightness": float(stage_a.face_brightness),
            "face_luma_std": float(stage_a.face_luma_std),
            "roll_deg": float(pose.roll_deg),
            "yaw_ratio": float(pose.yaw_ratio),
            "pitch_offset": float(pose.pitch_offset),
        }

        # Stage B: Passive anti-spoofing multi-scale ensemble BEFORE challenge/matching
        try:
            spoof = self.anti_spoof.predict(frame_bgr, det.bbox)
        except Exception as exc:
            consensus.reset()
            scores["error"] = str(exc)[:160]
            return FrameProcessResult(
                ok=False,
                stage="B",
                reason="liveness_error",
                scores=scores,
                consensus_required=self.cfg.consensus_frames,
            )
        scores["spoof_live_prob"] = float(spoof["live_prob"])
        scores["spoof_print_prob"] = float(spoof["print_prob"])
        scores["spoof_replay_prob"] = float(spoof["replay_prob"])
        scores["spoof_v2_live_prob"] = float(spoof["v2_live_prob"])
        scores["spoof_v1se_live_prob"] = float(spoof["v1se_live_prob"])
        if not spoof["is_real_class"] or spoof["live_prob"] < self.cfg.passive_liveness_threshold:
            consensus.reset()
            return FrameProcessResult(
                ok=False,
                stage="B",
                reason="spoof_detected",
                scores=scores,
                consensus_required=self.cfg.consensus_frames,
            )

        # Stage C: Active randomized challenge-response BEFORE identity matching
        if not challenge_session.passed:
            try:
                ch_prog = challenge_session.update(frame_bgr, det, pose, self.landmark_est)
            except Exception as exc:
                consensus.reset()
                scores["error"] = str(exc)[:160]
                return FrameProcessResult(
                    ok=False,
                    stage="C",
                    reason="landmark_error",
                    scores=scores,
                    consensus_required=self.cfg.consensus_frames,
                )
            if ch_prog.ear is not None:
                scores["ear"] = float(ch_prog.ear)
            if ch_prog.status == "failed":
                consensus.reset()
                return FrameProcessResult(
                    ok=False,
                    stage="C",
                    reason=ch_prog.reason,
                    scores=scores,
                    challenge_progress=ch_prog,
                    consensus_required=self.cfg.consensus_frames,
                )
            if ch_prog.status != "passed":
                # Do NOT run ArcFace Stage D while challenge is still pending!
                return FrameProcessResult(
                    ok=False,
                    stage="C",
                    reason=ch_prog.reason,
                    scores=scores,
                    challenge_progress=ch_prog,
                    consensus_required=self.cfg.consensus_frames,
                )

            # During the pose challenge frame itself, ensure final matching frame meets frontal limits
            if (
                pose.yaw_ratio > self.cfg.max_yaw_ratio
                or pose.pitch_offset > self.cfg.max_pitch_offset
            ):
                return FrameProcessResult(
                    ok=True,
                    stage="C",
                    reason="challenge_passed_recenter",
                    scores=scores,
                    challenge_progress=ch_prog,
                    consensus_required=self.cfg.consensus_frames,
                )

        # Stage D: Identity verification via L2-normalized 512-D ArcFace embeddings
        try:
            emb = self.arcface.embed(frame_bgr, det.kps)
            if (
                emb.shape != (512,)
                or profile.embeddings.ndim != 2
                or profile.embeddings.shape[1] != 512
                or profile.centroid.shape != (512,)
            ):
                raise BiometricSecurityError("Embedding shape mismatch with stored owner template.")
            cos_all = profile.embeddings @ emb
            max_cos = float(np.max(cos_all))
            centroid_cos = float(np.dot(profile.centroid, emb))
        except Exception as exc:
            consensus.reset()
            scores["error"] = str(exc)[:160]
            return FrameProcessResult(
                ok=False,
                stage="D",
                reason="embedding_error",
                scores=scores,
                consensus_required=self.cfg.consensus_frames,
            )
        scores["cosine_max"] = max_cos
        scores["cosine_centroid"] = centroid_cos

        if (
            max_cos < self.cfg.similarity_threshold
            or centroid_cos < self.cfg.centroid_threshold
        ):
            consensus.reset()
            return FrameProcessResult(
                ok=False,
                stage="D",
                reason="identity_mismatch",
                scores=scores,
                consensus_required=self.cfg.consensus_frames,
            )

        # Stage E: Multi-frame live consensus
        streak, unlocked_now = consensus.record_valid_frame()
        scores["consensus_count"] = streak
        token = None
        if unlocked_now:
            self.lockout.reset()
            token = self.session_manager.issue_session(
                profile.owner_name, auth_scores=scores
            )
            self.audit.log_event("verify_success", "E", "ok", scores=scores)

        return FrameProcessResult(
            ok=True,
            stage="E",
            reason="ok" if unlocked_now else "consensus_building",
            scores=scores,
            unlocked=unlocked_now,
            session_token=token,
            consensus_count=streak,
            consensus_required=self.cfg.consensus_frames,
        )

    def verify_from_frames(
        self,
        frames: Iterable[np.ndarray],
        challenge: Optional[str] = None,
        status_cb: Optional[Callable[[str], None]] = None,
        frame_cb: Optional[Callable[[np.ndarray, str], None]] = None,
    ) -> VerificationResult:
        """Run full verification over a finite frame stream (camera or test sequence)."""
        rem_lock = self.lockout.remaining_lockout_s()
        if rem_lock > 0.0:
            self.audit.log_event(
                "verify_denied",
                "lockout",
                "lockout_active",
                scores={"lockout_remaining_s": round(rem_lock, 2)},
            )
            return VerificationResult(
                unlocked=False,
                reason="lockout_active",
                stage="lockout",
                lockout_remaining_s=rem_lock,
            )

        try:
            profile = self.store.load_profile()
        except BiometricSecurityError as exc:
            self.audit.log_event("verify_denied", "startup", "profile_unavailable")
            return VerificationResult(
                unlocked=False,
                reason=f"profile_unavailable: {exc}",
                stage="startup",
            )

        frame_guard = FrameGuard(max_identical_frames=self.cfg.max_identical_frames)
        ch_session = ActiveChallengeSession(
            challenge=challenge,
            pool=self.cfg.challenge_pool,
            timeout_s=self.cfg.challenge_timeout_s,
            clock=self._clock,
        )
        consensus = ConsensusTracker(
            required_frames=self.cfg.consensus_frames,
            window_s=self.cfg.consensus_window_s,
            clock=self._clock,
        )
        if status_cb:
            status_cb(f"Liveness challenge: {ch_session.prompt}")

        started = float(self._clock())
        last_res: Optional[FrameProcessResult] = None
        spoof_seen = False
        spoof_streak = 0
        last_spoof_res: Optional[FrameProcessResult] = None

        for frame in frames:
            if float(self._clock()) - started > self.cfg.verify_timeout_s:
                last_res = FrameProcessResult(
                    ok=False, stage="C" if not ch_session.passed else "E", reason="verify_timeout"
                )
                break

            res = self.process_frame(frame, profile, frame_guard, ch_session, consensus)
            last_res = res
            if frame_cb:
                try:
                    if not ch_prog_passed(res, ch_session):
                        prompt_txt = _challenge_status_text(ch_session, res.challenge_progress)
                    elif res.reason == "challenge_passed_recenter":
                        prompt_txt = "Challenge passed! Look straight at the camera..."
                    elif res.stage == "E":
                        prompt_txt = f"Verifying identity {res.consensus_count}/{res.consensus_required}..."
                    else:
                        prompt_txt = ch_session.prompt
                    frame_cb(frame, prompt_txt)
                except Exception:
                    pass
            if res.stage == "B" and res.reason == "spoof_detected":
                spoof_streak += 1
                last_spoof_res = res
                live_prob = float(res.scores.get("spoof_live_prob", 0.0))
                print_p = float(res.scores.get("spoof_print_prob", 0.0))
                replay_p = float(res.scores.get("spoof_replay_prob", 0.0))
                definite_spoof = (live_prob < max(print_p, replay_p)) or (live_prob < 0.50)
                if definite_spoof or spoof_streak >= 3:
                    spoof_seen = True
                    break
                if status_cb:
                    status_cb("Hold steady in clear lighting...")
                continue
            if res.stage in ("C", "D", "E"):
                spoof_streak = 0
            if res.stage == "C" and res.reason in ("challenge_timeout", "challenge_slide_spoof"):
                break
            if res.stage == "A" and res.reason == "frozen_feed":
                break
            if res.unlocked and res.session_token:
                return VerificationResult(
                    unlocked=True,
                    reason="ok",
                    stage="E",
                    session_token=res.session_token,
                    scores=res.scores,
                )
            if status_cb:
                if res.stage == "A":
                    hint = _stage_a_hint(res.reason)
                    if hint:
                        status_cb(hint)
                elif not ch_prog_passed(res, ch_session):
                    status_cb(_challenge_status_text(ch_session, res.challenge_progress))
                elif res.stage == "E":
                    status_cb(
                        f"Verifying identity {res.consensus_count}/{res.consensus_required}..."
                    )

        if spoof_streak > 0 and not spoof_seen and (last_res is None or last_res.stage == "B"):
            spoof_seen = True
            if last_spoof_res is not None:
                last_res = last_spoof_res

        reason = (last_res.reason if last_res else "no_frames")
        stage = (last_res.stage if last_res else "A")
        scores = (last_res.scores if last_res else {})
        if spoof_seen:
            reason = "spoof_detected"
            stage = "B"

        failures, backoff_s = self.lockout.record_failure(reason=reason)
        scores = dict(scores)
        scores["consecutive_failures"] = failures
        scores["lockout_s"] = round(backoff_s, 2)
        self.audit.log_event("verify_denied", stage, reason, scores=scores)
        if backoff_s > 0.0:
            self.audit.log_event("lockout_triggered", "lockout", reason, scores=scores)

        return VerificationResult(
            unlocked=False,
            reason=reason,
            stage=stage,
            scores=scores,
            lockout_remaining_s=backoff_s,
        )

    def verify_from_camera(
        self,
        camera_index: Optional[int] = None,
        status_cb: Optional[Callable[[str], None]] = None,
        frame_cb: Optional[Callable[[np.ndarray, str], None]] = None,
        max_frames: int = 300,
        max_empty_frames: int = 10,
    ) -> VerificationResult:
        """Capture webcam frames strictly via VideoCapture and run full 5-stage unlock."""
        rem_lock = self.lockout.remaining_lockout_s()
        if rem_lock > 0.0:
            return VerificationResult(
                unlocked=False,
                reason="lockout_active",
                stage="lockout",
                lockout_remaining_s=rem_lock,
            )

        if not self._cam_lock.acquire(blocking=False):
            return VerificationResult(
                unlocked=False,
                reason="camera_busy",
                stage="startup",
            )

        cap = None
        try:
            idx = self.cfg.camera_index if camera_index is None else int(camera_index)
            try:
                cap = open_camera(idx)
            except Exception as exc:
                self.audit.log_event("verify_denied", "startup", "camera_unavailable")
                return VerificationResult(
                    unlocked=False, reason=str(exc), stage="startup"
                )

            def _cam_frames():
                # Flush initial auto-exposure / stale driver frames before biometric evaluation.
                for _ in range(8):
                    try:
                        cap.read()
                    except Exception:
                        break
                t_start = float(self._clock())
                frames_yielded = 0
                empty_streak = 0
                while (
                    frames_yielded < max(1, int(max_frames))
                    and float(self._clock()) - t_start <= self.cfg.verify_timeout_s + 1.0
                ):
                    try:
                        ok, frame = cap.read()
                    except Exception:
                        break
                    if not ok or frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
                        empty_streak += 1
                        if empty_streak >= max(1, int(max_empty_frames)):
                            break
                        time.sleep(0.02)
                        continue
                    empty_streak = 0
                    frames_yielded += 1
                    yield frame

            return self.verify_from_frames(_cam_frames(), status_cb=status_cb, frame_cb=frame_cb)
        except Exception as exc:
            self.audit.log_event("verify_denied", "startup", "camera_runtime_error")
            return VerificationResult(
                unlocked=False, reason=f"camera_runtime_error: {exc}", stage="startup"
            )
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            self._cam_lock.release()

    def enroll_from_frames(
        self,
        frames: Iterable[np.ndarray],
        owner_name: Optional[str] = None,
        challenge: Optional[str] = None,
        status_cb: Optional[Callable[[str], None]] = None,
        frame_cb: Optional[Callable[[np.ndarray, str], None]] = None,
    ) -> Tuple[bool, str]:
        """Enroll encrypted multi-pose owner embeddings ONLY after active+passive liveness pass."""
        target_owner = owner_name or self.cfg.owner_name
        frame_guard = FrameGuard(max_identical_frames=self.cfg.max_identical_frames)
        ch_session = ActiveChallengeSession(
            challenge=challenge,
            pool=self.cfg.challenge_pool,
            timeout_s=max(self.cfg.challenge_timeout_s, 8.0),
            clock=self._clock,
        )
        needed = max(3, self.cfg.enroll_poses * self.cfg.enroll_samples_per_pose)
        collected: List[np.ndarray] = []
        spoof_streak = 0
        spoof_total = 0
        last_spoof_prob = 0.0
        last_stage_a_reason = ""

        if status_cb:
            status_cb(f"Enrollment liveness check: {ch_session.prompt}")

        for frame in frames:
            stage_a = assess_stage_a(
                frame,
                self.scrfd,
                self.cfg,
                frame_guard=frame_guard,
                during_challenge=True,
            )
            if not stage_a.passed or stage_a.detection is None or stage_a.pose is None:
                last_stage_a_reason = stage_a.reason
                if stage_a.reason == "frozen_feed":
                    self.audit.log_event("enroll_denied", "A", "frozen_feed")
                    return False, "Enrollment denied: frozen or virtual camera feed."
                hint = _stage_a_hint(stage_a.reason)
                if status_cb and hint:
                    status_cb(hint)
                if frame_cb:
                    try:
                        frame_cb(frame, hint or ch_session.prompt)
                    except Exception:
                        pass
                continue

            try:
                spoof = self.anti_spoof.predict(frame, stage_a.detection.bbox)
            except Exception:
                continue
            if not spoof["is_real_class"] or spoof["live_prob"] < self.cfg.passive_liveness_threshold:
                spoof_streak += 1
                spoof_total += 1
                last_spoof_prob = float(spoof["live_prob"])
                if spoof_streak >= 3:
                    self.audit.log_event(
                        "enroll_denied",
                        "B",
                        "spoof_detected",
                        scores={"spoof_live_prob": last_spoof_prob, "spoof_streak": spoof_streak},
                    )
                    return False, "Enrollment denied: presentation attack / spoof detected."
                if frame_cb:
                    try:
                        frame_cb(frame, f"{ch_session.prompt} ({ch_session.remaining_s():.1f}s)")
                    except Exception:
                        pass
                continue
            spoof_streak = 0

            if not ch_session.passed:
                try:
                    ch_prog = ch_session.update(
                        frame, stage_a.detection, stage_a.pose, self.landmark_est
                    )
                except Exception:
                    continue
                ch_msg = _challenge_status_text(ch_session, ch_prog)
                if frame_cb:
                    try:
                        frame_cb(frame, ch_msg)
                    except Exception:
                        pass
                if ch_prog.status == "failed":
                    self.audit.log_event("enroll_denied", "C", ch_prog.reason)
                    return False, f"Enrollment denied: {ch_prog.reason}."
                if ch_prog.status != "passed":
                    if status_cb:
                        status_cb(ch_msg)
                    continue

            # Once active challenge passes, capture sharp multi-angle embeddings within yaw/pitch bounds.
            if (
                stage_a.pose.yaw_ratio > self.cfg.challenge_max_yaw
                or stage_a.pose.pitch_offset > self.cfg.challenge_max_pitch
            ):
                continue

            try:
                emb = self.arcface.embed(frame, stage_a.detection.kps)
            except Exception:
                continue
            if collected:
                sim_to_first = float(np.dot(collected[0], emb))
                if sim_to_first < self.cfg.enroll_min_consistency:
                    self.audit.log_event(
                        "enroll_denied",
                        "D",
                        "inconsistent_subject",
                        scores={"cosine": sim_to_first},
                    )
                    return False, "Enrollment denied: inconsistent face during capture."
            collected.append(emb)
            msg = f"Capturing encrypted face angles ({len(collected)}/{needed})..."
            if status_cb:
                status_cb(msg)
            if frame_cb:
                try:
                    frame_cb(frame, msg)
                except Exception:
                    pass
            if len(collected) >= needed:
                break

        min_samples = max(3, self.cfg.enroll_poses)
        if len(collected) < min_samples:
            if spoof_total > 0 and len(collected) == 0:
                self.audit.log_event(
                    "enroll_denied",
                    "B",
                    "spoof_detected",
                    scores={"spoof_live_prob": last_spoof_prob},
                )
                return False, "Enrollment denied: presentation attack / spoof detected."
            self.audit.log_event(
                "enroll_denied",
                "enroll",
                "insufficient_live_samples",
                scores={"captured": len(collected), "last_stage_a": last_stage_a_reason},
            )
            return False, (
                f"Enrollment incomplete: captured {len(collected)} valid live samples "
                f"(need at least {min_samples})."
            )

        mat = np.vstack(collected)
        profile = self.store.save_profile(target_owner, mat)
        self.lockout.reset()
        self.audit.log_event(
            "enroll_success",
            "enroll",
            "ok",
            scores={"samples": int(profile.embeddings.shape[0])},
        )
        return True, (
            f"Encrypted ArcFace biometric profile enrolled for '{profile.owner_name}' "
            f"({profile.embeddings.shape[0]} samples stored AES-256-GCM encrypted)."
        )

    def enroll_from_camera(
        self,
        owner_name: Optional[str] = None,
        camera_index: Optional[int] = None,
        timeout_s: float = 35.0,
        status_cb: Optional[Callable[[str], None]] = None,
        frame_cb: Optional[Callable[[np.ndarray, str], None]] = None,
        max_frames: int = 500,
        max_empty_frames: int = 10,
    ) -> Tuple[bool, str]:
        """Run interactive multi-pose enrollment via local webcam without saving any images."""
        if not self._cam_lock.acquire(blocking=False):
            return False, "Enrollment denied: camera scanner is currently busy."

        cap = None
        try:
            idx = self.cfg.camera_index if camera_index is None else int(camera_index)
            try:
                cap = open_camera(idx)
            except Exception as exc:
                self.audit.log_event("enroll_denied", "startup", "camera_unavailable")
                return False, str(exc)

            def _cam_frames():
                # Flush initial auto-exposure / stale driver frames before biometric evaluation.
                for _ in range(8):
                    try:
                        cap.read()
                    except Exception:
                        break
                t0 = float(self._clock())
                frames_yielded = 0
                empty_streak = 0
                while (
                    frames_yielded < max(1, int(max_frames))
                    and float(self._clock()) - t0 <= timeout_s
                ):
                    try:
                        ok, frame = cap.read()
                    except Exception:
                        break
                    if not ok or frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
                        empty_streak += 1
                        if empty_streak >= max(1, int(max_empty_frames)):
                            break
                        time.sleep(0.02)
                        continue
                    empty_streak = 0
                    frames_yielded += 1
                    yield frame

            return self.enroll_from_frames(
                _cam_frames(), owner_name=owner_name, status_cb=status_cb, frame_cb=frame_cb
            )
        except Exception as exc:
            self.audit.log_event("enroll_denied", "startup", "camera_runtime_error")
            return False, f"Enrollment failed closed: {exc}"
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            self._cam_lock.release()


def _stage_a_hint(reason: str) -> str:
    return {
        "no_face": "No face detected — look toward the camera.",
        "multi_face": "Multiple faces detected — ensure only you are in view.",
        "low_det_confidence": "Face unclear — look directly at the camera.",
        "face_too_small": "Move slightly closer to the camera.",
        "face_out_of_bounds": "Center your face inside the camera view.",
        "blurry_frame": "Hold still briefly (image blurry).",
        "bad_lighting": "Improve lighting on your face.",
        "extreme_pose": "Keep your face upright and centered toward the camera.",
        "black_or_flat_frame": "Camera image too dark or blocked.",
    }.get(reason, "")


def _challenge_status_text(
    ch_session: ActiveChallengeSession,
    ch_prog: Optional[ChallengeProgress] = None,
) -> str:
    rem = ch_session.remaining_s()
    if ch_prog is not None:
        hints = {
            "turn_opposite_left": "Turn the OTHER way -> your LEFT",
            "turn_opposite_right": "Turn the OTHER way -> your RIGHT",
            "turn_more": f"{ch_session.prompt} (a bit more)",
            "nod_more": "Nod slightly further DOWN",
            "blink_closing": "Blink detected — open eyes",
            "blink_reopening": "Blink detected — open eyes",
        }
        if ch_prog.reason in hints:
            return f"{hints[ch_prog.reason]} ({rem:.1f}s)"
    return f"{ch_session.prompt} ({rem:.1f}s)"


def ch_prog_passed(res: FrameProcessResult, ch_session: ActiveChallengeSession) -> bool:
    return bool(ch_session.passed or (res.challenge_progress and res.challenge_progress.status == "passed"))


def diagnose_frames(
    auth: BiometricAuthenticator,
    frames: Iterable[np.ndarray],
    max_frames: int = 12,
    out_fn: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """Run a read-only Stage A -> B -> C -> D diagnostic trace without mutating lockout/profile."""
    cfg = auth.cfg
    rem_lock = auth.lockout.remaining_lockout_s()
    has_prof = auth.has_enrolled_profile()
    prof = auth.store.load_profile() if has_prof else None

    out_fn("=== JARVIS Biometric Live Diagnostic (Read-Only) ===")
    out_fn(f"Providers        : {auth.providers}")
    out_fn(f"Enrolled Profile : {'YES (' + prof.owner_name + f', {prof.embeddings.shape[0]} samples)' if prof else 'NO'}")
    out_fn(f"Lockout Active   : {rem_lock:.1f}s remaining")
    out_fn(
        f"Config Limits    : conf>={cfg.min_det_confidence:.2f} | lap>={cfg.min_laplacian_var:.1f} "
        f"| br={cfg.min_brightness:.0f}..{cfg.max_brightness:.0f} | roll<={cfg.max_roll_deg:.0f} "
        f"| yaw<={cfg.max_yaw_ratio:.2f}(ch {cfg.challenge_max_yaw:.2f}) "
        f"| live>={cfg.passive_liveness_threshold:.2f} | cos>={cfg.similarity_threshold:.2f}"
    )
    recent = auth.audit.read_recent(limit=5)
    if recent:
        out_fn("Recent Audit Log :")
        for ev in recent:
            out_fn(
                f"  - {ev.get('ts_utc', '')} | {ev.get('event')} | stage={ev.get('stage')} "
                f"| reason={ev.get('reason')} | scores={ev.get('scores')}"
            )

    fg = FrameGuard(max_identical_frames=cfg.max_identical_frames)
    counts: Dict[str, int] = {"total": 0, "stage_a_ok": 0, "stage_b_ok": 0, "stage_d_ok": 0}
    fail_reasons: Dict[str, int] = {}

    for idx, frame in enumerate(frames):
        if idx >= max_frames:
            break
        counts["total"] += 1
        sa = assess_stage_a(frame, auth.scrfd, cfg, frame_guard=fg, during_challenge=True)
        if not sa.passed or sa.detection is None or sa.pose is None:
            fail_reasons[f"A:{sa.reason}"] = fail_reasons.get(f"A:{sa.reason}", 0) + 1
            dc = sa.detection.confidence if sa.detection else 0.0
            roll = sa.pose.roll_deg if sa.pose else 0.0
            yaw = sa.pose.yaw_ratio if sa.pose else 0.0
            pitch = sa.pose.pitch_offset if sa.pose else 0.0
            out_fn(
                f"f{idx:02d} FAIL Stage A ({sa.reason}) | conf={dc:.2f} lap={sa.laplacian_var:.1f} "
                f"br={sa.face_brightness:.1f} std={sa.face_luma_std:.1f} "
                f"roll={roll:.1f} yaw={yaw:.2f} pitch={pitch:.2f} -> {_stage_a_hint(sa.reason)}"
            )
            continue

        counts["stage_a_ok"] += 1
        det, pose = sa.detection, sa.pose
        bw = det.bbox[2] - det.bbox[0]
        bh = det.bbox[3] - det.bbox[1]
        sp = auth.anti_spoof.predict(frame, det.bbox)
        ok_b = bool(sp["is_real_class"] and sp["live_prob"] >= cfg.passive_liveness_threshold)
        if ok_b:
            counts["stage_b_ok"] += 1
        else:
            fail_reasons["B:spoof_detected"] = fail_reasons.get("B:spoof_detected", 0) + 1

        ear = compute_ear_106(auth.landmark_est.predict(frame, det.bbox))
        cos_txt = ""
        if prof is not None:
            emb = auth.arcface.embed(frame, det.kps)
            cmax = float(np.max(prof.embeddings @ emb))
            ccent = float(np.dot(prof.centroid, emb))
            ok_d = cmax >= cfg.similarity_threshold and ccent >= cfg.centroid_threshold
            if ok_b and ok_d:
                counts["stage_d_ok"] += 1
            elif ok_b:
                fail_reasons["D:identity_mismatch"] = fail_reasons.get("D:identity_mismatch", 0) + 1
            cos_txt = f" | D={'OK' if ok_d else 'FAIL'} cos={cmax:.3f}/{ccent:.3f}"

        out_fn(
            f"f{idx:02d} A=OK box={bw:.0f}x{bh:.0f} conf={det.confidence:.2f} lap={sa.laplacian_var:.1f} "
            f"br={sa.face_brightness:.1f} roll={pose.roll_deg:.1f} yaw={pose.yaw_signed:+.2f} "
            f"| B={'OK' if ok_b else 'FAIL'} live={sp['live_prob']:.3f}(v2={sp['v2_live_prob']:.2f},"
            f"v1={sp['v1se_live_prob']:.2f},cls={sp['pred_class']}) | ear={ear:.3f}{cos_txt}"
        )

    out_fn(
        f"Summary: total={counts['total']} | StageA={counts['stage_a_ok']} | "
        f"StageB={counts['stage_b_ok']} | StageD={counts['stage_d_ok']} | fails={fail_reasons or 'none'}"
    )
    return {"counts": counts, "fail_reasons": fail_reasons, "lockout_remaining_s": rem_lock}


# ---------------------------------------------------------------------------
# CLI Entrypoint (--enroll, --verify, --calibrate, --status, --diagnose)
# ---------------------------------------------------------------------------


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m security.biometric_auth",
        description="JARVIS ONNX Runtime Fail-Closed Biometric CLI",
    )
    parser.add_argument("--config", default=None, help="Path to biometric_config.json")
    parser.add_argument("--base-dir", default=".", help="Project root directory")
    parser.add_argument("--owner", default=None, help="Owner display name for enrollment")
    parser.add_argument("--camera", type=int, default=None, help="Camera index override")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--enroll", action="store_true", help="Enroll encrypted owner biometrics")
    mode.add_argument("--verify", action="store_true", help="Run 5-stage live verification")
    mode.add_argument(
        "--calibrate",
        action="store_true",
        help="Run similarity threshold separation calibration",
    )
    mode.add_argument("--status", action="store_true", help="Verify models, providers, and profile")
    mode.add_argument(
        "--diagnose",
        action="store_true",
        help="Run read-only live webcam frame diagnostic across Stages A-D",
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=12,
        help="Number of live frames to capture during --diagnose (default 12)",
    )
    parser.add_argument(
        "--impostors",
        default=None,
        help="Optional directory of impostor images (.jpg/.png) or .npy embeddings for calibration",
    )
    parser.add_argument(
        "--genuine-dir",
        default=None,
        help="Optional directory of genuine owner probe images (.jpg/.png) for offline calibration",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write calibrated threshold recommendation into biometric_config.json",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)
    base_dir = os.path.abspath(args.base_dir)
    cfg = load_biometric_config(config_path=args.config, base_dir=base_dir)

    if args.status:
        try:
            models = verify_model_checksums(cfg, base_dir=base_dir)
            providers = select_onnx_providers(prefer_cuda=cfg.prefer_cuda)
            store = EncryptedEmbeddingStore(
                cfg.resolve_path(cfg.profile_path, base_dir),
                service_name=cfg.keyring_service,
                account_name=cfg.keyring_account,
            )
            profile_ok = False
            profile_msg = "not_enrolled"
            if store.has_profile():
                try:
                    prof = store.load_profile()
                    profile_ok = True
                    profile_msg = (
                        f"encrypted_ok (owner={prof.owner_name}, samples={prof.embeddings.shape[0]})"
                    )
                except BiometricSecurityError as exc:
                    profile_msg = f"fail_closed ({exc})"
            print(f"ONNX Providers      : {providers}")
            print(f"Model Checksums     : VERIFIED ({len(models)} models)")
            print(f"Encrypted Profile   : {profile_msg}")
            print(f"Similarity Thresh   : {cfg.similarity_threshold:.2f} (centroid {cfg.centroid_threshold:.2f})")
            print(f"Liveness Thresh     : {cfg.passive_liveness_threshold:.2f}")
            print(f"Consensus Policy    : {cfg.consensus_frames} frames / {cfg.consensus_window_s:.1f}s")
            return 0 if (models and (not store.has_profile() or profile_ok)) else 1
        except Exception as exc:
            print(f"[FAIL-CLOSED] Status check failed: {exc}", file=sys.stderr)
            return 2

    if args.enroll:
        auth = BiometricAuthenticator(cfg=cfg, base_dir=base_dir)
        ok, msg = auth.enroll_from_camera(
            owner_name=args.owner,
            camera_index=args.camera,
            status_cb=lambda m: print(f"  {m}"),
        )
        print(msg)
        return 0 if ok else 1

    if args.verify:
        auth = BiometricAuthenticator(cfg=cfg, base_dir=base_dir)
        res = auth.verify_from_camera(
            camera_index=args.camera,
            status_cb=lambda m: print(f"  {m}"),
        )
        print(
            f"Unlocked={res.unlocked} Stage={res.stage} Reason={res.reason} "
            f"Lockout={res.lockout_remaining_s:.1f}s Scores={res.scores}"
        )
        return 0 if res.unlocked else 1

    if args.diagnose:
        auth = BiometricAuthenticator(cfg=cfg, base_dir=base_dir)
        idx = cfg.camera_index if args.camera is None else int(args.camera)
        cap = open_camera(idx)
        try:
            for _ in range(8):
                cap.read()

            def _diag_frames():
                empty_streak = 0
                for _ in range(max(1, int(args.frames))):
                    ok, frame = cap.read()
                    if not ok or frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
                        empty_streak += 1
                        if empty_streak >= 5:
                            break
                        continue
                    empty_streak = 0
                    yield frame

            summary = diagnose_frames(auth, _diag_frames(), max_frames=max(1, int(args.frames)))
            return 0 if summary["counts"]["stage_b_ok"] > 0 else 1
        finally:
            try:
                cap.release()
            except Exception:
                pass

    if args.calibrate:
        from security.calibrate import run_cli_calibration

        return run_cli_calibration(
            cfg=cfg,
            base_dir=base_dir,
            config_path=args.config or os.path.join(base_dir, "security", "biometric_config.json"),
            genuine_dir=args.genuine_dir,
            impostors_path=args.impostors,
            camera_index=args.camera,
            apply_config=bool(args.apply),
        )

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
