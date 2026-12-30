"""Offline unit tests for core.voice_auth (no microphone required).

Run:  python test_voice_auth.py
"""
import os
import tempfile
import unittest
import numpy as np

from core.voice_auth import (
    VoiceAuthenticator,
    extract_voice_embedding,
    is_sensitive_command,
)


def _synth_speaker(f0, f1, f2, duration_s=1.8, amp=0.45, mod=0.0, sr=16000):
    t = np.linspace(0.0, duration_s, int(duration_s * sr), endpoint=False)
    pitch = f0 * (1.0 + 0.08 * np.sin(2.0 * np.pi * (2.4 + mod) * t))
    phase = np.cumsum(2.0 * np.pi * pitch / sr)
    glottal = sum(np.sin(k * phase) / (k ** 1.1) for k in range(1, 16))
    env = 0.6 + 0.4 * np.sin(2.0 * np.pi * (3.1 + mod) * t)
    formant = np.sin(2.0 * np.pi * f1 * t) * 0.6 + np.sin(2.0 * np.pi * f2 * t) * 0.4
    sig = amp * env * (0.55 * glottal + 0.45 * formant * np.sin(phase))
    return (np.clip(sig, -1.0, 1.0) * 30000).astype("int16")


class TestVoiceEmbedding(unittest.TestCase):
    def test_rejects_empty_and_silence(self):
        emb, info = extract_voice_embedding(np.zeros(16000, dtype="int16"))
        self.assertIsNone(emb)
        self.assertEqual(info["reason"], "too_quiet")

        emb2, info2 = extract_voice_embedding(np.zeros(200, dtype="int16"))
        self.assertIsNone(emb2)
        self.assertEqual(info2["reason"], "too_short")

    def test_same_speaker_volume_invariant_and_separates_impostor(self):
        owner_loud = _synth_speaker(125, 520, 1450, amp=0.55, mod=0.0)
        owner_quiet = _synth_speaker(128, 540, 1480, amp=0.14, mod=1.1)
        impostor_high = _synth_speaker(220, 790, 2280, amp=0.45, mod=0.3)

        e1, i1 = extract_voice_embedding(owner_loud)
        e2, _ = extract_voice_embedding(owner_quiet)
        e_imp, _ = extract_voice_embedding(impostor_high)

        self.assertIsNotNone(e1)
        self.assertEqual(i1["reason"], "ok")
        self.assertAlmostEqual(float(np.linalg.norm(e1)), 1.0, places=4)
        self.assertGreater(float(np.dot(e1, e2)), 0.90)
        self.assertLess(float(np.dot(e1, e_imp)), 0.40)


class TestVoiceAuthenticator(unittest.TestCase):
    def test_enroll_verify_append_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "voice_embeddings.npy")
            auth = VoiceAuthenticator(path)
            self.assertFalse(auth.has_profile())
            self.assertEqual(auth.verify(_synth_speaker(125, 520, 1450))["reason"], "no_profile")

            s1, _ = extract_voice_embedding(_synth_speaker(125, 520, 1450, mod=0.0))
            s2, _ = extract_voice_embedding(_synth_speaker(127, 530, 1470, mod=0.5))
            count = auth.save_embeddings([s1, s2], append=False)
            self.assertEqual(count, 2)
            self.assertTrue(auth.has_profile())

            ok_res = auth.verify(_synth_speaker(126, 535, 1460, amp=0.18, mod=0.9), strict=True)
            self.assertTrue(ok_res["ok"])

            bad_res = auth.verify(_synth_speaker(215, 780, 2250, amp=0.45, mod=0.2), strict=False)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["reason"], "mismatch")

            s3, _ = extract_voice_embedding(_synth_speaker(124, 515, 1440, mod=1.2))
            self.assertEqual(auth.save_embeddings([s3], append=True), 3)
            self.assertEqual(auth.sample_count(), 3)

            auth.clear_profile()
            self.assertFalse(auth.has_profile())
            self.assertEqual(auth.sample_count(), 0)


class TestSensitiveClassifier(unittest.TestCase):
    def test_sensitive_vs_normal_commands(self):
        for cmd in (
            "unlock project alpha",
            "lock jarvis",
            "send email to ali",
            "whatsapp mom saying hello",
            "shut down the laptop",
            "disable voice lock",
            "forget everything",
            "start telegram",
        ):
            self.assertTrue(is_sensitive_command(cmd), f"Expected sensitive: {cmd}")

        for cmd in (
            "what is the weather today",
            "open youtube",
            "add task finish report",
            "how many unread emails",
            "what time is it",
        ):
            self.assertFalse(is_sensitive_command(cmd), f"Expected non-sensitive: {cmd}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
