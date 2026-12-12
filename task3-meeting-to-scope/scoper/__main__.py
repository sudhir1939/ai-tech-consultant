"""Start the server:  python -m scoper   (from task3-meeting-to-scope/)"""

from __future__ import annotations

import uvicorn

from .app import create_app
from .config import settings

if __name__ == "__main__":
    uvicorn.run(create_app(), host="127.0.0.1", port=settings.port)
