"""Local RAG (SQLite FTS5) over user documents, deduplicated semantic memory, and per-project Markdown notes."""
import difflib
import hashlib
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
import numpy as np

from core.privacy import is_sensitive_path

_STOP = {
    "a", "an", "the", "is", "are", "was", "were", "am", "be", "been", "to", "of", "in", "on", "at",
    "for", "and", "or", "but", "with", "about", "from", "what", "who", "when", "where", "why", "how",
    "my", "your", "me", "you", "i", "it", "this", "that", "do", "does", "did", "can", "could", "please",
    "tell", "find", "search", "show", "jarvis",
}
_SKIP_DIRS = {"__pycache__", ".git", ".vscode", "node_modules", ".venv", "venv", "project_vault", "security_alerts", ".jarvis_undo", ".jarvis_logs"}
_EXTS = {".txt", ".md", ".py", ".csv", ".json", ".pdf", ".docx"}

_PHONE_NORM_RE = re.compile(r"(?:\+?92|0)?[\s\-()]*?(3\d{2})[\s\-()]*?(\d{7})\b")
_GENERIC_PHONE_RE = re.compile(r"\b\d[\d\s\-]{6,16}\d\b")
_NON_ASCII_NOISE_RE = re.compile(r"[\u00fe\u00f0\u00e5\u00f8\u00e6\u00df]")


def _tokens(text):
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1 and w not in _STOP]


def normalize_fact_text(text):
    """Normalize phone numbers, entity labels, and whitespace for similarity comparison."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    s = _PHONE_NORM_RE.sub(lambda m: f"0{m.group(1)}{m.group(2)}", s)
    low = s.lower()
    low = re.sub(r"^(?:user'?s?\s+)?(?:phone\s*number|phone|number|name)\s*[:=-]\s*", "", low)
    low = re.sub(r"\bprefers\b", "prefer", low)
    low = re.sub(r"\bcommunication\b", "comm", low)
    low = re.sub(r"\s+", " ", low).strip(" .,;:")
    return low


def _fact_similarity(a, b):
    """Return combined normalized edit/cosine/entity similarity in [0.0, 1.0]."""
    na = normalize_fact_text(a)
    nb = normalize_fact_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    # Entity-specific phone match (e.g. "Ali number: 0324..." vs "0324..." vs "Phone: 0324...")
    pa = set(re.findall(r"03\d{9}", na))
    pb = set(re.findall(r"03\d{9}", nb))
    if pa and pb and (pa & pb):
        if len(na.split()) <= 4 or len(nb.split()) <= 4:
            return 0.96

    # Subsumption for very short entity facts ("Ali" vs "Name: Ali")
    ta = _tokens(na)
    tb = _tokens(nb)
    set_a, set_b = set(ta), set(tb)
    if set_a and set_b:
        if set_a == set_b:
            return 0.98
        inter = len(set_a & set_b)
        cosine = inter / math.sqrt(len(set_a) * len(set_b))
        seq = difflib.SequenceMatcher(None, na, nb).ratio()
        if (set_a < set_b or set_b < set_a) and min(len(set_a), len(set_b)) <= 2 and inter >= 1:
            if max(len(set_a), len(set_b)) <= 3:
                return 0.92
        return max(cosine * 0.65 + seq * 0.35, seq)
    return difflib.SequenceMatcher(None, na, nb).ratio()


def is_noisy_habit(cmd):
    """Detect garbled STT transcripts, foreign-script noise, or overly verbose phrases in habits."""
    raw = (cmd or "").strip()
    if len(raw) < 3 or len(raw) > 55:
        return True
    if _NON_ASCII_NOISE_RE.search(raw):
        return True
    non_ascii = sum(1 for ch in raw if ord(ch) > 127)
    if non_ascii > max(2, int(len(raw) * 0.2)):
        return True
    if len(raw.split()) > 8:
        return True
    if re.search(r"[?!].*[?!]", raw):
        return True
    return False


class SemanticMemory:
    """Dated, tagged, deduplicated memory entries with keyword + recency retrieval and editing."""

    def __init__(self, memory_dict, save_fn, similarity_threshold=0.82):
        self.mem = memory_dict
        self.save_fn = save_fn
        self.similarity_threshold = float(similarity_threshold)
        self.mem.setdefault("facts", [])
        self.mem.setdefault("habits", {})
        self.mem.setdefault("corrections", [])
        self.mem.setdefault("semantic", [])
        self._sync_from_facts()

    def _sync_from_facts(self):
        existing = [x.get("text", "").strip() for x in self.mem["semantic"]]
        changed = False
        for fact in self.mem.get("facts", []):
            txt = str(fact).strip()
            if not txt:
                continue
            if any(_fact_similarity(txt, ex) >= self.similarity_threshold for ex in existing):
                continue
            self.mem["semantic"].append({
                "text": txt,
                "kind": "fact",
                "tags": _tokens(txt)[:6],
                "ts": time.time(),
                "date": time.strftime("%Y-%m-%d"),
            })
            existing.append(txt)
            changed = True
        if changed:
            self.save_fn(self.mem)

    def _find_similar_index(self, text):
        items = self.mem.get("semantic", [])
        best_idx = None
        best_sim = 0.0
        for idx, item in enumerate(items):
            sim = _fact_similarity(text, item.get("text", ""))
            if sim >= self.similarity_threshold and sim > best_sim:
                best_sim = sim
                best_idx = idx
        return best_idx, best_sim

    def add(self, text, kind="fact", tags=None):
        clean = re.sub(r"\s+", " ", (text or "").strip())[:240]
        if not clean:
            return False
        items = self.mem.setdefault("semantic", [])
        match_idx, _ = self._find_similar_index(clean)
        if match_idx is not None:
            existing = items[match_idx]
            old_txt = existing.get("text", "")
            # Prefer the more descriptive / informative version when merging near-duplicates
            chosen = clean if len(normalize_fact_text(clean)) > len(normalize_fact_text(old_txt)) + 3 else old_txt
            existing["text"] = chosen
            existing["ts"] = time.time()
            existing["tags"] = list(dict.fromkeys(list(existing.get("tags") or []) + _tokens(chosen)))[:8]
            self._rebuild_facts_list()
            self.save_fn(self.mem)
            return False

        items.append({
            "text": clean,
            "kind": kind,
            "tags": list(tags) if tags else _tokens(clean)[:6],
            "ts": time.time(),
            "date": time.strftime("%Y-%m-%d"),
        })
        if len(items) > 250:
            self.mem["semantic"] = items[-250:]
        if kind == "fact":
            self._rebuild_facts_list()
        self.save_fn(self.mem)
        return True

    def _rebuild_facts_list(self):
        seen = []
        facts = []
        for it in self.mem.get("semantic", []):
            if it.get("kind", "fact") != "fact":
                continue
            txt = str(it.get("text", "")).strip()
            if not txt or any(_fact_similarity(txt, s) >= self.similarity_threshold for s in seen):
                continue
            seen.append(txt)
            facts.append(txt)
        self.mem["facts"] = facts

    def update_fact(self, old_index, new_text):
        """Edit an existing semantic/fact memory entry inline."""
        clean = re.sub(r"\s+", " ", (new_text or "").strip())[:240]
        if not clean:
            return False, "Fact text cannot be empty."
        sem = self.mem.get("semantic", [])
        if 0 <= old_index < len(sem):
            sem[old_index]["text"] = clean
            sem[old_index]["tags"] = _tokens(clean)[:6]
            sem[old_index]["ts"] = time.time()
            sem[old_index]["date"] = time.strftime("%Y-%m-%d")
            self._rebuild_facts_list()
            self.save_fn(self.mem)
            return True, "Fact updated."
        facts = self.mem.get("facts", [])
        if 0 <= old_index < len(facts):
            facts[old_index] = clean
            self.save_fn(self.mem)
            return True, "Fact updated."
        return False, "Fact index not found."

    def update_habit(self, old_key, new_key, count=None):
        habits = self.mem.setdefault("habits", {})
        if old_key not in habits:
            return False, "Habit not found."
        cnt = int(count) if count is not None else int(habits.get(old_key, 1))
        nk = re.sub(r"\s+", " ", (new_key or "").strip().lower())
        if not nk:
            return False, "Habit command cannot be empty."
        if nk != old_key:
            del habits[old_key]
        habits[nk] = max(1, cnt)
        self.save_fn(self.mem)
        return True, "Habit updated."

    def delete_habit(self, key):
        habits = self.mem.setdefault("habits", {})
        if key in habits:
            del habits[key]
            self.save_fn(self.mem)
            return True
        return False

    def update_correction(self, idx, wrong, right):
        corrs = self.mem.setdefault("corrections", [])
        if 0 <= idx < len(corrs):
            corrs[idx] = {"wrong": str(wrong).strip()[:200], "right": str(right).strip()[:200]}
            self.save_fn(self.mem)
            return True
        return False

    def delete_correction(self, idx):
        corrs = self.mem.setdefault("corrections", [])
        if 0 <= idx < len(corrs):
            corrs.pop(idx)
            self.save_fn(self.mem)
            return True
        return False

    def cleanup_duplicates(self, undo_mgr=None, memory_file_path=None):
        """Deduplicate facts/semantic entries and prune noisy STT habits safely after snapshot."""
        if undo_mgr and memory_file_path and os.path.isfile(memory_file_path):
            undo_mgr.record_state_snapshot([memory_file_path], label="Memory deduplication cleanup")

        before_sem = len(self.mem.get("semantic", []))
        before_facts = len(self.mem.get("facts", []))
        before_habits = len(self.mem.get("habits", {}))

        # Collect all candidate items from semantic + facts, keeping highest-info entry per cluster
        candidates = list(self.mem.get("semantic", []))
        for f in self.mem.get("facts", []):
            candidates.append({
                "text": str(f).strip(),
                "kind": "fact",
                "tags": _tokens(str(f))[:6],
                "ts": time.time(),
                "date": time.strftime("%Y-%m-%d"),
            })

        merged = []
        for cand in candidates:
            txt = re.sub(r"\s+", " ", str(cand.get("text", "")).strip())
            if not txt:
                continue
            hit_idx = None
            for idx, ex in enumerate(merged):
                if _fact_similarity(txt, ex["text"]) >= self.similarity_threshold:
                    hit_idx = idx
                    break
            if hit_idx is None:
                merged.append({
                    "text": txt[:240],
                    "kind": cand.get("kind", "fact"),
                    "tags": list(cand.get("tags") or _tokens(txt)[:6]),
                    "ts": float(cand.get("ts") or time.time()),
                    "date": str(cand.get("date") or time.strftime("%Y-%m-%d")),
                })
            else:
                ex = merged[hit_idx]
                if len(normalize_fact_text(txt)) > len(normalize_fact_text(ex["text"])) + 2:
                    ex["text"] = txt[:240]
                ex["ts"] = max(float(ex.get("ts") or 0), float(cand.get("ts") or 0))
                ex["tags"] = list(dict.fromkeys(list(ex.get("tags") or []) + _tokens(txt)))[:8]

        self.mem["semantic"] = merged[-250:]
        self._rebuild_facts_list()

        # Filter noisy STT fragments from habits
        clean_habits = {}
        for k, v in (self.mem.get("habits") or {}).items():
            if is_noisy_habit(k):
                continue
            nk = re.sub(r"\s+", " ", k.strip().lower())
            clean_habits[nk] = clean_habits.get(nk, 0) + int(v or 1)
        self.mem["habits"] = clean_habits
        self.save_fn(self.mem)

        return {
            "semantic_before": before_sem,
            "semantic_after": len(self.mem["semantic"]),
            "facts_before": before_facts,
            "facts_after": len(self.mem["facts"]),
            "habits_before": before_habits,
            "habits_after": len(self.mem["habits"]),
        }

    def retrieve(self, query, k=6):
        items = self.mem.get("semantic", [])
        if not items:
            return []
        q_toks = set(_tokens(query))
        now = time.time()
        scored = []
        for idx, item in enumerate(items):
            txt = item.get("text", "")
            t_toks = set(_tokens(txt)) | set(item.get("tags", []))
            overlap = len(q_toks & t_toks) if q_toks else 0
            age_days = max(0.0, (now - float(item.get("ts", now))) / 86400.0)
            recency = 1.0 / (1.0 + age_days * 0.15)
            score = overlap * 3.0 + recency + idx * 0.001
            scored.append((score, overlap, item))
        scored.sort(key=lambda x: x[0], reverse=True)
        picked = [it for _, ov, it in scored if ov > 0][:k]
        if len(picked) < min(k, len(items)):
            seen = {id(x) for x in picked}
            for _, _, it in scored:
                if id(it) not in seen:
                    picked.append(it)
                    seen.add(id(it))
                if len(picked) >= k:
                    break
        return picked

    def format_for_prompt(self, query, k=6):
        picked = self.retrieve(query, k=k)
        if not picked:
            return "nothing yet"
        return "; ".join(f"[{it.get('date', '')}] {it.get('text', '')}".strip() for it in picked)


class ProjectMemoryNotes:
    """Manages human-editable per-project Markdown memory notes (stack, conventions, goals)."""

    TEMPLATE = (
        "# Project Memory: {name}\n\n"
        "## Tech Stack\n- \n\n"
        "## Conventions & Rules\n- \n\n"
        "## Active Goals\n- \n"
    )

    def __init__(self, base_dir):
        self.notes_dir = os.path.join(os.path.abspath(base_dir), "project_notes")
        os.makedirs(self.notes_dir, exist_ok=True)

    @staticmethod
    def _slug(name):
        return re.sub(r"[^a-z0-9_-]+", "_", (name or "").strip().lower()).strip("_")[:48] or "default"

    def path_for(self, project_name):
        return os.path.join(self.notes_dir, f"{self._slug(project_name)}.md")

    def list_projects(self):
        if not os.path.isdir(self.notes_dir):
            return []
        return sorted(os.path.splitext(fn)[0] for fn in os.listdir(self.notes_dir) if fn.lower().endswith(".md"))

    def load(self, project_name):
        p = self.path_for(project_name)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                return f.read()
        return self.TEMPLATE.format(name=project_name or "Workspace")

    def save(self, project_name, markdown_text, undo_mgr=None):
        p = self.path_for(project_name)
        os.makedirs(self.notes_dir, exist_ok=True)
        if undo_mgr:
            undo_mgr.record_file_write(p, label=f"Update project note {self._slug(project_name)}")
        with open(p, "w", encoding="utf-8") as f:
            f.write((markdown_text or "").rstrip() + "\n")
        return p

    def summary_for_prompt(self, project_name, max_chars=900):
        p = self.path_for(project_name)
        if not os.path.isfile(p):
            return ""
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read(max_chars).strip()
        return txt


def _dense_embed(text, dim=128):
    """Compute a deterministic L2-normalized 128-D dense vector from word & char n-grams."""
    vec = np.zeros(dim, dtype="float32")
    clean = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not clean:
        return vec
    words = re.findall(r"[a-z0-9_]+", clean)
    grams = []
    for w in words:
        grams.append("w:" + w)
        if len(w) >= 3:
            for i in range(len(w) - 2):
                grams.append("c:" + w[i:i + 3])
    for i in range(len(words) - 1):
        grams.append("b:" + words[i] + "_" + words[i + 1])
    for g in grams:
        digest = hashlib.blake2b(g.encode("utf-8"), digest_size=4).digest()
        h = int.from_bytes(digest, "little")
        idx = h % dim
        sign = 1.0 if ((h >> 31) & 1) == 0 else -1.0
        vec[idx] += sign * (2.0 if g.startswith("w:") else 1.0)
    norm = float(np.linalg.norm(vec))
    return (vec / norm).astype("float32") if norm > 1e-8 else vec


class LocalRAG:
    """Hybrid local RAG (SQLite FTS5 BM25 + 128-D dense embeddings with RRF) for notes, PDFs, and code."""

    def __init__(self, db_path, folders, exclude_fn=None):
        self.db_path = db_path
        self.folders = [f for f in folders if f]
        self.exclude_fn = exclude_fn
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self):
        return closing(sqlite3.connect(self.db_path, check_same_thread=False))

    def _init_db(self):
        with self._lock, self._connect() as con:
            con.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL)")
            con.execute("CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY, path TEXT, idx INTEGER, text TEXT)")
            con.execute("CREATE TABLE IF NOT EXISTS chunks_vec (chunk_id INTEGER PRIMARY KEY, vec BLOB)")
            con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, content='chunks', content_rowid='id')")
            con.commit()

    @staticmethod
    def _read_text(path):
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pdf":
            from pypdf import PdfReader
            return "\n".join((pg.extract_text() or "") for pg in PdfReader(path).pages[:60])
        if ext == ".docx":
            import docx
            return "\n".join(p.text for p in docx.Document(path).paragraphs)
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(300000)

    @staticmethod
    def _chunk(text, size=700, overlap=120):
        clean = re.sub(r"\s+", " ", (text or "")).strip()
        if not clean:
            return []
        out, i = [], 0
        while i < len(clean) and len(out) < 120:
            out.append(clean[i:i + size])
            if i + size >= len(clean):
                break
            i += size - overlap
        return out

    def _iter_files(self):
        seen = set()
        for root_dir in self.folders:
            if not os.path.isdir(root_dir):
                continue
            for dirpath, dirnames, filenames in os.walk(root_dir):
                dirnames[:] = [
                    d for d in dirnames
                    if d.lower() not in _SKIP_DIRS
                    and not d.startswith(".")
                    and not is_sensitive_path(os.path.join(dirpath, d))
                    and not (self.exclude_fn and self.exclude_fn(os.path.join(dirpath, d)))
                ]
                for fn in filenames:
                    ext = os.path.splitext(fn)[1].lower()
                    if ext not in _EXTS:
                        continue
                    full = os.path.abspath(os.path.join(dirpath, fn))
                    if full in seen or is_sensitive_path(full) or (self.exclude_fn and self.exclude_fn(full)):
                        continue
                    seen.add(full)
                    try:
                        if os.path.getsize(full) <= 4_000_000:
                            yield full
                    except OSError:
                        continue

    def sync(self):
        """Incrementally index new/updated files and prune deleted ones."""
        disk_files = {}
        for p in self._iter_files():
            try:
                disk_files[p] = os.path.getmtime(p)
            except OSError:
                pass
        with self._lock, self._connect() as con:
            known = dict(con.execute("SELECT path, mtime FROM files").fetchall())
            removed = [p for p in known if p not in disk_files]
            for p in removed:
                rows = con.execute("SELECT id, text FROM chunks WHERE path=?", (p,)).fetchall()
                for rid, rtxt in rows:
                    con.execute("INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES('delete', ?, ?)", (rid, rtxt))
                    con.execute("DELETE FROM chunks_vec WHERE chunk_id=?", (rid,))
                con.execute("DELETE FROM chunks WHERE path=?", (p,))
                con.execute("DELETE FROM files WHERE path=?", (p,))
            updated = 0
            for p, mtime in disk_files.items():
                if known.get(p) == mtime:
                    continue
                try:
                    raw = self._read_text(p)
                except Exception:
                    continue
                chunks = self._chunk(raw)
                old_rows = con.execute("SELECT id, text FROM chunks WHERE path=?", (p,)).fetchall()
                for rid, rtxt in old_rows:
                    con.execute("INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES('delete', ?, ?)", (rid, rtxt))
                    con.execute("DELETE FROM chunks_vec WHERE chunk_id=?", (rid,))
                con.execute("DELETE FROM chunks WHERE path=?", (p,))
                for idx, ch in enumerate(chunks):
                    cur = con.execute("INSERT INTO chunks(path, idx, text) VALUES (?, ?, ?)", (p, idx, ch))
                    con.execute("INSERT INTO chunks_fts(rowid, text) VALUES (?, ?)", (cur.lastrowid, ch))
                    con.execute("INSERT OR REPLACE INTO chunks_vec(chunk_id, vec) VALUES (?, ?)", (cur.lastrowid, _dense_embed(ch).tobytes()))
                con.execute("INSERT OR REPLACE INTO files(path, mtime) VALUES (?, ?)", (p, mtime))
                updated += 1
            # Backfill vectors for any pre-existing chunks lacking chunks_vec entries
            missing = con.execute(
                "SELECT c.id, c.text FROM chunks c LEFT JOIN chunks_vec v ON v.chunk_id = c.id WHERE v.chunk_id IS NULL LIMIT 500"
            ).fetchall()
            for cid, ctxt in missing:
                con.execute("INSERT OR REPLACE INTO chunks_vec(chunk_id, vec) VALUES (?, ?)", (cid, _dense_embed(ctxt).tobytes()))
            con.commit()
            total_files = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        return {"files": total_files, "updated": updated, "removed": len(removed)}

    def hybrid_search(self, query, k=4):
        """Combine FTS5 BM25 and dense cosine similarity via Reciprocal Rank Fusion (RRF)."""
        toks = _tokens(query)
        q_vec = _dense_embed(query)
        with self._lock, self._connect() as con:
            bm25_rows = []
            if toks:
                fts_q = " OR ".join(toks[:10])
                try:
                    bm25_rows = con.execute(
                        "SELECT c.id, c.path, c.text, bm25(chunks_fts) AS score "
                        "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
                        "WHERE chunks_fts MATCH ? ORDER BY score LIMIT ?",
                        (fts_q, max(k * 4, 16)),
                    ).fetchall()
                except Exception:
                    bm25_rows = []

            vec_rows = con.execute(
                "SELECT c.id, c.path, c.text, v.vec FROM chunks_vec v JOIN chunks c ON c.id = v.chunk_id"
            ).fetchall()

            chunk_map = {}
            bm25_ranks = {}
            for rank, (cid, p, txt, _sc) in enumerate(bm25_rows):
                chunk_map[cid] = (p, txt)
                bm25_ranks[cid] = rank + 1

            dense_scored = []
            if float(np.linalg.norm(q_vec)) > 1e-8:
                for cid, p, txt, blob in vec_rows:
                    if not blob:
                        continue
                    v = np.frombuffer(blob, dtype="float32")
                    if v.shape != q_vec.shape:
                        continue
                    sim = float(np.dot(q_vec, v))
                    if sim > 0.14:
                        chunk_map[cid] = (p, txt)
                        dense_scored.append((sim, cid))
            dense_scored.sort(key=lambda x: x[0], reverse=True)
            dense_ranks = {cid: rank + 1 for rank, (_, cid) in enumerate(dense_scored[:max(k * 4, 20)])}

            fused = []
            for cid in set(bm25_ranks.keys()) | set(dense_ranks.keys()):
                p, txt = chunk_map[cid]
                if is_sensitive_path(p) or (self.exclude_fn and self.exclude_fn(p)):
                    continue
                rrf = 0.0
                if cid in bm25_ranks:
                    rrf += 1.0 / (60.0 + bm25_ranks[cid])
                if cid in dense_ranks:
                    rrf += 1.0 / (60.0 + dense_ranks[cid])
                fused.append((rrf, p, txt))

            if not fused and query.strip():
                like = "%" + query.strip()[:60] + "%"
                fb_rows = con.execute("SELECT path, text FROM chunks WHERE text LIKE ? LIMIT ?", (like, k)).fetchall()
                fused = [(0.01, p, txt) for p, txt in fb_rows if not is_sensitive_path(p) and not (self.exclude_fn and self.exclude_fn(p))]

        fused.sort(key=lambda x: x[0], reverse=True)
        return [
            {"path": p, "name": os.path.basename(p), "snippet": txt, "score": float(sc), "mode": "hybrid_rrf"}
            for sc, p, txt in fused[:k]
        ]

    def search(self, query, k=4):
        return self.hybrid_search(query, k=k)
