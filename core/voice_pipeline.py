"""Low-latency voice pipeline: streaming in-memory Edge-TTS PCM playback, adaptive VAD endpointing,
global Windows Push-to-Talk (PTT) hotkey monitor, and echo-gated barge-in speech capture.
"""
import asyncio
from collections import deque
import concurrent.futures
from concurrent.futures.thread import ThreadPoolExecutor as _RealThreadPoolExecutor
import ctypes
import os
import queue
import threading
import time
import numpy as np

# Ensure Python 3.15 lazy_import does not break asyncio.run_in_executor() inside edge_tts/aiohttp.
concurrent.futures.ThreadPoolExecutor = _RealThreadPoolExecutor


VALID_LISTENING_MODES = ("wake_word", "friend", "ptt")

PTT_HOTKEY_PRESETS = {
    "ctrl_shift_space": {"label": "Ctrl+Shift+Space", "vks": (0x11, 0x10, 0x20)},
    "ctrl_space": {"label": "Ctrl+Space", "vks": (0x11, 0x20)},
    "f9": {"label": "F9", "vks": (0x78,)},
    "right_ctrl": {"label": "Right Ctrl", "vks": (0xA3,)},
}


def is_vk_combo_down(vks):
    """Return True if every Win32 virtual-key code in vks is currently pressed."""
    if not vks or os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        return all(bool(user32.GetAsyncKeyState(int(vk)) & 0x8000) for vk in vks)
    except Exception:
        return False


class PushToTalkMonitor:
    """Global Windows Push-to-Talk hold-to-speak monitor using GetAsyncKeyState."""

    def __init__(self, get_preset_fn=None, on_press=None, on_release=None, poll_interval_s=0.035):
        self.get_preset_fn = get_preset_fn or (lambda: "ctrl_shift_space")
        self.on_press = on_press
        self.on_release = on_release
        self.poll_interval_s = max(0.02, float(poll_interval_s))
        self._pressed = False
        self._stop = threading.Event()
        self._thread = None

    def current_preset(self):
        key = str(self.get_preset_fn() or "ctrl_shift_space").strip().lower()
        return PTT_HOTKEY_PRESETS.get(key, PTT_HOTKEY_PRESETS["ctrl_shift_space"])

    def hotkey_label(self):
        return self.current_preset()["label"]

    def is_pressed(self):
        return is_vk_combo_down(self.current_preset()["vks"])

    def poll_once(self):
        down = self.is_pressed()
        if down and not self._pressed:
            self._pressed = True
            if self.on_press:
                try:
                    self.on_press()
                except Exception:
                    pass
        elif not down and self._pressed:
            self._pressed = False
            if self.on_release:
                try:
                    self.on_release()
                except Exception:
                    pass
        return down

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="jarvis_ptt_monitor")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(self.poll_interval_s):
            self.poll_once()


class AdaptiveVAD:
    """Adaptive energy + zero-crossing stability VAD with dynamic endpointing hangover."""

    def __init__(
        self,
        min_hangover_s=0.45,
        max_hangover_s=0.90,
        noise_mult=2.8,
        min_threshold=145.0,
    ):
        self.min_hangover_s = float(min_hangover_s)
        self.max_hangover_s = float(max_hangover_s)
        self.noise_mult = float(noise_mult)
        self.min_threshold = float(min_threshold)

    @staticmethod
    def frame_stats(samples_i16):
        """Return (rms, zcr) for a 1-D int16 frame."""
        arr = np.asarray(samples_i16, dtype="float32").reshape(-1)
        if arr.size == 0:
            return 0.0, 0.0
        rms = float(np.sqrt(np.mean(arr * arr)))
        if arr.size < 2:
            return rms, 0.0
        signs = np.signbit(arr)
        zcr = float(np.mean(signs[1:] != signs[:-1]))
        return rms, zcr

    def threshold_for(self, noise_floor):
        nf = max(30.0, float(noise_floor or 100.0))
        return max(nf * self.noise_mult, self.min_threshold)

    def is_voiced(self, samples_i16, threshold, speech_active=False):
        rms, zcr = self.frame_stats(samples_i16)
        cutoff = threshold * (0.68 if speech_active else 1.0)
        if rms <= cutoff:
            return False, rms
        # Reject extreme high-frequency hiss/clicks near ZCR=0.5+ unless strongly voiced
        if not speech_active and zcr > 0.45 and rms < cutoff * 1.35:
            return False, rms
        return True, rms

    def compute_hangover_s(self, utterance_s, peak_rms, noise_floor):
        """Shorter hangover for brisk commands; slightly longer for multi-clause dictation."""
        nf = max(30.0, float(noise_floor or 100.0))
        snr = float(peak_rms or 0.0) / nf
        dur = max(0.0, float(utterance_s or 0.0))
        # Crisp high-SNR short utterances endpoint rapidly (~0.45s); longer dictation gives brief breathing pauses (~0.85s)
        dur_factor = min(1.0, dur / 4.0)
        snr_trim = 0.12 if snr >= 8.0 else 0.0
        hang = self.min_hangover_s + (self.max_hangover_s - self.min_hangover_s) * dur_factor - snr_trim
        return max(0.38, min(self.max_hangover_s, round(hang, 3)))


class StreamingTTSPlayer:
    """In-memory Edge-TTS stream synthesizer + Qt QAudioDecoder + sounddevice OutputStream playback."""

    def __init__(self, sample_rate=24000, on_chunk_rms=None):
        self.sample_rate = int(sample_rate)
        self.on_chunk_rms = on_chunk_rms
        self._speaker_rms = 0.0
        self._rms_lock = threading.Lock()
        self._dec_q = None
        self._dec_ready = threading.Event()
        self._dec_lock = threading.Lock()
        self._play_lock = threading.Lock()
        self.last_decoder_backend = "none"
        self.last_decode_error = ""

    def current_speaker_rms(self):
        with self._rms_lock:
            return self._speaker_rms

    def _set_speaker_rms(self, val):
        with self._rms_lock:
            self._speaker_rms = float(val)
        if self.on_chunk_rms:
            try:
                self.on_chunk_rms(float(val))
            except Exception:
                pass

    def _ensure_decoder_thread(self):
        with self._dec_lock:
            if self._dec_q is not None:
                return
            self._dec_q = queue.Queue()
            t = threading.Thread(target=self._qt_decoder_loop, daemon=True, name="jarvis_qt_audio_dec")
            t.start()
        self._dec_ready.wait(timeout=5.0)

    def _qt_decoder_loop(self):
        os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")
        try:
            from PySide6.QtCore import QBuffer, QByteArray, QCoreApplication, QEventLoop, QIODevice, QTimer
            from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat

            app = QCoreApplication.instance() or QCoreApplication([])
            self._dec_ready.set()
            while True:
                item = self._dec_q.get()
                if item is None:
                    break
                mp3_bytes, res_q = item
                try:
                    dec = QAudioDecoder()
                    fmt = QAudioFormat()
                    fmt.setSampleRate(self.sample_rate)
                    fmt.setChannelCount(1)
                    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
                    dec.setAudioFormat(fmt)

                    ba = QByteArray(mp3_bytes)
                    qbuf = QBuffer(ba)
                    qbuf.open(QIODevice.OpenModeFlag.ReadOnly)
                    dec.setSourceDevice(qbuf)

                    pcm = bytearray()
                    loop = QEventLoop()
                    dec.bufferReady.connect(lambda d=dec, out=pcm: out.extend(bytes(d.read().data())))
                    dec.finished.connect(loop.quit)
                    dec.error.connect(lambda _e, lp=loop: lp.quit())
                    dec.start()
                    QTimer.singleShot(8000, loop.quit)
                    loop.exec()
                    qbuf.close()
                    arr = np.frombuffer(bytes(pcm), dtype="int16").copy()
                    res_q.put(arr)
                except Exception:
                    res_q.put(np.zeros(0, dtype="int16"))
        except Exception:
            self._dec_ready.set()

    def _decode_mp3_non_qt(self, mp3_bytes):
        """Decode MP3 bytes to mono int16 PCM at self.sample_rate without PySide6."""
        self.last_decoder_backend = "none"
        self.last_decode_error = ""
        errors = []

        # 1. Try miniaudio (lightweight pure-wheel MP3 decoder, preferred in .venv)
        try:
            import miniaudio
            dec = miniaudio.decode(
                mp3_bytes,
                output_format=miniaudio.SampleFormat.SIGNED16,
                nchannels=1,
                sample_rate=self.sample_rate,
            )
            arr = np.frombuffer(dec.samples, dtype="int16").copy()
            if len(arr) > 0:
                self.last_decoder_backend = "miniaudio"
                return arr
            errors.append("miniaudio:0_samples")
        except Exception as exc:
            errors.append(f"miniaudio:{type(exc).__name__}:{exc}")

        # 2. Try PyAV if installed
        try:
            import io as _io
            import av
            container = av.open(_io.BytesIO(mp3_bytes), format="mp3")
            resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=self.sample_rate)
            chunks = []
            for frame in container.decode(audio=0):
                for rf in resampler.resample(frame):
                    chunks.append(rf.to_ndarray().reshape(-1).astype("int16"))
            if chunks:
                self.last_decoder_backend = "av"
                return np.concatenate(chunks)
            errors.append("av:0_samples")
        except Exception as exc:
            errors.append(f"av:{type(exc).__name__}:{exc}")

        # 3. Try ffmpeg subprocess pipe if available on PATH
        try:
            import subprocess as _sp
            proc = _sp.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-i", "pipe:0", "-f", "s16le", "-acodec", "pcm_s16le",
                    "-ac", "1", "-ar", str(self.sample_rate), "pipe:1",
                ],
                input=mp3_bytes,
                capture_output=True,
                timeout=8.0,
            )
            if proc.returncode == 0 and proc.stdout:
                arr = np.frombuffer(proc.stdout, dtype="int16").copy()
                if len(arr) > 0:
                    self.last_decoder_backend = "ffmpeg"
                    return arr
            errors.append(f"ffmpeg:rc={proc.returncode}")
        except Exception as exc:
            errors.append(f"ffmpeg:{type(exc).__name__}:{exc}")

        self.last_decode_error = "; ".join(errors)
        return np.zeros(0, dtype="int16")

    def decode_mp3_bytes(self, mp3_bytes):
        if not mp3_bytes:
            return np.zeros(0, dtype="int16")
        # Prefer lightweight non-Qt decoder when available so 24 kHz PCM works without PySide6.
        arr = self._decode_mp3_non_qt(mp3_bytes)
        if len(arr) > 0:
            return arr
        self._ensure_decoder_thread()
        rq = queue.Queue(maxsize=1)
        self._dec_q.put((mp3_bytes, rq))
        try:
            return rq.get(timeout=8.5)
        except Exception:
            return np.zeros(0, dtype="int16")

    def synthesize_edge_bytes(self, text, voice, rate="+4%", stop_event=None, timeout_s=6.0):
        """Stream MP3 audio bytes from edge_tts entirely in memory with a hard timeout."""
        import edge_tts

        async def _pull():
            comm = edge_tts.Communicate(text, voice, rate=rate)
            buf = bytearray()
            async for chunk in comm.stream():
                if stop_event and stop_event.is_set():
                    break
                if chunk.get("type") == "audio":
                    buf.extend(chunk.get("data") or b"")
            return bytes(buf)

        return asyncio.run(asyncio.wait_for(_pull(), timeout=max(1.0, float(timeout_s))))

    def play_pcm(self, pcm_i16, stop_event, sd_mod=None, block_ms=40):
        """Write int16 PCM in 40ms frames under a serialized lock for instant <=40ms barge-in cutoff."""
        if pcm_i16 is None or len(pcm_i16) == 0:
            return False
        if sd_mod is None:
            import sounddevice as sd_mod

        block_samples = max(240, int(self.sample_rate * (block_ms / 1000.0)))
        arr = np.asarray(pcm_i16, dtype="int16").reshape(-1)
        with self._play_lock:
            try:
                with sd_mod.OutputStream(samplerate=self.sample_rate, channels=1, dtype="int16", blocksize=block_samples) as out:
                    idx = 0
                    total = len(arr)
                    while idx < total and not (stop_event and stop_event.is_set()):
                        chunk = arr[idx:idx + block_samples]
                        idx += block_samples
                        c_rms = float(np.sqrt(np.mean(chunk.astype("float32") ** 2)))
                        self._set_speaker_rms(c_rms)
                        out.write(chunk.reshape(-1, 1))
                    if stop_event and stop_event.is_set():
                        try:
                            out.abort()
                        except Exception as exc:
                            print(f"audio stream abort warning: {exc}")
                return True
            finally:
                self._set_speaker_rms(0.0)


def run_echo_gated_barge_in(
    stop_event,
    done_event,
    noise_level,
    speaker_rms_fn,
    on_interrupt,
    captured_queue,
    vad,
    fs=16000,
    mic_lock=None,
    sd_mod=None,
    is_running_fn=lambda: True,
):
    """Watch microphone while Jarvis speaks; on sustained human interruption, stop TTS and finish capturing the utterance."""
    if sd_mod is None:
        import sounddevice as sd_mod

    chunk = int(0.08 * fs)
    pre_roll = deque(maxlen=8)  # ~0.64s pre-roll so first words aren't clipped
    loud_streak = 0
    interrupted = False

    def _run():
        nonlocal loud_streak, interrupted
        try:
            lock_ctx = mic_lock if mic_lock is not None else _DummyLock()
            if mic_lock is not None and not mic_lock.acquire(blocking=False):
                return
            try:
                with sd_mod.InputStream(samplerate=fs, channels=1, dtype="int16", blocksize=chunk) as stream:
                    while not done_event.is_set() and not stop_event.is_set() and is_running_fn():
                        data, _ = stream.read(chunk)
                        frame = data.reshape(-1).copy()
                        pre_roll.append(frame)
                        rms, _ = vad.frame_stats(frame)
                        nf = max(30.0, float(noise_level or 100.0))
                        spk = float(speaker_rms_fn() or 0.0)
                        # Echo gate: ignore speaker bleed scaled below ~0.35 * spk_rms
                        echo_thr = max(nf * 7.5, spk * 0.42 + nf * 2.5, 2200.0)
                        if rms > echo_thr:
                            loud_streak += 1
                        else:
                            loud_streak = 0
                        if loud_streak >= 3:
                            interrupted = True
                            on_interrupt()
                            break

                    if interrupted and is_running_fn():
                        # Continue recording user's interrupting command in the SAME open stream!
                        frames = list(pre_roll)
                        utt_s = 0.0
                        quiet_s = 0.0
                        peak = 0.0
                        thr = vad.threshold_for(noise_level)
                        while is_running_fn() and utt_s < 12.0:
                            d, _ = stream.read(chunk)
                            fr = d.reshape(-1).copy()
                            frames.append(fr)
                            utt_s += 0.08
                            voiced, rms = vad.is_voiced(fr, thr, speech_active=True)
                            peak = max(peak, rms)
                            if voiced:
                                quiet_s = 0.0
                            else:
                                quiet_s += 0.08
                                hang = vad.compute_hangover_s(utt_s, peak, noise_level)
                                if quiet_s >= hang:
                                    break
                        if frames and utt_s >= 0.16:
                            samples = np.concatenate(frames).astype("int16")
                            captured_queue.put(samples)
            finally:
                if mic_lock is not None:
                    try:
                        mic_lock.release()
                    except Exception:
                        pass
        except Exception:
            pass

    t = threading.Thread(target=_run, daemon=True, name="jarvis_barge_in")
    t.start()
    return t


class _DummyLock:
    def acquire(self, blocking=True):
        return True

    def release(self):
        pass


def first_win_transcribe(providers, timeout_s=8.0, preferred_tag="whisper", confidence_fn=None):
    """Run STT provider callables concurrently; return immediately when preferred_tag wins with confidence.

    providers: list of (tag, callable_returning_str_or_list).
    Returns ordered list of (tag, transcript) tuples.
    """
    if not providers:
        return []
    res_q = queue.Queue()

    def _run(tag, fn):
        try:
            val = fn()
            if isinstance(val, str):
                lines = [val.strip()] if val.strip() else []
            elif isinstance(val, (list, tuple)):
                lines = [str(x).strip() for x in val if str(x).strip()]
            else:
                lines = []
            res_q.put((tag, lines))
        except Exception:
            res_q.put((tag, []))

    for tag, fn in providers:
        threading.Thread(target=_run, args=(tag, fn), daemon=True).start()

    deadline = time.monotonic() + max(0.5, float(timeout_s))
    collected = {}
    remaining = len(providers)
    while remaining > 0:
        wait = deadline - time.monotonic()
        if wait <= 0:
            break
        try:
            tag, lines = res_q.get(timeout=wait)
        except queue.Empty:
            break
        remaining -= 1
        collected[tag] = lines
        if tag == preferred_tag and lines:
            is_conf = confidence_fn(lines[0]) if callable(confidence_fn) else (len(lines[0].split()) >= 2 or len(lines[0]) >= 4)
            if is_conf:
                return [(tag, ln) for ln in lines]

    ordered = []
    for tag, _ in providers:
        for ln in collected.get(tag, []):
            ordered.append((tag, ln))
    return ordered
