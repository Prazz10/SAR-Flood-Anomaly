"""
Background job runner and in-memory progress/log store for long-running SAR tasks.
"""

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class JobState:
    job_id: str
    kind: str
    region: str
    status: str = "queued"  # queued | running | completed | failed
    progress: float = 0.0
    stage: str = "Queued"
    logs: List[str] = field(default_factory=list)
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "region": self.region,
            "status": self.status,
            "progress": round(float(self.progress), 4),
            "stage": self.stage,
            "logs": list(self.logs),
            "result": self.result,
            "error": self.error,
            "elapsed_s": round(time.time() - self.created_at, 2),
        }


class JobManager:
    def __init__(self, max_workers: int = 2):
        self._lock = threading.Lock()
        self._jobs: Dict[str, JobState] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers)

    def submit(self, job_kind: str, job_region: str, job_fn: Callable, *args, **kwargs) -> str:
        job_id = uuid.uuid4().hex[:12]
        job = JobState(job_id=job_id, kind=job_kind, region=job_region)
        with self._lock:
            self._jobs[job_id] = job

        def log_cb(msg: str):
            ts = time.strftime("%H:%M:%S")
            with self._lock:
                job.logs.append(f"[{ts}] {msg}")
                job.updated_at = time.time()

        def progress_cb(pct: float, stage: Optional[str] = None):
            with self._lock:
                job.progress = max(0.0, min(1.0, float(pct)))
                if stage is not None:
                    job.stage = stage
                job.updated_at = time.time()

        def _runner():
            with self._lock:
                job.status = "running"
                job.stage = "Starting"
                job.updated_at = time.time()
            try:
                res = job_fn(log_cb, progress_cb, *args, **kwargs)
                with self._lock:
                    job.status = "completed"
                    job.progress = 1.0
                    job.stage = "Completed"
                    job.result = res
                    job.updated_at = time.time()
            except Exception as exc:
                tb = traceback.format_exc()
                with self._lock:
                    job.status = "failed"
                    job.stage = "Failed"
                    job.error = str(exc)
                    job.logs.append(f"[ERROR] {exc}\n{tb}")
                    job.updated_at = time.time()

        self._executor.submit(_runner)
        return job_id

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    def list_recent(self, limit: int = 20) -> List[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
            return [j.to_dict() for j in jobs[:limit]]


job_manager = JobManager(max_workers=2)
