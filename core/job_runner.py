"""Thread-safe background job runner with ThreadPoolExecutor, cancellation tokens, and ring-buffered logs."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import uuid


class BackgroundJobRunner:
    """Executes long-running tasks asynchronously with cancel tokens, progress, and notifications."""

    def __init__(self, max_workers=4, on_complete=None, audit_logger=None):
        self.executor = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="jarvis_job")
        self.on_complete = on_complete
        self.audit_logger = audit_logger
        self._lock = threading.Lock()
        self._jobs = {}
        self._order = []

    def submit(self, label, fn, *args, **kwargs):
        """Submit fn(cancel_event, log_line_fn, set_progress_fn, *args, **kwargs) to background pool."""
        job_id = uuid.uuid4().hex[:8]
        cancel_ev = threading.Event()
        job = {
            "id": job_id,
            "label": str(label or "Background Job")[:80],
            "status": "queued",  # queued | running | completed | failed | cancelled
            "progress": 0,
            "created_at": time.time(),
            "started_at": 0.0,
            "finished_at": 0.0,
            "result": None,
            "error": "",
            "cancel_event": cancel_ev,
            "logs": deque(maxlen=250),
            "future": None,
        }
        with self._lock:
            self._jobs[job_id] = job
            self._order.append(job_id)
            if len(self._order) > 60:
                old_id = self._order.pop(0)
                if self._jobs.get(old_id, {}).get("status") not in ("queued", "running"):
                    self._jobs.pop(old_id, None)

        def _append_log(line):
            with self._lock:
                job["logs"].append(f"[{time.strftime('%H:%M:%S')}] {str(line).rstrip()}")

        def _set_progress(pct):
            with self._lock:
                job["progress"] = max(0, min(100, int(pct)))

        def _worker():
            with self._lock:
                if cancel_ev.is_set():
                    job["status"] = "cancelled"
                    job["finished_at"] = time.time()
                    return
                job["status"] = "running"
                job["started_at"] = time.time()
            _append_log(f"Started: {job['label']}")
            try:
                res = fn(cancel_ev, _append_log, _set_progress, *args, **kwargs)
                with self._lock:
                    if cancel_ev.is_set():
                        job["status"] = "cancelled"
                    else:
                        job["status"] = "completed"
                        job["progress"] = 100
                        job["result"] = res
                    job["finished_at"] = time.time()
                _append_log(f"Finished ({job['status']}): {str(res)[:160]}")
            except Exception as exc:
                with self._lock:
                    job["status"] = "cancelled" if cancel_ev.is_set() else "failed"
                    job["error"] = str(exc)
                    job["finished_at"] = time.time()
                _append_log(f"Error: {exc}")
                if self.audit_logger:
                    self.audit_logger.log_event("background_job_failed", details={"job_id": job_id, "label": job["label"]}, error=str(exc))

            if self.audit_logger:
                self.audit_logger.log_event(
                    "background_job",
                    details={"job_id": job_id, "label": job["label"], "status": job["status"]},
                    latency_ms=(job["finished_at"] - job["started_at"]) * 1000 if job["started_at"] else 0.0,
                    error=job["error"],
                )
            if self.on_complete:
                try:
                    self.on_complete(self.get_job(job_id))
                except Exception:
                    pass

        job["future"] = self.executor.submit(_worker)
        return job_id

    def cancel(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False, "Job not found."
            if job["status"] not in ("queued", "running"):
                return False, f"Job is already {job['status']}."
            job["cancel_event"].set()
            fut = job.get("future")
            if fut and fut.cancel():
                job["status"] = "cancelled"
                job["finished_at"] = time.time()
            return True, f"Cancellation requested for '{job['label']}'."

    def get_job(self, job_id):
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return None
            return {
                "id": j["id"],
                "label": j["label"],
                "status": j["status"],
                "progress": j["progress"],
                "created_at": j["created_at"],
                "started_at": j["started_at"],
                "finished_at": j["finished_at"],
                "elapsed_s": round(((j["finished_at"] or time.time()) - j["started_at"]), 2) if j["started_at"] else None,
                "result": j["result"],
                "error": j["error"],
                "logs": list(j["logs"]),
            }

    def list_jobs(self, limit=25):
        with self._lock:
            ids = list(reversed(self._order[-max(1, int(limit)):]))
        return [self.get_job(jid) for jid in ids if jid in self._jobs]

    def active_hud_ops(self, limit=3):
        items = [j for j in self.list_jobs(limit=15) if j and j["status"] in ("queued", "running")]
        return [
            {
                "id": j["id"],
                "title": j["label"],
                "sub": f"Background job ({j['status']})",
                "status": "in_progress" if j["status"] == "running" else "pending",
                "state": "in_progress" if j["status"] == "running" else "pending",
                "right_label": "RUN" if j["status"] == "running" else "WAIT",
                "pct": j["progress"],
            }
            for j in items[:limit]
        ]

    def shutdown(self, wait=False):
        with self._lock:
            for j in self._jobs.values():
                if j["status"] in ("queued", "running"):
                    j["cancel_event"].set()
        self.executor.shutdown(wait=wait, cancel_futures=True)
