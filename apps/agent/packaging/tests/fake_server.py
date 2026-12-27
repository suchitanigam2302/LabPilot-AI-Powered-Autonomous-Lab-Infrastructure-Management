"""Stands in for the server while an installer is tested. Uses only the standard library.

Usage: python fake_server.py LOG_FILE
Writes one line for each request: "enroll", "metrics", "heartbeat" or "goodbye".
"""

import json
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = "ale_for-the-installer-test"  # noqa: S105 - valid only here


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name = self.path.rpartition("/")[2]
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 - runs on Python 3.10
        status, reply = 200, {}
        if name == "enroll" and body["enrollment_token"] != TOKEN:
            name = "refused"
            status, reply = 401, {"code": "invalid_enrollment_token", "detail": "Wrong token."}
        elif name == "enroll":
            reply = {"computer_id": "1", "org_id": "2", "credential": "ald_x", "server_time": now}
        elif name == "heartbeat":
            name = "goodbye" if body.get("shutting_down") else name
            reply = {"server_time": now, "monitoring_enabled": True, "config": {}}
        elif name == "metrics":
            reply = {"accepted": len(body["samples"]), "duplicates": 0, "rejected": 0}
        with open(sys.argv[1], "a", encoding="ascii") as log:
            log.write(name + "\n")
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: object) -> None:
        pass


HTTPServer(("127.0.0.1", 9180), Handler).serve_forever()
