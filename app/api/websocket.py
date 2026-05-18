"""
WebSocket endpoint for streaming real-time job progress to the frontend.
"""

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.job_manager import job_manager

router = APIRouter()


@router.websocket("/ws/progress/{job_id}")
async def ws_progress(websocket: WebSocket, job_id: str):
    """
    WebSocket that streams job progress updates as JSON messages.

    Client connects:
        ws://localhost:8000/ws/progress/<job_id>

    Messages sent:
        {"job_id": "...", "status": "running", "progress": 0.45, "message": "Downloading..."}
        {"job_id": "...", "status": "completed", "progress": 1.0, "result": {...}}
    """
    await websocket.accept()

    # Check if job exists
    status = job_manager.get_status(job_id)
    if not status:
        await websocket.send_json({"error": f"Job {job_id} not found"})
        await websocket.close()
        return

    # Send current state immediately
    await websocket.send_json(status.model_dump())

    # If already done, close
    if status.status in ("completed", "failed"):
        await websocket.close()
        return

    # Subscribe to updates
    queue = job_manager.subscribe(job_id)

    try:
        while True:
            # Wait for next update (with timeout to detect disconnects)
            try:
                update = await asyncio.wait_for(queue.get(), timeout=30.0)
                await websocket.send_json(update)

                # Close on terminal states
                if update.get("status") in ("completed", "failed"):
                    break
            except asyncio.TimeoutError:
                # Send keepalive ping
                await websocket.send_json({"ping": True})
    except WebSocketDisconnect:
        pass
    finally:
        job_manager.unsubscribe(job_id, queue)
