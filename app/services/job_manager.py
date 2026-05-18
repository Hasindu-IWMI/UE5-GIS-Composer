"""
Simple in-memory job manager for background processing tasks.
Tracks status/progress and broadcasts updates via WebSocket.
"""

import asyncio
import uuid
from datetime import datetime
from typing import Any, Callable, Coroutine, Optional

from app.models.schemas import JobStatus


class JobManager:
    """Manages background processing jobs with progress tracking."""

    def __init__(self):
        self._jobs: dict[str, JobStatus] = {}
        self._subscribers: dict[str, list[asyncio.Queue]] = {}

    def create_job(self, description: str = "") -> str:
        """Create a new job, return its ID."""
        job_id = uuid.uuid4().hex[:12]
        self._jobs[job_id] = JobStatus(
            job_id=job_id,
            status="queued",
            message=description or "Job created",
        )
        return job_id

    def get_status(self, job_id: str) -> Optional[JobStatus]:
        return self._jobs.get(job_id)

    async def update(
        self, job_id: str,
        status: str = None,
        progress: float = None,
        message: str = None,
        result: dict = None,
        error: str = None,
    ):
        """Update job state and notify WebSocket subscribers."""
        job = self._jobs.get(job_id)
        if not job:
            return

        if status is not None:
            job.status = status
        if progress is not None:
            job.progress = min(1.0, max(0.0, progress))
        if message is not None:
            job.message = message
        if result is not None:
            job.result = result
        if error is not None:
            job.error = error

        # Broadcast to WebSocket subscribers
        await self._broadcast(job_id, job.model_dump())

    async def run_in_background(
        self, job_id: str,
        func: Callable,
        *args, **kwargs,
    ):
        """
        Run a sync function in a thread pool, updating job status.
        The function receives a `progress_callback(pct, msg)` kwarg.
        """
        await self.update(job_id, status="running", progress=0.0, message="Starting...")

        loop = asyncio.get_event_loop()

        # Create a callback the sync function can call to report progress
        def progress_callback(pct: float, msg: str = ""):
            asyncio.run_coroutine_threadsafe(
                self.update(job_id, progress=pct, message=msg), loop
            )

        try:
            result = await loop.run_in_executor(
                None, lambda: func(*args, progress_callback=progress_callback, **kwargs)
            )
            await self.update(
                job_id, status="completed", progress=1.0,
                message="Done", result=result,
            )
        except Exception as e:
            await self.update(
                job_id, status="failed",
                message=f"Error: {str(e)}", error=str(e),
            )

    # ─── WebSocket subscription ────────────────────────────

    def subscribe(self, job_id: str) -> asyncio.Queue:
        """Subscribe to progress updates for a job."""
        if job_id not in self._subscribers:
            self._subscribers[job_id] = []
        queue = asyncio.Queue()
        self._subscribers[job_id].append(queue)
        return queue

    def unsubscribe(self, job_id: str, queue: asyncio.Queue):
        """Remove a subscriber."""
        if job_id in self._subscribers:
            self._subscribers[job_id] = [
                q for q in self._subscribers[job_id] if q is not queue
            ]

    async def _broadcast(self, job_id: str, data: dict):
        """Push update to all subscribers of a job."""
        for queue in self._subscribers.get(job_id, []):
            await queue.put(data)

    def cleanup_old_jobs(self, max_age_hours: int = 24):
        """Remove completed/failed jobs older than max_age_hours."""
        # Could be expanded with timestamps — keeping simple for now
        completed = [
            jid for jid, j in self._jobs.items()
            if j.status in ("completed", "failed")
        ]
        # Keep only last 50 completed jobs
        if len(completed) > 50:
            for jid in completed[:-50]:
                self._jobs.pop(jid, None)
                self._subscribers.pop(jid, None)


# Singleton instance
job_manager = JobManager()
