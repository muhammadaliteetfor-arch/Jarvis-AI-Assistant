"""Threshold calibration helper for ArcFace cosine similarity (FAR vs FRR separation)."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
import sys
from typing import Any, List, Optional, Sequence, Tuple

import numpy as np

from security.config import BiometricConfig, load_biometric_config, save_biometric_config


@dataclass(frozen=True)
class ThresholdSweepRow:
    threshold: float
    far: float
    frr: float


@dataclass(frozen=True)
class ThresholdReport:
    genuine_count: int
    impostor_count: int
    genuine_min: float
    genuine_p05: float
    genuine_mean: float
    genuine_max: float
    impostor_mean: float
    impostor_p95: float
    impostor_max: float
    separation_gap: float
    recommended_threshold: float
    recommended_centroid_threshold: float
    sweep: Tuple[ThresholdSweepRow, ...]


def calibrate_from_scores(
    genuine_scores: Sequence[float],
    impostor_scores: Sequence[float],
    target_far: float = 0.001,
    safety_margin: float = 0.04,
) -> ThresholdReport:
    """Compute genuine vs impostor separation statistics and recommend strict threshold."""
    gen = np.sort(np.asarray(list(genuine_scores), dtype=np.float64))
    imp = np.sort(np.asarray(list(impostor_scores), dtype=np.float64))
    if gen.size == 0:
        raise ValueError("Genuine score array must be non-empty.")
    if imp.size == 0:
        raise ValueError("Impostor score array must be non-empty.")

    gen_min = float(np.min(gen))
    gen_p05 = float(np.percentile(gen, 5.0))
    gen_mean = float(np.mean(gen))
    gen_max = float(np.max(gen))

    imp_mean = float(np.mean(imp))
    imp_p95 = float(np.percentile(imp, 95.0))
    imp_max = float(np.max(imp))
    sep = gen_min - imp_max

    grid = [0.30, 0.35, 0.40, 0.44, 0.46, 0.48, 0.50, 0.52, 0.55, 0.60, 0.65, 0.70]
    sweep_rows: List[ThresholdSweepRow] = []
    for t in grid:
        far = float(np.mean(imp >= t))
        frr = float(np.mean(gen < t))
        sweep_rows.append(ThresholdSweepRow(threshold=t, far=far, frr=frr))

    # Strict FAR-first threshold: reject all observed impostors with safety margin.
    imp_cutoff = float(np.quantile(imp, max(0.0, 1.0 - target_far))) if imp.size > 1 else imp_max
    strict_floor = max(imp_max + safety_margin, imp_cutoff + safety_margin)
    if sep > safety_margin:
        midpoint = 0.5 * (imp_max + gen_min)
        rec = min(0.85, max(0.45, midpoint, strict_floor))
    else:
        rec = min(0.85, max(0.50, strict_floor))
    rec = round(float(rec), 3)
    rec_centroid = round(max(0.42, rec - 0.04), 3)

    return ThresholdReport(
        genuine_count=int(gen.size),
        impostor_count=int(imp.size),
        genuine_min=gen_min,
        genuine_p05=gen_p05,
        genuine_mean=gen_mean,
        genuine_max=gen_max,
        impostor_mean=imp_mean,
        impostor_p95=imp_p95,
        impostor_max=imp_max,
        separation_gap=sep,
        recommended_threshold=rec,
        recommended_centroid_threshold=rec_centroid,
        sweep=tuple(sweep_rows),
    )


def format_calibration_table(report: ThresholdReport, impostor_source: str = "supplied") -> str:
    """Format a human-readable threshold calibration report."""
    lines = [
        "=== JARVIS ArcFace Threshold Calibration Report ===",
        f"Genuine samples   : n={report.genuine_count} | min={report.genuine_min:.4f} | p05={report.genuine_p05:.4f} | mean={report.genuine_mean:.4f} | max={report.genuine_max:.4f}",
        f"Impostor ({impostor_source}): n={report.impostor_count} | mean={report.impostor_mean:.4f} | p95={report.impostor_p95:.4f} | max={report.impostor_max:.4f}",
        f"Separation gap    : {report.separation_gap:+.4f} (genuine_min - impostor_max)",
        f"Recommended thresh: similarity_threshold={report.recommended_threshold:.3f}, centroid_threshold={report.recommended_centroid_threshold:.3f}",
        "",
        "  Threshold |    FAR    |    FRR    ",
        "  ----------+-----------+-----------",
    ]
    for row in report.sweep:
        lines.append(f"    {row.threshold:.2f}    |  {row.far * 100:6.2f}%  |  {row.frr * 100:6.2f}%")
    return "\n".join(lines)


def _load_image_bgr(path: str) -> Optional[np.ndarray]:
    try:
        from PIL import Image

        with Image.open(path) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
        return rgb[:, :, ::-1].copy()
    except Exception:
        return None


def _extract_embeddings_from_dir(
    directory: str,
    scrfd: Any,
    arcface: Any,
) -> List[np.ndarray]:
    exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
    embs: List[np.ndarray] = []
    if not os.path.isdir(directory):
        return embs
    for root, _, files in os.walk(directory):
        for fname in sorted(files):
            if os.path.splitext(fname)[1].lower() not in exts:
                continue
            img = _load_image_bgr(os.path.join(root, fname))
            if img is None:
                continue
            dets = scrfd.detect(img)
            if not dets:
                continue
            for det in dets:
                try:
                    embs.append(arcface.embed(img, det.kps))
                except Exception:
                    continue
    return embs


def run_cli_calibration(
    cfg: BiometricConfig,
    base_dir: str,
    config_path: str,
    genuine_dir: Optional[str] = None,
    impostors_path: Optional[str] = None,
    camera_index: Optional[int] = None,
    apply_config: bool = False,
) -> int:
    """Compute genuine vs impostor score separation from encrypted owner profile and optional probes."""
    from security.biometric_auth import (
        ArcFaceEmbedder,
        BiometricSecurityError,
        EncryptedEmbeddingStore,
        SCRFDDetector,
        l2_normalize,
        select_onnx_providers,
        verify_model_checksums,
    )

    try:
        models = verify_model_checksums(cfg, base_dir=base_dir)
    except Exception as exc:
        print(f"[FAIL-CLOSED] Calibration aborted: {exc}", file=sys.stderr)
        return 2

    providers = select_onnx_providers(prefer_cuda=cfg.prefer_cuda)
    store = EncryptedEmbeddingStore(
        cfg.resolve_path(cfg.profile_path, base_dir),
        service_name=cfg.keyring_service,
        account_name=cfg.keyring_account,
    )
    if not store.has_profile():
        print(
            "No enrolled encrypted profile found. Run `python -m security.biometric_auth --enroll` first.",
            file=sys.stderr,
        )
        return 1

    try:
        profile = store.load_profile()
    except BiometricSecurityError as exc:
        print(f"[FAIL-CLOSED] Could not decrypt owner profile: {exc}", file=sys.stderr)
        return 2

    scrfd = SCRFDDetector(models["scrfd"], providers=providers, det_size=cfg.det_size)
    arcface = ArcFaceEmbedder(models["arcface"], providers=providers)

    genuine_scores: List[float] = []
    if genuine_dir:
        probes = _extract_embeddings_from_dir(genuine_dir, scrfd, arcface)
        for p in probes:
            genuine_scores.append(float(np.max(profile.embeddings @ p)))
    else:
        # Leave-one-out similarity across enrolled multi-pose samples
        embs = profile.embeddings
        if embs.shape[0] < 2:
            print("Need at least 2 enrolled samples or --genuine-dir to compute genuine distribution.", file=sys.stderr)
            return 1
        for i in range(embs.shape[0]):
            others = np.delete(embs, i, axis=0)
            genuine_scores.append(float(np.max(others @ embs[i])))

    if not genuine_scores:
        print("No valid faces extracted for genuine distribution.", file=sys.stderr)
        return 1

    impostor_source = "synthetic-512d-null"
    impostor_scores: List[float] = []
    if impostors_path:
        if os.path.isfile(impostors_path) and impostors_path.lower().endswith(".npy"):
            arr = np.load(impostors_path, allow_pickle=False)
            normed = l2_normalize(np.asarray(arr, dtype=np.float32))
            if normed.ndim == 1:
                normed = normed[None, :]
            for row in normed:
                impostor_scores.append(float(np.max(profile.embeddings @ row)))
            impostor_source = os.path.basename(impostors_path)
        elif os.path.isdir(impostors_path):
            imp_embs = _extract_embeddings_from_dir(impostors_path, scrfd, arcface)
            for row in imp_embs:
                impostor_scores.append(float(np.max(profile.embeddings @ row)))
            impostor_source = os.path.basename(os.path.abspath(impostors_path))
        else:
            print(f"Impostor source not found: {impostors_path}", file=sys.stderr)
            return 1

    if not impostor_scores:
        # Deterministic spherical random impostor floor when no external impostor set is provided.
        rng = np.random.default_rng(2026)
        rand_mat = l2_normalize(rng.normal(size=(500, 512)).astype(np.float32))
        sims = rand_mat @ profile.embeddings.T
        impostor_scores = [float(x) for x in np.max(sims, axis=1)]

    report = calibrate_from_scores(genuine_scores, impostor_scores)
    print(format_calibration_table(report, impostor_source=impostor_source))

    if apply_config:
        cfg.similarity_threshold = report.recommended_threshold
        cfg.centroid_threshold = report.recommended_centroid_threshold
        save_biometric_config(cfg, config_path)
        print(f"\nUpdated config saved to: {config_path}")
    else:
        print("\nRe-run with `--apply` to save recommended thresholds to biometric_config.json.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m security.calibrate",
        description="Calibrate ArcFace similarity threshold for strict low-FAR operation",
    )
    parser.add_argument("--config", default=None, help="Path to biometric_config.json")
    parser.add_argument("--base-dir", default=".", help="Project root directory")
    parser.add_argument("--genuine-dir", default=None, help="Directory of genuine owner probe images")
    parser.add_argument("--impostors", default=None, help="Directory of impostor images or .npy embeddings")
    parser.add_argument("--apply", action="store_true", help="Write calibrated threshold to config")
    args = parser.parse_args(argv)
    base_dir = os.path.abspath(args.base_dir)
    cfg = load_biometric_config(config_path=args.config, base_dir=base_dir)
    return run_cli_calibration(
        cfg=cfg,
        base_dir=base_dir,
        config_path=args.config or os.path.join(base_dir, "security", "biometric_config.json"),
        genuine_dir=args.genuine_dir,
        impostors_path=args.impostors,
        apply_config=bool(args.apply),
    )


if __name__ == "__main__":
    raise SystemExit(main())
