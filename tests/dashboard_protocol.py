"""Exercise the dashboard HTTP boundary with an empty fixture (no Linux needed)."""

import json
from pathlib import Path
import socket
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = Path(__file__).resolve().parents[1]
FIXTURE = """
from contextlib import nullcontext
from dashboard import serve
import sys

class EmptyManager:
    def lock(self):
        return nullcontext()
    def list(self):
        return []
    def list_templates(self):
        return []
    def activity(self):
        return []
    def event(self, *args):
        pass
    def create(self, **values):
        if values.get("name") != "cedar":
            raise ValueError("Expected the cedar fixture.")

serve(EmptyManager(), int(sys.argv[1]))
"""


def request(origin, path, status=200, headers=None, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    target = Request(origin + path, data=body, headers=headers or {})
    try:
        response = urlopen(target, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        assert response.status == status, (path, response.status)
        return response.read()


def main():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with subprocess.Popen([sys.executable, "-c", FIXTURE, str(port)], cwd=BASE, text=True,
                          stdout=subprocess.PIPE) as fixture:
        try:
            address = fixture.stdout.readline().strip().removeprefix("Open ")
            origin, token = address.split("/#", 1)
            auth = {"Authorization": "Bearer " + token}
            write = dict(auth, Origin=origin, **{"Content-Type": "application/json"})
            assert b"Define Your Space" in request(origin, "/")
            assert b"#BEF264" in request(origin, "/style.css")
            assert b"Connecting to HAYZ" in request(origin, "/app.js")
            request(origin, "/api/overview", 401)
            request(origin, "/api/overview", 403, dict(auth, Origin="https://example.com"))
            request(origin, "/api/overview", 403, dict(auth, Host="other.local"))
            actual = json.loads(request(origin, "/api/overview", headers=auth))
            assert actual == {"containers": [], "templates": [], "events": []}
            actual = json.loads(request(origin, "/api/create", headers=write, payload={"name": "cedar"}))
            assert actual == {"ok": True}
            request(origin, "/api/create", 400, write, {"name": "another"})
            request(origin, "/api/delete", 401, {"Content-Type": "application/json"}, {"name": "cedar"})
            request(origin, "/missing", 404, auth)
        finally:
            fixture.terminate()
    print("Dashboard HTTP checks passed.")


if __name__ == "__main__":
    main()
