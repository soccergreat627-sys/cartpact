"""Connection settings for the optional local memory backend."""
import os
from urllib.parse import quote


def redis_connection_url() -> str:
    override = os.getenv("REDIS_URL", "").strip()
    if override:
        return override
    password = os.getenv("REDIS_PASSWORD", "")
    port = os.getenv("REDIS_PORT", "").strip() or "6380"
    auth = f":{quote(password, safe='')}@" if password else ""
    return f"redis://{auth}127.0.0.1:{port}/0"
