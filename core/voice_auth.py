"""Pure-NumPy Speaker Voiceprint Biometrics (MFCC + Delta + Prosody/Pitch).

Zero heavy ML dependencies: uses NumPy FFT, Mel filterbanks, DCT-II MFCCs,
delta dynamics, spectral brightness, and autocorrelation pitch F0.
"""
import os
import re
import threading
import numpy as np


DEFAULT_SENSITIVE_COSINE = 0.72
DEFAULT_STRICT_COSINE = 0.78
MIN_ACTIVE_FRAMES = 18  # ~0.20s of active speech after silence trimming

ENROLL_PROMPTS = [
    "Jarvis, verify my voice and open my workspace.",
    "Check my emails, tasks, and calendar for today.",
    "Lock my projects and protect my private files.",
    "Hello Jarvis, this is Muhammad Ali speaking.",
]

# Precompute Mel & DCT tables per (sample_rate, n_fft) for fast verification
_TABLE_CACHE = {}
_TABLE_LOCK = threading.Lock()


def _hz_to_mel(hz):
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel):
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def _get_filter_tables(sample_rate=16000, n_fft=512, n_mels=26, n_mfcc=16):
    key = (int(sample_rate), int(n_fft), int(n_mels), int(n_mfcc))
    with _TABLE_LOCK:
        cached = _TABLE_CACHE.get(key)
        if cached is not None:
            return cached

        low_mel = _hz_to_mel(80.0)
        high_mel = _hz_to_mel(min(7600.0, sample_rate * 0.5 - 50.0))
        mel_pts = np.linspace(low_mel, high_mel, n_mels + 2)
        hz_pts = _mel_to_hz(mel_pts)
        bins = np.floor((n_fft + 1) * hz_pts / float(sample_rate)).astype(int)

        fb = np.zeros((n_mels, n_fft // 2 + 1), dtype="float32")
        for m in range(1, n_mels + 1):
            f_left, f_center, f_right = bins[m - 1], bins[m], bins[m + 1]
            if f_center <= f_left:
                f_center = f_left + 1
            if f_right <= f_center:
                f_right = f_center + 1
            for k in range(max(0, f_left), min(f_center, fb.shape[1])):
                fb[m - 1, k] = (k - f_left) / float(f_center - f_left)
            for k in range(max(0, f_center), min(f_right, fb.shape[1])):
                fb[m - 1, k] = (f_right - k) / float(f_right - f_center)

        # Orthogonal DCT-II basis for coefficients 1..n_mfcc (skipping c0 energy)
        k_idx = np.arange(1, n_mfcc + 1, dtype="float32")[:, None]
        n_idx = np.arange(n_mels, dtype="float32")[None, :]
        dct = np.cos(np.pi * k_idx * (n_idx + 0.5) / float(n_mels)) * np.sqrt(2.0 / float(n_mels))

        freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sample_rate)).astype("float32")
        tables = (fb, dct.astype("float32"), freqs)
        _TABLE_CACHE[key] = tables
        return tables


def _to_mono_float(samples):
    if samples is None:
        return np.zeros(0, dtype="float32")
    arr = np.asarray(samples)
    if arr.size == 0:
        return np.zeros(0, dtype="float32")
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1)
    if np.issubdtype(arr.dtype, np.integer):
        info = np.iinfo(arr.dtype)
        scale = float(max(abs(info.min), info.max)) or 32768.0
        x = arr.astype("float32") / scale
    else:
        x = arr.astype("float32")
        mx = float(np.max(np.abs(x))) if x.size else 0.0
        if mx > 1.5:
            x = x / 32768.0
    return x


def _frame_signal(x, win_len, hop_len):
    n = len(x)
    if n < win_len:
        return np.zeros((0, win_len), dtype="float32")
    count = 1 + (n - win_len) // hop_len
    idx = np.arange(win_len)[None, :] + np.arange(count)[:, None] * hop_len
    return x[idx]


def _estimate_f0(frames, sample_rate):
    """Estimate voiced frame pitch (Hz) via normalized autocorrelation (65-380 Hz)."""
    if len(frames) == 0:
        return np.zeros(0, dtype="float32"), 0.0
    min_lag = max(2, int(sample_rate / 380.0))
    max_lag = min(frames.shape[1] - 2, int(sample_rate / 65.0))
    if max_lag <= min_lag:
        return np.zeros(0, dtype="float32"), 0.0

    f0_vals = []
    for fr in frames:
        v = fr - np.mean(fr)
        energy = float(np.dot(v, v))
        if energy <= 1e-8:
            continue
        ac = np.correlate(v, v, mode="full")[len(v) - 1:]
        seg = ac[min_lag:max_lag + 1] / energy
        if seg.size == 0:
            continue
        best_i = int(np.argmax(seg))
        if float(seg[best_i]) >= 0.35:
            lag = min_lag + best_i
            f0_vals.append(float(sample_rate) / float(lag))
    voiced_ratio = float(len(f0_vals)) / float(len(frames))
    return np.asarray(f0_vals, dtype="float32"), voiced_ratio


def _unit_vec(v):
    n = float(np.linalg.norm(v))
    return (v / n).astype("float32") if n > 1e-8 else np.zeros_like(v, dtype="float32")


def extract_voice_embedding(samples, sample_rate=16000):
    """Extract a unit-norm speaker voiceprint vector from mono speech audio.

    Returns (embedding_1d_float32, info_dict). Embedding is None if speech is too quiet/short.
    """
    x = _to_mono_float(samples)
    win_len = max(160, int(0.025 * sample_rate))
    hop_len = max(80, int(0.010 * sample_rate))
    if len(x) < win_len * 4:
        return None, {"reason": "too_short", "active_frames": 0}

    x = x - float(np.mean(x))
    raw_frames = _frame_signal(x, win_len, hop_len)
    if len(raw_frames) == 0:
        return None, {"reason": "too_short", "active_frames": 0}

    rms = np.sqrt(np.mean(raw_frames ** 2, axis=1))
    peak_rms = float(np.percentile(rms, 95))
    if peak_rms < 0.006:
        return None, {"reason": "too_quiet", "active_frames": 0}

    active_mask = rms >= max(0.006, 0.18 * peak_rms)
    active_count = int(np.sum(active_mask))
    if active_count < MIN_ACTIVE_FRAMES:
        return None, {"reason": "too_short", "active_frames": active_count}

    # Normalize amplitude using speech RMS so mic volume changes don't break similarity
    x_norm = x / peak_rms
    act_raw = _frame_signal(x_norm, win_len, hop_len)[active_mask]

    # Pre-emphasis + Hamming window for spectral / MFCC extraction
    x_pre = np.empty_like(x_norm)
    x_pre[0] = x_norm[0]
    x_pre[1:] = x_norm[1:] - 0.97 * x_norm[:-1]
    hamming = np.hamming(win_len).astype("float32")
    act_pre = _frame_signal(x_pre, win_len, hop_len)[active_mask] * hamming[None, :]

    n_fft = 512 if win_len <= 512 else 1024
    fb, dct, freqs = _get_filter_tables(sample_rate=sample_rate, n_fft=n_fft)

    mag = np.abs(np.fft.rfft(act_pre, n=n_fft)).astype("float32")
    power = (mag ** 2) / float(n_fft)
    mel_e = np.maximum(power @ fb.T, 1e-10)
    log_mel = np.log(mel_e)
    # Remove per-frame log-energy offset so vocal-tract formant shape is volume-invariant
    log_mel_shape = log_mel - np.mean(log_mel, axis=1, keepdims=True)
    mfcc = log_mel_shape @ dct.T  # shape: (active_count, 16), c1..c16

    # Sinusoidal cepstral liftering; drop c1 (global tilt) so c2..c16 formant shape dominates
    k_lift = np.arange(1, mfcc.shape[1] + 1, dtype="float32")
    lifter = 1.0 + 11.0 * np.sin(np.pi * k_lift / 22.0)
    mfcc_l = (mfcc * lifter[None, :])[:, 1:]

    mfcc_mean = np.mean(mfcc_l, axis=0)
    mfcc_std = np.std(mfcc_l, axis=0)

    # Temporal articulation dynamics on CMVN-normalized MFCCs
    mfcc_cmvn = (mfcc_l - mfcc_mean[None, :]) / np.maximum(mfcc_std[None, :], 1e-4)
    delta = np.gradient(mfcc_cmvn, axis=0) if len(mfcc_cmvn) >= 3 else np.zeros_like(mfcc_cmvn)
    delta_std = np.std(delta, axis=0)

    # Spectral centroid & 85% rolloff (centered around typical speech values so voices diverge cleanly)
    nyq = max(1.0, float(sample_rate) * 0.5)
    mag_sum = np.maximum(np.sum(mag, axis=1), 1e-8)
    centroid = np.sum(mag * freqs[None, :], axis=1) / mag_sum / nyq

    pow_sum = np.maximum(np.sum(power, axis=1), 1e-10)
    cum_pow = np.cumsum(power, axis=1) / pow_sum[:, None]
    roll_idx = np.argmax(cum_pow >= 0.85, axis=1)
    rolloff = freqs[roll_idx] / nyq

    # Zero-crossing rate on raw normalized speech frames
    signs = np.signbit(act_raw)
    zcr = np.mean(signs[:, 1:] != signs[:, :-1], axis=1).astype("float32")

    # Fundamental pitch F0 stats
    f0_vals, voiced_ratio = _estimate_f0(act_raw, sample_rate)
    if f0_vals.size >= 3:
        f0_med = (float(np.median(f0_vals)) - 150.0) / 50.0
        f0_iqr = (float(np.percentile(f0_vals, 75) - np.percentile(f0_vals, 25)) - 20.0) / 40.0
    else:
        f0_med = 0.0
        f0_iqr = 0.0

    prosody = np.array([
        (float(np.mean(centroid)) - 0.16) * 8.0,
        (float(np.std(centroid)) - 0.05) * 10.0,
        (float(np.mean(rolloff)) - 0.28) * 6.0,
        (float(np.std(rolloff)) - 0.08) * 8.0,
        (float(np.mean(zcr)) - 0.12) * 8.0,
        (float(np.std(zcr)) - 0.06) * 10.0,
        f0_med,
        f0_iqr,
        (voiced_ratio - 0.5) * 2.0,
    ], dtype="float32")

    # Group L2-normalization + weighting balances formant timbre, articulation, and pitch/brightness
    emb = np.concatenate([
        0.48 * _unit_vec(mfcc_mean),
        0.18 * _unit_vec(mfcc_std),
        0.10 * _unit_vec(delta_std),
        0.24 * _unit_vec(prosody),
    ]).astype("float32")
    emb = _unit_vec(emb)
    return emb, {"reason": "ok", "active_frames": active_count, "voiced_ratio": round(voiced_ratio, 2)}


def is_sensitive_command(command):
    """Return True if the spoken command performs a sensitive/protected operation."""
    c = (command or "").strip().lower()
    if not c:
        return False

    # Security / biometric / lock controls
    if re.search(
        r"\b(lock jarvis|lock yourself|lock screen jarvis|lock now|"
        r"(?:enroll|register|update|improve|retrain|reset|delete|disable|turn off)\b.*\b(?:face|voice)|"
        r"face (?:login|lock) (?:off|disable)|"
        r"voice (?:lock|guard|auth|biometric) (?:off|disable|on|enable|sensitive|strict)|"
        r"(?:disable|turn off)\b.*\b(?:idle lock|auto lock|presence|walk ?away|surfer lock)|"
        r"idle lock off|surfer lock off|presence (?:mode|guard) off)\b",
        c,
    ):
        return True

    # Project Vault protection / unlock
    if re.search(r"\b(unlock|lock|protect)\b.*\b(project|projects|folder|vault)\b", c):
        return True

    # Outbound messages, calls & remote bridges
    if re.search(
        r"\b((?:send|schedule) (?:an? )?(?:email|mail|whatsapp|sms|message|text|this|it)|"
        r"email (?:to )?[a-z]+|whatsapp [a-z]+ (?:saying|that)|"
        r"call [a-z]+|start telegram|stop telegram|telegram)\b",
        c,
    ):
        return True

    # Power, destructive & file/memory wipes
    if re.search(
        r"\b(shut ?down|restart (?:the )?(?:computer|laptop|pc)|sign out|log off|sleep (?:the )?(?:computer|laptop|pc)|"
        r"forget everything|clear (?:all )?tasks|delete (?:file|folder|note|task|contact)|"
        r"remove (?:file|folder|contact)|organize (?:downloads|desktop|files)|close (?:this )?window)\b",
        c,
    ):
        return True

    return False


class VoiceAuthenticator:
    """Manages enrolled speaker embeddings and real-time voiceprint verification."""

    def __init__(self, emb_path):
        self.emb_path = emb_path
        self._lock = threading.Lock()
        self._refs = None
        self._centroid = None
        self._mtime = 0.0

    def has_profile(self):
        return os.path.isfile(self.emb_path)

    def _load(self):
        if not os.path.isfile(self.emb_path):
            self._refs = None
            self._centroid = None
            self._mtime = 0.0
            return None, None
        mt = os.path.getmtime(self.emb_path)
        if self._refs is None or mt != self._mtime:
            arr = np.load(self.emb_path).astype("float32")
            if arr.ndim == 1:
                arr = arr.reshape(1, -1)
            # Re-normalize defensively in case of manual edits
            norms = np.maximum(np.linalg.norm(arr, axis=1, keepdims=True), 1e-8)
            arr = arr / norms
            self._refs = arr
            self._centroid = _unit_vec(np.mean(arr, axis=0))
            self._mtime = mt
        return self._refs, self._centroid

    def sample_count(self):
        with self._lock:
            refs, _ = self._load()
            return 0 if refs is None else int(len(refs))

    def save_embeddings(self, vectors, append=False):
        vecs = [np.asarray(v, dtype="float32").reshape(-1) for v in vectors if v is not None]
        if not vecs:
            return 0
        new_arr = np.vstack(vecs).astype("float32")
        norms = np.maximum(np.linalg.norm(new_arr, axis=1, keepdims=True), 1e-8)
        new_arr = new_arr / norms

        with self._lock:
            if append:
                old, _ = self._load()
                if old is not None and old.shape[1] == new_arr.shape[1]:
                    new_arr = np.vstack([old, new_arr])
            if len(new_arr) > 20:
                new_arr = new_arr[-20:]
            np.save(self.emb_path, new_arr)
            self._refs = new_arr
            self._centroid = _unit_vec(np.mean(new_arr, axis=0))
            self._mtime = os.path.getmtime(self.emb_path)
            return int(len(new_arr))

    def clear_profile(self):
        with self._lock:
            self._refs = None
            self._centroid = None
            self._mtime = 0.0
            if os.path.isfile(self.emb_path):
                os.remove(self.emb_path)

    def verify(self, samples, sample_rate=16000, strict=False):
        """Compare spoken audio against saved voiceprint.

        Returns dict: {ok, score, max_score, centroid_score, threshold, reason}.
        """
        with self._lock:
            refs, centroid = self._load()
        if refs is None or len(refs) == 0:
            return {"ok": False, "score": 0.0, "threshold": 0.0, "reason": "no_profile"}

        emb, info = extract_voice_embedding(samples, sample_rate=sample_rate)
        if emb is None:
            return {"ok": False, "score": 0.0, "threshold": 0.0, "reason": info.get("reason", "invalid")}

        if refs.shape[1] != emb.shape[0]:
            return {"ok": False, "score": 0.0, "threshold": 0.0, "reason": "dim_mismatch"}

        sims = refs @ emb
        max_cos = float(np.max(sims))
        cen_cos = float(np.dot(centroid, emb))
        score = 0.55 * cen_cos + 0.45 * max_cos
        thresh = DEFAULT_STRICT_COSINE if strict else DEFAULT_SENSITIVE_COSINE
        ok = (score >= thresh) and (cen_cos >= thresh - 0.04)
        return {
            "ok": bool(ok),
            "score": round(score, 3),
            "max_score": round(max_cos, 3),
            "centroid_score": round(cen_cos, 3),
            "threshold": thresh,
            "reason": "ok" if ok else "mismatch",
        }
