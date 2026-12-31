"""Offline mocked unit tests for quran_source.py and hadith_source.py."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import hadith_source
import quran_source


class TestQuranSource(unittest.TestCase):
    def test_validation_rejects_bad_numbers(self) -> None:
        with self.assertRaises(ValueError):
            quran_source.get_ayah(0, 1)
        with self.assertRaises(ValueError):
            quran_source.get_ayah(115, 1)
        with self.assertRaises(ValueError):
            quran_source.get_ayah(2, 0)

    @patch("quran_source.requests.get")
    def test_get_ayah_parses_verbatim_response(self, mock_get: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "code": 200,
            "data": [
                {
                    "text": "ARABIC_TEXT",
                    "numberInSurah": 115,
                    "surah": {"number": 2, "englishName": "Al-Baqara", "name": "البقرة"},
                },
                {
                    "text": "URDU_TRANSLATION",
                    "edition": {"englishName": "Fateh Muhammad Jalandhry"},
                },
            ],
        }
        mock_get.return_value = mock_resp

        ayah = quran_source.get_ayah(2, 115)
        self.assertEqual(ayah["surah_name"], "Al-Baqara")
        self.assertEqual(ayah["ayah_number"], 115)
        self.assertEqual(ayah["arabic_text"], "ARABIC_TEXT")
        self.assertEqual(ayah["translation"], "URDU_TRANSLATION")
        self.assertEqual(ayah["translator_name"], "Fateh Muhammad Jalandhry")


class TestHadithSource(unittest.TestCase):
    def test_validation_rejects_bad_collection_or_number(self) -> None:
        with self.assertRaises(ValueError):
            hadith_source.get_hadith("unknown_book", 1)
        with self.assertRaises(ValueError):
            hadith_source.get_hadith("bukhari", 0)
        with self.assertRaises(ValueError):
            hadith_source.get_hadith("bukhari", 1, lang="xyz")

    @patch("hadith_source.requests.get")
    def test_get_hadith_returns_all_fields_and_grading(self, mock_get: MagicMock) -> None:
        ara_resp = MagicMock(status_code=200)
        ara_resp.json.return_value = {
            "metadata": {"name": "Sahih al Bukhari", "section": {"1": "Revelation"}},
            "hadiths": [
                {
                    "hadithnumber": 1,
                    "arabicnumber": 1,
                    "text": "ARABIC_HADITH",
                    "reference": {"book": 1, "hadith": 1},
                }
            ],
        }
        eng_resp = MagicMock(status_code=200)
        eng_resp.json.return_value = {
            "metadata": {"name": "Sahih al Bukhari", "section": {"1": "Revelation"}},
            "hadiths": [
                {
                    "hadithnumber": 1,
                    "arabicnumber": 1,
                    "text": "ENGLISH_HADITH",
                    "reference": {"book": 1, "hadith": 1},
                    "grades": [],
                }
            ],
        }
        mock_get.side_effect = [ara_resp, eng_resp]

        h = hadith_source.get_hadith("bukhari", 1, lang="eng")
        self.assertEqual(h["collection"], "Sahih al-Bukhari")
        self.assertEqual(h["book"], "Book 1: Revelation")
        self.assertEqual(h["hadith_number"], 1)
        self.assertEqual(h["arabic_text"], "ARABIC_HADITH")
        self.assertEqual(h["translation"], "ENGLISH_HADITH")
        self.assertIn("Sahih", h["grading"])
        self.assertEqual(h["sunnah_url"], "https://sunnah.com/bukhari:1")
        self.assertEqual(h["sunnah_verification"]["status"], "pending_api_key")

    @patch("hadith_source.requests.get")
    def test_verify_with_sunnah_match_and_mismatch(self, mock_get: MagicMock) -> None:
        base_record = {
            "collection_key": "tirmidhi",
            "hadith_number": 1,
            "arabic_text": "إِنَّمَا الأَعْمَالُ بِالنِّيَّاتِ",
            "grading": "grading not available",
        }
        # Exact match with missing grading in both sources -> grading not available
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {
            "collection": "tirmidhi",
            "hadithNumber": "1",
            "hadith": [{"lang": "ar", "body": "<p>إنما الأعمال بالنيات</p>", "grades": []}],
        }
        mock_get.return_value = ok_resp
        v_ok = hadith_source.verify_with_sunnah(base_record, api_key="fake-key")
        self.assertTrue(v_ok["verified"])
        self.assertEqual(v_ok["status"], "verified")
        self.assertEqual(v_ok["sunnah_grading"], "grading not available")
        self.assertEqual(v_ok["mismatches"], [])

        # Arabic + grading mismatch -> marked NOT VERIFIED with explicit mismatches
        bad_resp = MagicMock(status_code=200)
        bad_resp.json.return_value = {
            "collection": "tirmidhi",
            "hadithNumber": "1",
            "hadith": [
                {
                    "lang": "ar",
                    "body": "نص مختلف تماما",
                    "grades": [{"grade": "Daif", "graded_by": "Al-Albani"}],
                }
            ],
        }
        mock_get.return_value = bad_resp
        record_with_grade = dict(base_record, grading="Sahih")
        v_bad = hadith_source.verify_with_sunnah(record_with_grade, api_key="fake-key")
        self.assertFalse(v_bad["verified"])
        self.assertEqual(v_bad["status"], "not verified")
        self.assertGreaterEqual(len(v_bad["mismatches"]), 2)

    @patch("hadith_source.requests.get")
    def test_get_hadith_404_raises(self, mock_get: MagicMock) -> None:
        mock_get.return_value = MagicMock(status_code=404)
        with self.assertRaises(hadith_source.HadithSourceError):
            hadith_source.get_hadith("bukhari", 999999)

    def test_search_scholars_filters_to_approved_domains_only(self) -> None:
        fake_ddgs = MagicMock()
        fake_ddgs.__enter__.return_value = fake_ddgs
        fake_ddgs.text.return_value = [
            {
                "title": "Unverified Blog",
                "href": "https://random-blog.example/post",
                "body": "Should be ignored.",
            },
            {
                "title": "Ruling on fasting while travelling",
                "href": "https://islamqa.info/en/answers/123",
                "body": "Verbatim quote from IslamQA.",
            },
        ]
        with patch("ddgs.DDGS", return_value=fake_ddgs):
            out = hadith_source.search_scholars("fasting while travelling")
        self.assertTrue(out["found"])
        self.assertEqual(len(out["results"]), 1)
        self.assertEqual(out["results"][0]["institution"], "IslamQA.info")
        self.assertEqual(out["results"][0]["quote"], "Verbatim quote from IslamQA.")


if __name__ == "__main__":
    unittest.main()
