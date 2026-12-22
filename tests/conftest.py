import os
import socket
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pytest

_tmp = Path(tempfile.mkdtemp(prefix="twiggy-test-"))
_port = None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_port = _free_port()
os.environ.update({
    "DATABASE_URL": f"sqlite:///{(_tmp / 'test.db').as_posix()}",
    "PORT": str(_port),
    "SIM_SECONDS_PER_MINUTE": "0.05",
    "SIM_TICK_SECONDS": "0.2",
    "ENFORCE_OPEN_HOURS": "false",
})


@pytest.fixture(scope="session")
def base_url() -> str:
    import uvicorn

    from app.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=_port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{_port}"
    for _ in range(300):
        try:
            if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    yield url
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture()
def make_user(base_url):
    def _make(diet="veg", allergens=(), city="Bengaluru", budget=500) -> str:
        r = httpx.post(f"{base_url}/api/eval/token",
                       json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget})
        r.raise_for_status()
        return r.json()["token"]
    return _make


@pytest.fixture()
def client_for(base_url):
    def _client(token: str) -> httpx.Client:
        return httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=20)
    return _client
