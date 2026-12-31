"""Offline unit tests for video_maker.py and background_audio.py."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import background_audio
import video_maker

_SAMPLE_AYAH = {
    "surah_number": 2,
    "surah_name": "Al-Baqara",
    "surah_name_arabic": "سُورَةُ البَقَرَةِ",
    "ayah_number": 115,
    "arabic_text": "وَلِلَّهِ الْمَشْرِقُ وَالْمَغْرِبُ",
    "translation": "اور مشرق اور مغرب سب خدا ہی کا ہے۔",
    "translator_name": "Fateh Muhammad Jalandhry",
    "source_api": "https://api.alquran.cloud/v1 (quran-uthmani, ur.jalandhry)",
}


class TestBackgroundAudioLicenses(unittest.TestCase):
    def test_license_allowlist(self) -> None:
        self.assertTrue(background_audio.is_license_allowed("CC0"))
        self.assertTrue(background_audio.is_license_allowed("CC BY 4.0"))
        self.assertTrue(background_audio.is_license_allowed("Pixabay License"))
        self.assertTrue(background_audio.is_license_allowed("YouTube Audio Library"))
        self.assertFalse(background_audio.is_license_allowed("Unknown"))
        self.assertFalse(background_audio.is_license_allowed("All Rights Reserved"))

    def test_cc_by_requires_attribution(self) -> None:
        with self.assertRaises(background_audio.AudioLicenseError):
            background_audio._validate_metadata({
                "title": "Ambient Track",
                "source_url": "https://example.com/track",
                "license": "CC BY 4.0",
                "attribution": "",
                "mood_tags": ["calm"],
                "allows_public_youtube": True,
            })


class TestVideoMaker(unittest.TestCase):
    def test_make_video_h264_aac_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = video_maker.make_video(
                surah=2,
                ayah=115,
                duration=6.0,
                hook="Take 6 seconds to reflect on this ayah",
                output_dir=tmp,
                ayah_data=_SAMPLE_AYAH,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["resolution"], "1080x1920")
            self.assertEqual(res["fps"], 30)
            self.assertFalse(res["approved_for_upload"])
            self.assertTrue(os.path.isfile(res["video_path"]))
            self.assertGreater(res["file_size_bytes"], 0)
            log_file = os.path.join(tmp, video_maker.VIDEO_CONFIG["log_filename"])
            self.assertTrue(os.path.isfile(log_file))
            with open(log_file, "r", encoding="utf-8") as fh:
                entries = json.load(fh)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["ayah"], "2:115")

    def test_refuses_recitation_without_permission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "rec.mp3")
            with open(fake, "wb") as fh:
                fh.write(b"fake")
            with self.assertRaises(video_maker.VideoMakerError):
                video_maker.make_video(
                    surah=2,
                    ayah=115,
                    duration=10.0,
                    recitation_path=fake,
                    has_written_audio_permission=False,
                    output_dir=tmp,
                    ayah_data=_SAMPLE_AYAH,
                )


if __name__ == "__main__":
    unittest.main()
