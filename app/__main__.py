"""``python -m app`` - start the server on port 8080 (the port the nginx config forwards to)."""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8080")),
        proxy_headers=True,
        forwarded_allow_ips="*",
        # Open SSE log streams never end by themselves: without this limit a stop/redeploy would wait for
        # them until the process manager kills the server (skipping the clean shutdown below).
        timeout_graceful_shutdown=5,
    )
