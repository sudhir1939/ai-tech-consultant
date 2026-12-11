"""Start the Knowledge Brain server:  python -m kb.api   (from task1-knowledge-brain/)

Pages:  http://127.0.0.1:8001/        API docs: http://127.0.0.1:8001/docs
Host/port can be changed with KB_HOST / KB_PORT in .env.
"""

from __future__ import annotations

import os

import uvicorn

from .app import create_app


def main() -> None:
    host = os.getenv("KB_HOST", "127.0.0.1")
    port = int(os.getenv("KB_PORT", "8001"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
