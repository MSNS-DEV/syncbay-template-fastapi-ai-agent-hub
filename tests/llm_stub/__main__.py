"""`python -m tests.llm_stub` serves the stub on STUB_HOST:STUB_PORT (0.0.0.0:15650)."""

import os

import uvicorn

from tests.llm_stub.server import app

uvicorn.run(
    app,
    host=os.environ.get("STUB_HOST", "0.0.0.0"),  # noqa: S104 - reachable from compose containers
    port=int(os.environ.get("STUB_PORT", "15650")),
    log_level="warning",
)
