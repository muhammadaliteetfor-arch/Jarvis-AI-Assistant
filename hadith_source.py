"""Trusted Hadith & Scholars' Opinions (Fatwa) source module for JARVIS.

Approved Hadith Source:
    fawazahmed0/hadith-api (via jsDelivr CDN, free, no API key)
    Covers Sahih al-Bukhari, Sahih Muslim, Sunan Abi Dawud, Jami' at-Tirmidhi,
    Sunan an-Nasa'i, Sunan Ibn Majah, and Muwatta Malik with Arabic text,
    English/Urdu translations, book/section info, hadith number, and grades.

Approved Fatwa / Scholars' Institutions (search only — verbatim quote + link):
    - Darul Ifta Deoband        (darulifta-deoband.com)
    - Jamia Binori Town         (banuri.edu.pk)
    - IslamQA.org               (islamqa.org)
    - IslamQA.info              (islamqa.info)
    - Dar al-Ifta Egypt         (dar-alifta.org)

Important:
    This module NEVER generates, edits, or paraphrases hadith or fatwa text.
    Only verbatim text returned by these approved sources is returned.
    If nothing is found, it explicitly reports that nothing was found.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

HADITH_API_BASE = "https://cdn.jsdelivr.net/gh/fawazahmed0/hadith-api@1/editions"
SUNNAH_API_BASE = "https://api.sunnah.com/v1"
SUNNAH_WEB_BASE = "https://sunnah.com"
DEFAULT_TIMEOUT_S = 15

# Canonical collection keys supported by fawazahmed0/hadith-api.
COLLECTIONS: Dict[str, str] = {
    "bukhari": "Sahih al-Bukhari",
    "muslim": "Sahih Muslim",
    "abudawud": "Sunan Abi Dawud",
    "tirmidhi": "Jami' at-Tirmidhi",
    "nasai": "Sunan an-Nasa'i",
    "ibnmajah": "Sunan Ibn Majah",
    "malik": "Muwatta Malik",
}

# Mapping from our collection key to sunnah.com URL & API slug.
SUNNAH_COLLECTION_SLUGS: Dict[str, str] = {
    "bukhari": "bukhari",
    "muslim": "muslim",
    "abudawud": "abudawud",
    "tirmidhi": "tirmidhi",
    "nasai": "nasai",
    "ibnmajah": "ibnmajah",
    "malik": "malik",
}

# Collections graded Sahih by scholarly consensus.
_CONSENSUS_SAHIH = frozenset({"bukhari", "muslim"})

# Arabic diacritics/tatweel stripped ONLY for comparison — returned text is always verbatim.
_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Approved recognized fatwa institutions (domain -> display name).
APPROVED_FATWA_SOURCES: Dict[str, str] = {
    "darulifta-deoband.com": "Darul Ifta Deoband",
    "banuri.edu.pk": "Jamia Binori Town (Darul Ifta)",
    "islamqa.org": "IslamQA.org",
    "islamqa.info": "IslamQA.info",
    "dar-alifta.org": "Dar al-Ifta Egypt",
}

SUPPORTED_TRANSLATION_LANGS = ("eng", "urd")


class HadithSourceError(RuntimeError):
    """Raised when a hadith cannot be fetched or validated from the approved API."""


def _fetch_edition_hadith(
    edition: str,
    hadith_number: int,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> Dict[str, Any]:
    url = f"{HADITH_API_BASE}/{edition}/{hadith_number}.json"
    try:
        resp = requests.get(url, timeout=timeout_s)
    except requests.RequestException as exc:
        raise HadithSourceError(f"Network error contacting hadith API: {exc}") from exc

    if resp.status_code == 404:
        raise HadithSourceError(
            f"Hadith not found for edition '{edition}', number {hadith_number}."
        )
    if resp.status_code != 200:
        raise HadithSourceError(
            f"Hadith API returned HTTP {resp.status_code} for {edition}/{hadith_number}."
        )
    try:
        return resp.json()
    except ValueError as exc:
        raise HadithSourceError("Hadith API returned invalid JSON.") from exc


def _extract_book_name(metadata: Dict[str, Any], hadith_entry: Dict[str, Any]) -> str:
    sections = metadata.get("section") or {}
    ref = hadith_entry.get("reference") or {}
    book_num = ref.get("book")
    if book_num is not None and str(book_num) in sections:
        return f"Book {book_num}: {sections[str(book_num)]}"
    if sections:
        first_key = next(iter(sections))
        return f"Book {first_key}: {sections[first_key]}"
    if book_num is not None:
        return f"Book {book_num}"
    return "Unknown book"


def _extract_grading(collection: str, hadith_entry: Dict[str, Any]) -> str:
    grades = hadith_entry.get("grades") or []
    if isinstance(grades, list) and grades:
        formatted = []
        for g in grades:
            if not isinstance(g, dict):
                continue
            name = str(g.get("name") or "").strip()
            grade = str(g.get("grade") or "").strip()
            if grade:
                formatted.append(f"{grade} ({name})" if name else grade)
        if formatted:
            return "; ".join(formatted)
    if collection in _CONSENSUS_SAHIH:
        return "Sahih (agreed upon collection)"
    return "grading not available"


def build_sunnah_url(collection: str, hadith_number: Any) -> str:
    """Build a direct 1-click sunnah.com URL for manual verification (no scraping)."""
    slug = SUNNAH_COLLECTION_SLUGS.get((collection or "").strip().lower(), "")
    num = str(hadith_number).strip()
    if not slug or not num:
        return ""
    return f"{SUNNAH_WEB_BASE}/{slug}:{num}"


def _normalize_arabic_for_compare(text: str) -> str:
    cleaned = _HTML_TAG_RE.sub("", text or "")
    cleaned = _ARABIC_DIACRITICS_RE.sub("", cleaned)
    cleaned = cleaned.replace("ٱ", "ا").replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    cleaned = re.sub(r"[^\u0621-\u064A0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_grading(text: str) -> str:
    val = re.sub(r"\s+", " ", (text or "").strip()).lower()
    if not val or val in ("grading not available", "not graded in dataset", "unknown"):
        return ""
    return val


def verify_with_sunnah(
    hadith_record: Dict[str, Any],
    api_key: Optional[str] = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> Dict[str, Any]:
    """Cross-verify a hadith record against the official sunnah.com v1 API.

    Never scrapes sunnah.com. If `SUNNAH_API_KEY` is not set, returns a manual
    verification URL with `status='pending_api_key'`. When an API key is set,
    compares collection name, hadith number, Arabic text, and grading—marking
    the result `'not verified'` and listing every mismatch if anything differs.
    """
    col = str(hadith_record.get("collection_key") or "").strip().lower()
    hadith_num = hadith_record.get("hadith_number")
    sunnah_url = build_sunnah_url(col, hadith_num)
    key = (api_key if api_key is not None else os.getenv("SUNNAH_API_KEY", "")).strip()

    if not key:
        return {
            "verified": False,
            "status": "pending_api_key",
            "sunnah_url": sunnah_url,
            "sunnah_grading": "grading not available",
            "mismatches": [],
            "message": (
                "SUNNAH_API_KEY is not configured. Use the direct sunnah.com link "
                "for manual one-click verification."
            ),
        }

    slug = SUNNAH_COLLECTION_SLUGS.get(col)
    if not slug:
        return {
            "verified": False,
            "status": "not verified",
            "sunnah_url": sunnah_url,
            "sunnah_grading": "grading not available",
            "mismatches": [f"Collection '{col}' has no sunnah.com API slug mapping."],
            "message": "Could not cross-verify collection against sunnah.com.",
        }

    api_url = f"{SUNNAH_API_BASE}/collections/{slug}/hadiths/{hadith_num}"
    try:
        resp = requests.get(
            api_url,
            headers={"X-API-Key": key, "Accept": "application/json"},
            timeout=timeout_s,
        )
    except requests.RequestException as exc:
        return {
            "verified": False,
            "status": "not verified",
            "sunnah_url": sunnah_url,
            "sunnah_grading": "grading not available",
            "mismatches": [f"sunnah.com API request failed: {exc}"],
            "message": "Cross-verification failed due to a network error.",
        }

    if resp.status_code != 200:
        return {
            "verified": False,
            "status": "not verified",
            "sunnah_url": sunnah_url,
            "sunnah_grading": "grading not available",
            "mismatches": [f"sunnah.com API returned HTTP {resp.status_code}."],
            "message": "Cross-verification could not complete.",
        }

    try:
        payload = resp.json()
    except ValueError:
        return {
            "verified": False,
            "status": "not verified",
            "sunnah_url": sunnah_url,
            "sunnah_grading": "grading not available",
            "mismatches": ["sunnah.com API returned invalid JSON."],
            "message": "Cross-verification could not complete.",
        }

    mismatches: List[str] = []

    # 1. Collection check
    s_collection = str(payload.get("collection") or "").strip().lower()
    if s_collection and s_collection != slug:
        mismatches.append(f"collection mismatch: main='{col}', sunnah='{s_collection}'")

    # 2. Hadith number check
    s_num = str(payload.get("hadithNumber") or "").strip()
    if s_num and s_num != str(hadith_num).strip():
        mismatches.append(f"hadith number mismatch: main='{hadith_num}', sunnah='{s_num}'")

    # 3. Extract Arabic text & grading from sunnah.com response
    hadith_blocks = payload.get("hadith") or []
    s_arabic = ""
    s_grading_parts: List[str] = []
    for block in hadith_blocks:
        if not isinstance(block, dict):
            continue
        lang = str(block.get("lang") or "").lower()
        if lang == "ar" and not s_arabic:
            s_arabic = str(block.get("body") or "").strip()
        for g in block.get("grades") or []:
            if isinstance(g, dict) and g.get("grade"):
                graded_by = str(g.get("graded_by") or "").strip()
                grade_txt = str(g.get("grade") or "").strip()
                s_grading_parts.append(f"{grade_txt} ({graded_by})" if graded_by else grade_txt)

    sunnah_grading = "; ".join(s_grading_parts) if s_grading_parts else "grading not available"
    main_arabic = str(hadith_record.get("arabic_text") or "").strip()
    if not s_arabic:
        mismatches.append("Arabic text missing in sunnah.com API response.")
    elif _normalize_arabic_for_compare(main_arabic) != _normalize_arabic_for_compare(s_arabic):
        mismatches.append("Arabic text mismatch between main source and sunnah.com.")

    # 4. Grading check (never guess if missing in either source)
    main_grading_raw = str(hadith_record.get("grading") or "").strip()
    main_g_norm = _normalize_grading(main_grading_raw)
    sunnah_g_norm = _normalize_grading(sunnah_grading)
    if main_g_norm and sunnah_g_norm:
        if main_g_norm not in sunnah_g_norm and sunnah_g_norm not in main_g_norm:
            mismatches.append(
                f"grading mismatch: main='{main_grading_raw}', sunnah='{sunnah_grading}'"
            )

    verified = len(mismatches) == 0
    return {
        "verified": verified,
        "status": "verified" if verified else "not verified",
        "sunnah_url": sunnah_url,
        "sunnah_collection": s_collection or slug,
        "sunnah_hadith_number": s_num or str(hadith_num),
        "sunnah_arabic_text": _HTML_TAG_RE.sub("", s_arabic).strip() if s_arabic else "",
        "sunnah_grading": sunnah_grading,
        "main_grading": main_grading_raw or "grading not available",
        "mismatches": mismatches,
        "message": (
            "Verified against official sunnah.com API."
            if verified
            else f"NOT VERIFIED — {len(mismatches)} mismatch(es) found."
        ),
    }


def get_hadith(
    collection: str,
    hadith_number: int,
    lang: str = "eng",
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> Dict[str, Any]:
    """Fetch a single hadith verbatim with Arabic text, translation, book, number, and grading.

    Args:
        collection: One of bukhari, muslim, abudawud, tirmidhi, nasai, ibnmajah, malik.
        hadith_number: Positive integer hadith number in the collection.
        lang: Translation language code ('eng' for English, 'urd' for Urdu).
        timeout_s: HTTP request timeout in seconds.
    """
    col = (collection or "").strip().lower()
    if col not in COLLECTIONS:
        valid = ", ".join(sorted(COLLECTIONS.keys()))
        raise ValueError(f"Unsupported collection '{collection}'. Choose from: {valid}.")
    if not isinstance(hadith_number, int) or isinstance(hadith_number, bool) or hadith_number < 1:
        raise ValueError(f"hadith_number must be a positive integer (got {hadith_number}).")
    tr_lang = (lang or "eng").strip().lower()
    if tr_lang not in SUPPORTED_TRANSLATION_LANGS:
        raise ValueError(
            f"Unsupported language '{lang}'. Choose from: {SUPPORTED_TRANSLATION_LANGS}."
        )

    ara_data = _fetch_edition_hadith(f"ara-{col}", hadith_number, timeout_s=timeout_s)
    tr_data = _fetch_edition_hadith(f"{tr_lang}-{col}", hadith_number, timeout_s=timeout_s)

    ara_items = ara_data.get("hadiths") or []
    tr_items = tr_data.get("hadiths") or []
    if not ara_items or not tr_items:
        raise HadithSourceError(
            f"Nothing found for {COLLECTIONS[col]} #{hadith_number}."
        )

    ara_entry = ara_items[0]
    tr_entry = tr_items[0]
    arabic_text = str(ara_entry.get("text") or "").strip()
    translation = str(tr_entry.get("text") or "").strip()
    if not arabic_text or not translation:
        raise HadithSourceError(
            f"Incomplete hadith text returned for {COLLECTIONS[col]} #{hadith_number}."
        )

    tr_meta = tr_data.get("metadata") or {}
    book = _extract_book_name(tr_meta, tr_entry)
    ref = tr_entry.get("reference") or {}
    grading = _extract_grading(col, tr_entry)

    record: Dict[str, Any] = {
        "collection": COLLECTIONS[col],
        "collection_key": col,
        "book": book,
        "hadith_number": tr_entry.get("hadithnumber", hadith_number),
        "arabic_number": ara_entry.get("arabicnumber"),
        "reference": ref,
        "arabic_text": arabic_text,
        "translation": translation,
        "language": tr_lang,
        "grading": grading,
        "source_api": f"{HADITH_API_BASE}/{tr_lang}-{col}/{hadith_number}.json",
        "sunnah_url": build_sunnah_url(col, tr_entry.get("hadithnumber", hadith_number)),
    }
    record["sunnah_verification"] = verify_with_sunnah(record, timeout_s=timeout_s)
    return record


def _match_approved_source(url: str, allowed_domains: Sequence[str]) -> Optional[str]:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return None
    for domain in allowed_domains:
        d = domain.lower()
        if host == d or host.endswith("." + d):
            return APPROVED_FATWA_SOURCES.get(d, domain)
    return None


def search_scholars(
    query: str,
    sources: Optional[Sequence[str]] = None,
    max_results: int = 5,
) -> Dict[str, Any]:
    """Search recognized fatwa institutions for verbatim scholarly quotes and links.

    Never writes or paraphrases a ruling. If nothing is found from the approved
    institutions, returns `found=False` with a clear message.
    """
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("Search query cannot be empty.")

    allowed = [
        s.strip().lower()
        for s in (sources if sources is not None else list(APPROVED_FATWA_SOURCES.keys()))
        if s.strip().lower() in APPROVED_FATWA_SOURCES
    ]
    if not allowed:
        raise ValueError(
            f"No valid approved sources selected. Choose from: {list(APPROVED_FATWA_SOURCES.keys())}"
        )

    try:
        from ddgs import DDGS
    except ImportError as exc:
        raise HadithSourceError(
            "Missing 'ddgs' dependency for scholar source search. Install with: pip install ddgs"
        ) from exc

    verified: List[Dict[str, str]] = []
    seen_urls = set()
    try:
        with DDGS() as ddgs:
            for domain in allowed:
                if len(verified) >= max_results:
                    break
                try:
                    batch = list(ddgs.text(f"site:{domain} {clean_query}", max_results=3))
                except Exception:
                    continue
                for item in batch:
                    link = str(item.get("href") or item.get("url") or "").strip()
                    if not link or link in seen_urls:
                        continue
                    institution = _match_approved_source(link, allowed)
                    if not institution:
                        continue
                    quote = str(item.get("body") or "").strip()
                    title = str(item.get("title") or "").strip()
                    if not quote:
                        continue
                    seen_urls.add(link)
                    verified.append({
                        "institution": institution,
                        "title": title,
                        "quote": quote,
                        "url": link,
                    })
                    if len(verified) >= max_results:
                        break
    except Exception as exc:
        return {
            "found": False,
            "query": clean_query,
            "results": [],
            "message": f"Search failed while querying approved scholar sources: {exc}",
        }

    if not verified:
        return {
            "found": False,
            "query": clean_query,
            "results": [],
            "message": "No verified ruling found from the approved scholar sources.",
        }

    return {
        "found": True,
        "query": clean_query,
        "results": verified,
        "message": f"Found {len(verified)} verbatim reference(s) from approved sources.",
    }


def _run_test() -> None:
    """Quick live verification fetching Sahih al-Bukhari #1 and searching a fatwa topic."""
    h = get_hadith("bukhari", 1, lang="eng")
    print(f"Collection : {h['collection']}")
    print(f"Book       : {h['book']}")
    print(f"Hadith #   : {h['hadith_number']}")
    print(f"Grading    : {h['grading']}")
    print(f"Arabic     : {h['arabic_text'][:120]}...")
    print(f"Translation: {h['translation'][:180]}...")
    print()
    res = search_scholars("fasting while travelling", max_results=3)
    print(f"Fatwa Found: {res['found']} — {res['message']}")
    for r in res["results"]:
        print(f"  - [{r['institution']}] {r['title']} -> {r['url']}")


if __name__ == "__main__":
    _run_test()
