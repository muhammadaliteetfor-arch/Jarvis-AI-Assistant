"""Authentic Quran ayah fetcher using the free AlQuran Cloud REST API.

API:        https://api.alquran.cloud/v1 (free, no API key required)
Arabic:     quran-uthmani (Uthmani script)
Translator: ur.jalandhry — Fateh Muhammad Jalandhri (classical, widely trusted Urdu translation)

Important:
    This module NEVER generates, edits, or paraphrases Quranic text.
    All Arabic text and translations are returned verbatim from the API response.
"""
from __future__ import annotations

from typing import Any, Dict

import requests

API_BASE_URL = "https://api.alquran.cloud/v1"
ARABIC_EDITION = "quran-uthmani"
URDU_EDITION = "ur.jalandhry"
DEFAULT_TIMEOUT_S = 15


class QuranSourceError(RuntimeError):
    """Raised when an ayah cannot be fetched or validated from the Quran API."""


def get_ayah(
    surah_number: int,
    ayah_number: int,
    urdu_edition: str = URDU_EDITION,
    arabic_edition: str = ARABIC_EDITION,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> Dict[str, Any]:
    """Fetch verbatim Arabic text and Urdu translation for a Quran ayah.

    Args:
        surah_number: Surah index (1–114).
        ayah_number: Ayah index within the surah (>= 1).
        urdu_edition: AlQuran Cloud Urdu translation edition identifier.
        arabic_edition: AlQuran Cloud Arabic script edition identifier.
        timeout_s: HTTP request timeout in seconds.

    Returns:
        Dictionary containing surah_name, surah_name_arabic, surah_number,
        ayah_number, arabic_text, translation, translator_name, and source_api.
    """
    if not isinstance(surah_number, int) or isinstance(surah_number, bool):
        raise ValueError("surah_number must be an integer.")
    if not isinstance(ayah_number, int) or isinstance(ayah_number, bool):
        raise ValueError("ayah_number must be an integer.")
    if not (1 <= surah_number <= 114):
        raise ValueError(f"surah_number must be between 1 and 114 (got {surah_number}).")
    if ayah_number < 1:
        raise ValueError(f"ayah_number must be >= 1 (got {ayah_number}).")

    url = f"{API_BASE_URL}/ayah/{surah_number}:{ayah_number}/editions/{arabic_edition},{urdu_edition}"
    try:
        response = requests.get(url, timeout=timeout_s)
    except requests.RequestException as exc:
        raise QuranSourceError(f"Network error while contacting AlQuran Cloud API: {exc}") from exc

    if response.status_code == 404:
        raise QuranSourceError(
            f"Ayah not found: Surah {surah_number}, Ayah {ayah_number} does not exist."
        )
    if response.status_code != 200:
        raise QuranSourceError(
            f"AlQuran Cloud API returned HTTP {response.status_code} for {surah_number}:{ayah_number}."
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise QuranSourceError("AlQuran Cloud API returned invalid JSON.") from exc

    if payload.get("code") != 200 or not isinstance(payload.get("data"), list) or len(payload["data"]) < 2:
        status_msg = payload.get("status") or payload.get("data") or "Unexpected response"
        raise QuranSourceError(f"Unexpected API response for {surah_number}:{ayah_number}: {status_msg}")

    arabic_entry = payload["data"][0]
    urdu_entry = payload["data"][1]

    arabic_text = str(arabic_entry.get("text") or "").strip()
    translation = str(urdu_entry.get("text") or "").strip()
    if not arabic_text or not translation:
        raise QuranSourceError(
            f"API returned empty text for Surah {surah_number}, Ayah {ayah_number}."
        )

    surah_info = arabic_entry.get("surah") or {}
    edition_info = urdu_entry.get("edition") or {}
    translator_name = str(
        edition_info.get("englishName") or edition_info.get("name") or urdu_edition
    ).strip()

    return {
        "surah_number": int(surah_info.get("number") or surah_number),
        "surah_name": str(surah_info.get("englishName") or "").strip(),
        "surah_name_arabic": str(surah_info.get("name") or "").strip(),
        "ayah_number": int(arabic_entry.get("numberInSurah") or ayah_number),
        "arabic_text": arabic_text,
        "translation": translation,
        "translator_name": translator_name,
        "source_api": f"{API_BASE_URL} ({arabic_edition}, {urdu_edition})",
    }


def _run_test() -> None:
    """Quick live test fetching Surah 2, Ayah 115."""
    result = get_ayah(2, 115)
    print(f"Surah      : {result['surah_name']} ({result['surah_name_arabic']})")
    print(f"Ayah       : {result['surah_number']}:{result['ayah_number']}")
    print(f"Arabic     : {result['arabic_text']}")
    print(f"Translation: {result['translation']}")
    print(f"Translator : {result['translator_name']}")
    print(f"Source API : {result['source_api']}")


if __name__ == "__main__":
    _run_test()
