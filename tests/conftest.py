import socket
import threading
import time

import pytest
import uvicorn

from contextgit import service as svc
from contextgit.api import create_app
from contextgit.client import Client
from contextgit.db import transaction


class LiveServer:
    def __init__(self, db_path):
        self.app = create_app(db_path)
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)
        self.url = f"http://127.0.0.1:{self.port}"

    def user(self, handle):
        with transaction(self.app.state.factory) as s:
            _, tok = svc.create_user(s, handle)
        return tok

    def client(self, handle):
        return Client(self.url, self.user(handle))

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture()
def server(tmp_path):
    srv = LiveServer(str(tmp_path / "live.db"))
    yield srv
    srv.stop()
