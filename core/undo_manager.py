"""Transactional Undo & Rollback engine using content-addressed SHA-256 backups and JSON journal."""
import hashlib
import json
import os
import shutil
import threading
import time
import uuid


class UndoManager:
    """Persistent content-addressed snapshot stack for files, batch moves, and state wipes."""

    def __init__(self, base_dir, max_entries=200, audit_fn=None):
        self.base_dir = os.path.abspath(base_dir)
        self.undo_dir = os.path.join(self.base_dir, ".jarvis_undo")
        self.blobs_dir = os.path.join(self.undo_dir, "blobs")
        self.journal_path = os.path.join(self.undo_dir, "journal.json")
        self.max_entries = max(20, int(max_entries))
        self.audit_fn = audit_fn
        self._lock = threading.Lock()
        os.makedirs(self.blobs_dir, exist_ok=True)
        if not os.path.isfile(self.journal_path):
            self._save_journal([])

    def _load_journal(self):
        try:
            with open(self.journal_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_journal(self, entries):
        os.makedirs(self.undo_dir, exist_ok=True)
        tmp = self.journal_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries[-self.max_entries:], f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.journal_path)

    def _store_blob(self, data_bytes):
        digest = hashlib.sha256(data_bytes).hexdigest()
        bpath = os.path.join(self.blobs_dir, digest)
        if not os.path.isfile(bpath):
            tmp = bpath + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data_bytes)
            os.replace(tmp, bpath)
        return digest

    def _read_blob(self, digest):
        bpath = os.path.join(self.blobs_dir, str(digest or ""))
        if not digest or not os.path.isfile(bpath):
            return None
        with open(bpath, "rb") as f:
            return f.read()

    def _append_entry(self, kind, label, payload):
        entry = {
            "id": uuid.uuid4().hex[:10],
            "ts": time.time(),
            "iso_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kind": kind,
            "label": str(label or kind),
            "undone": False,
            "undone_at": 0.0,
            "payload": payload,
        }
        with self._lock:
            entries = self._load_journal()
            entries.append(entry)
            self._save_journal(entries)
        if self.audit_fn:
            try:
                self.audit_fn("undo_recorded", {"id": entry["id"], "kind": kind, "label": entry["label"]})
            except Exception:
                pass
        return entry

    def record_file_write(self, file_path, label=None):
        """Snapshot existing file bytes (or absence) before creating/overwriting file_path."""
        ap = os.path.abspath(file_path)
        existed = os.path.isfile(ap)
        digest = ""
        if existed:
            with open(ap, "rb") as f:
                digest = self._store_blob(f.read())
        return self._append_entry(
            "file_write",
            label or f"{'Overwrite' if existed else 'Create'} {os.path.basename(ap)}",
            {"path": ap, "existed": existed, "sha256": digest},
        )

    def record_batch_moves(self, moves, created_dirs=None, label="Organize folder"):
        """Record a batch of file moves [{'src': ..., 'dest': ...}] for atomic reversal."""
        clean_moves = [
            {"src": os.path.abspath(m["src"]), "dest": os.path.abspath(m["dest"])}
            for m in (moves or [])
            if m.get("src") and m.get("dest")
        ]
        if not clean_moves:
            return None
        clean_dirs = [os.path.abspath(d) for d in (created_dirs or []) if d]
        return self._append_entry(
            "batch_moves",
            label,
            {"moves": clean_moves, "created_dirs": clean_dirs},
        )

    def record_state_snapshot(self, file_paths, label="State snapshot"):
        """Snapshot one or more state JSON files before a bulk wipe or modification."""
        snapshots = []
        for p in (file_paths or []):
            ap = os.path.abspath(p)
            existed = os.path.isfile(ap)
            digest = ""
            if existed:
                with open(ap, "rb") as f:
                    digest = self._store_blob(f.read())
            snapshots.append({"path": ap, "existed": existed, "sha256": digest})
        if not snapshots:
            return None
        return self._append_entry("state_snapshot", label, {"files": snapshots})

    def list_entries(self, limit=25, include_undone=False):
        with self._lock:
            entries = self._load_journal()
        if not include_undone:
            entries = [e for e in entries if not e.get("undone")]
        return [dict(e) for e in reversed(entries[-max(1, int(limit)):])]

    def undo_last(self, entry_id=None):
        """Roll back the latest pending operation (or specified entry_id).

        Returns dict: {ok, message, entry_id, kind, restored_paths}.
        """
        with self._lock:
            entries = self._load_journal()
            target_idx = None
            for idx in range(len(entries) - 1, -1, -1):
                ent = entries[idx]
                if ent.get("undone"):
                    continue
                if entry_id is None or ent.get("id") == entry_id:
                    target_idx = idx
                    break
            if target_idx is None:
                return {"ok": False, "message": "No reversible JARVIS action found to undo.", "entry_id": "", "kind": "", "restored_paths": []}
            target = dict(entries[target_idx])

        ok, msg, restored = self._execute_rollback(target)
        if ok:
            with self._lock:
                entries = self._load_journal()
                for ent in entries:
                    if ent.get("id") == target["id"]:
                        ent["undone"] = True
                        ent["undone_at"] = time.time()
                        break
                self._save_journal(entries)
            if self.audit_fn:
                try:
                    self.audit_fn("undo_executed", {"id": target["id"], "kind": target["kind"], "paths": restored})
                except Exception:
                    pass
        return {
            "ok": ok,
            "message": msg,
            "entry_id": target["id"],
            "kind": target["kind"],
            "restored_paths": restored,
        }

    def _execute_rollback(self, entry):
        kind = entry.get("kind")
        payload = entry.get("payload") or {}

        if kind == "file_write":
            path = payload.get("path", "")
            if not path:
                return False, "Missing file path in undo journal.", []
            if payload.get("existed"):
                blob = self._read_blob(payload.get("sha256"))
                if blob is None:
                    return False, f"Backup snapshot missing for {os.path.basename(path)}.", []
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".undo.tmp"
                with open(tmp, "wb") as f:
                    f.write(blob)
                os.replace(tmp, path)
                return True, f"Restored previous version of {os.path.basename(path)}.", [path]
            if os.path.isfile(path):
                os.remove(path)
                return True, f"Removed newly created file {os.path.basename(path)}.", [path]
            return True, f"File {os.path.basename(path)} was already absent.", [path]

        if kind == "batch_moves":
            moves = list(payload.get("moves") or [])
            completed = []
            try:
                for mv in reversed(moves):
                    src, dest = mv["src"], mv["dest"]
                    if os.path.isfile(dest):
                        os.makedirs(os.path.dirname(src), exist_ok=True)
                        restore_target = src
                        if os.path.exists(restore_target):
                            stem, ext = os.path.splitext(src)
                            restore_target = f"{stem}_restored_{int(time.time())}{ext}"
                        shutil.move(dest, restore_target)
                        completed.append((restore_target, dest))
                for d in payload.get("created_dirs") or []:
                    if os.path.isdir(d) and not os.listdir(d):
                        os.rmdir(d)
                restored_paths = [c[0] for c in completed]
                return True, f"Rolled back {len(completed)} moved file(s).", restored_paths
            except Exception as e:
                # Best-effort roll-forward if partial rollback failed midway
                for restored_p, orig_dest in reversed(completed):
                    if os.path.isfile(restored_p) and not os.path.exists(orig_dest):
                        try:
                            shutil.move(restored_p, orig_dest)
                        except OSError:
                            pass
                return False, f"Rollback failed: {e}", []

        if kind == "state_snapshot":
            files = list(payload.get("files") or [])
            restored = []
            for item in files:
                path = item.get("path", "")
                if not path:
                    continue
                if item.get("existed"):
                    blob = self._read_blob(item.get("sha256"))
                    if blob is None:
                        return False, f"Snapshot missing for {os.path.basename(path)}.", restored
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    tmp = path + ".undo.tmp"
                    with open(tmp, "wb") as f:
                        f.write(blob)
                    os.replace(tmp, path)
                    restored.append(path)
                elif os.path.isfile(path):
                    os.remove(path)
                    restored.append(path)
            return True, f"Restored {len(restored)} state file(s) ({entry.get('label', 'snapshot')}).", restored

        return False, f"Unsupported undo entry kind: {kind}", []
