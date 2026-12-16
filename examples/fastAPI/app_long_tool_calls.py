"""Example of how truncation works in autolangchat plugin"""

import json
import logging

from fastapi import FastAPI

from autolangchat import add_autolangchat

logger = logging.getLogger(__name__)

# Create FastAPI app
app = FastAPI(title="Job Executions Truncation Example")


@app.get(
    "/jobs",
    summary="Get a list of all job executions in the system",
    description="List all job executions",
)
async def jobs():
    """
    Get a list of all job executions in the system.
    """
    jobs = []
    statuses = ["completed", "failed", "running", "pending"]
    # Generate random job execution samples until response is 1 MB in size
    while len(json.dumps(jobs)) < 1_000_000:
        job_id = len(jobs) + 1
        jobs.append(
            {
                "id": job_id,
                "name": f"job-execution-{job_id:04d}",
                "status": statuses[job_id % len(statuses)],
                "started_at": f"2026-06-26T{job_id % 24:02d}:{job_id % 60:02d}:00Z",
                "duration_ms": job_id * 137,
                "stdout": f"[INFO] Starting job {job_id}. " * 50,
                "stderr": f"[WARN] Minor warning in job {job_id}. " * 50,
                "parameters": f"param_key_{job_id}=value_{job_id} " * 50,
                "worker": f"worker-node-{job_id % 10:02d}",
                "exit_code": 0 if job_id % 4 != 1 else 1,
            }
        )
    logger.info("Generated %d job executions for response, total size: %d bytes", len(jobs), len(json.dumps(jobs)))
    return jobs


def setup_plugin():
    """Initialize the autolangchat plugin."""
    autolangchat_plugin = add_autolangchat(
        app,
        allowed_paths=[
            "/jobs",
        ],
    )

    return autolangchat_plugin


if __name__ != "__main__":
    autolangchat_plugin = setup_plugin()


if __name__ == "__main__":
    import uvicorn

    autolangchat_plugin = setup_plugin()

    print("🚀 Starting Truncation Example")
    print("📖 Documentation: http://localhost:8000/docs")
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False)
