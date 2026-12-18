"""Authenticated loopback HTTP interface for HAYZ."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import secrets
import subprocess
from urllib.parse import urlsplit, parse_qs

from manager import BASE


def serve(manager, port):
    token = secrets.token_urlsafe(32)
    host = f"127.0.0.1:{port}"
    origin = "http://" + host
    assets = {
        "/": ("index.html", "text/html; charset=utf-8"),
        "/style.css": ("style.css", "text/css; charset=utf-8"),
        "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, body, mime="application/json; charset=utf-8"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=True).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.dispatch(False)

        def do_POST(self):
            self.dispatch(True)

        def dispatch(self, write):
            if self.headers.get("Host") != host or self.headers.get("Origin", origin) != origin:
                self.reply(403, {"error": "Use the loopback dashboard address."})
                return
            url = urlsplit(self.path)
            if not write and url.path in assets:
                filename, mime = assets[url.path]
                self.reply(200, (BASE / "ui" / filename).read_bytes(), mime)
                return
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                       ("Bearer " + token).encode()):
                self.reply(401, {"error": "Open the dashboard URL printed by hayz dashboard."})
                return
            args = parse_qs(url.query)
            action = url.path.removeprefix("/api/")
            if not url.path.startswith("/api/"):
                self.reply(404, {"error": "Unknown endpoint."})
                return
            data = {}
            try:
                if write:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 1 <= length <= 32768 or self.headers.get_content_type() != "application/json":
                        raise ValueError("Expected a JSON request of at most 32 KiB.")
                    data = json.loads(self.rfile.read(length))
                    if not isinstance(data, dict):
                        raise ValueError("Expected a JSON object.")
                with manager.lock():
                    try:
                        result = self.api(action, args, data, write)
                    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
                        if write and action != "input":
                            manager.event(str(data.get("name", "")), "error", f"{action}: {error}")
                        raise
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
                self.reply(400, {"error": str(error)})
                return
            self.reply(200, result)

        def api(self, action, args, data, write):
            if write:
                if action in {"create", "run", "stop", "restart", "delete", "save_template"}:
                    getattr(manager, action)(**data)
                    return {"ok": True}
                if action == "input":
                    manager.send(data["name"], data["text"].encode("utf-8"))
                    return {"ok": True}
            else:
                if action == "overview":
                    return {"containers": manager.list(), "templates": manager.list_templates(),
                            "events": manager.activity()}
                name = args.get("name", [""])[0]
                if action == "processes":
                    return manager.processes(name)
                if action == "files":
                    return manager.files(name, args.get("path", ["/"])[0])
                if action == "console":
                    return {"output": manager.console(name)}
                if action == "isolation":
                    return manager.isolation(name)
            raise ValueError("Unknown endpoint.")

    if not 1 <= port <= 65535:
        raise ValueError("Choose a dashboard port from 1 to 65535.")
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Open {origin}/#{token}", flush=True)
        server.serve_forever()
