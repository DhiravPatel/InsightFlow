"""Loopback delivery sinks for digest tests: a webhook receiver and a minimal SMTP server."""

from __future__ import annotations

import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@contextmanager
def webhook(
    fail_first: int = 0, always_fail: bool = False
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    got: list[dict[str, Any]] = []
    state = {"n": 0}

    class H(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            state["n"] += 1
            got.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
            code = 500 if always_fail or state["n"] <= fail_first else 204
            self.send_response(code)
            self.end_headers()

        def log_message(self, *a: Any) -> None:
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}/hooks/digest", got
    finally:
        srv.shutdown()


@contextmanager
def smtp() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    messages: list[dict[str, Any]] = []

    class H(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            def say(line: str) -> None:
                self.wfile.write((line + "\r\n").encode())

            say("220 sink ESMTP")
            msg: dict[str, Any] = {"rcpt": []}
            while True:
                line = self.rfile.readline().decode().rstrip("\r\n")
                cmd = line.upper()
                if cmd.startswith(("EHLO", "HELO")):
                    say("250 sink")
                elif cmd.startswith("MAIL FROM"):
                    msg["from"] = line[10:]
                    say("250 ok")
                elif cmd.startswith("RCPT TO"):
                    msg["rcpt"].append(line[8:])
                    say("250 ok")
                elif cmd == "DATA":
                    say("354 go")
                    data = []
                    while (part := self.rfile.readline()) not in (b".\r\n", b""):
                        data.append(part)
                    msg["data"] = b"".join(data).decode()
                    messages.append(msg)
                    msg = {"rcpt": []}
                    say("250 queued")
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                elif not line:
                    return
                else:
                    say("250 ok")

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv.server_address[1], messages
    finally:
        srv.shutdown()
        srv.server_close()
