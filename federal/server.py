"""The HTTP API. See docs/API.md.

Every request needs the token. It listens on this machine only unless it's told otherwise, and it never opens
links: callers send the picture itself.
"""

import hmac
import json
import logging
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from federal import __version__
from federal.engine import UNAVAILABLE
from federal.isolation import ScanFailed, ScanTimedOut
from federal.models import ModelUnavailable, trail
from federal.pictures import MAX_BYTES, UnreadablePicture
from federal.thresholds import Thresholds

SCOPE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
PICTURE_ID = re.compile(r"[0-9a-f]{16}")
LEAST_TOKEN = 32
MAX_JSON = 4_096
MAX_CONNECTIONS = 32
LINGER = 10  # Seconds to let a refused caller finish sending.
log = logging.getLogger("federal")


class Refused(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, protocol_version = "Federal", "", "HTTP/1.1"
    timeout = 20

    def log_message(self, *_):
        """Quiet: addresses and scopes aren't logged."""

    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status >= 400:  # Part of the request may be unread, so this connection can't be used again.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)
        if status >= 400 and self.unread:
            self.linger()

    def linger(self):
        """Throw away what a refused caller is still sending. Hanging up on it would lose the answer it was given."""
        until = time.monotonic() + LINGER
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1)
            while time.monotonic() < until and self.rfile.read1(65_536):
                pass
        except OSError:
            pass

    def handle_one(self):
        self.unread = self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers
        try:
            given = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(given, b"Bearer " + self.server.token.encode()):
                raise Refused(401, "unauthorised", "Send the token as: Authorization: Bearer <token>")
            link = urlsplit(self.path)
            self.query = {name: values[-1] for name, values in parse_qs(link.query).items()}
            route = self.command, *link.path.strip("/").split("/")
            match route:
                case "GET", "v1", "health":
                    status = self.server.engine.status()
                    self.answer(200, {"version": __version__, "ready": status["state"] != UNAVAILABLE, **status})
                case "POST", "v1", "scan":
                    self.scan()
                case "POST", "v1", "reviews", name:
                    self.review(name)
                case "GET", "v1", "stats":
                    self.answer(200, self.server.engine.store.stats(self.scope(optional=True), self.days()))
                case "DELETE", "v1", "scopes", scope:
                    self.answer(200, {"forgotten": self.server.engine.store.forget(self.checked(scope))})
                case _:
                    raise Refused(404, "not_found", "There's nothing at that address.")
        except Refused as problem:
            self.answer(problem.status, {"error": problem.code, "message": str(problem)})
        except UnreadablePicture as problem:
            self.answer(422, {"error": "unreadable", "message": str(problem)})
        except ModelUnavailable as problem:
            self.answer(503, {"error": "model_unavailable", "message": str(problem)})
        except ScanTimedOut as problem:
            self.answer(504, {"error": "timed_out", "message": str(problem)})
        except ScanFailed as problem:
            self.answer(500, {"error": "check_failed", "message": str(problem)})
        except (ConnectionError, TimeoutError):  # The caller hung up or stopped sending, so nobody is listening.
            raise
        except Exception as problem:
            log.error("A request failed: %s", trail(problem))
            self.answer(500, {"error": "internal", "message": "Something went wrong. Federal's log says where."})

    do_GET = do_POST = do_DELETE = handle_one

    def checked(self, scope):
        if not SCOPE.fullmatch(scope):
            raise Refused(400, "bad_scope", "A scope is 1 to 64 letters, numbers, or any of _ . : -")
        return scope

    def scope(self, optional=False):
        if optional and "scope" not in self.query:
            return None
        return self.checked(self.query.get("scope", ""))

    def days(self):
        days = self.query.get("days")
        if days is None:
            return None
        if not re.fullmatch(r"[0-9]{1,2}", days) or not 1 <= int(days) <= 90:
            raise Refused(400, "bad_days", "days is a number from 1 to 90.")
        return int(days)

    def body(self, most):
        length = self.headers.get("Content-Length", "")
        if "Transfer-Encoding" in self.headers or not re.fullmatch(r"[0-9]{1,12}", length):
            raise Refused(411, "length_required", "Send a Content-Length.")
        if int(length) > most:
            raise Refused(413, "too_large", f"Send {most:,} bytes or fewer.")
        data = self.rfile.read(int(length))
        self.unread = False
        if len(data) != int(length):
            raise Refused(400, "cut_short", "The request ended early.")
        return data

    def scan(self):
        scope = self.scope(optional=True)
        limits = None
        if "thresholds" in self.query:
            try:
                limits = Thresholds.read(json.loads(self.query["thresholds"]))
            except (ValueError, RecursionError) as problem:
                raise Refused(400, "bad_thresholds", str(problem)) from None
        if not self.server.scans.acquire(timeout=self.server.wait):  # Before reading it, so a queue can't fill memory.
            raise Refused(503, "busy", "Too many pictures are being checked. Try again shortly.")
        try:
            result = self.server.engine.scan(self.body(MAX_BYTES), scope, limits)
        finally:
            self.server.scans.release()
        self.answer(200, result.as_dict())

    def review(self, name):
        scope = self.scope()
        try:
            correct = json.loads(self.body(MAX_JSON))["correct"]
        except (ValueError, KeyError, TypeError, RecursionError):
            correct = None
        if not isinstance(correct, bool):
            raise Refused(400, "bad_review", 'Send {"correct": true} or {"correct": false}.')
        if not PICTURE_ID.fullmatch(name) or not self.server.engine.review(scope, name, correct):
            raise Refused(404, "unknown_picture", "That id isn't known in this scope. It may have expired.")
        self.answer(200, {"id": name, "correct": correct})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, engine, token, at_once=4, wait=5):
        if len(token) < LEAST_TOKEN:
            raise ValueError(f"The token needs at least {LEAST_TOKEN} characters.")
        if engine.store is None:
            raise ValueError("The API needs a store.")
        self.engine, self.token = engine, token
        self.scans, self.wait = threading.BoundedSemaphore(at_once), wait
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.connections.release()

    def handle_error(self, request, address):
        """A caller that hangs up part way isn't worth mentioning. Anything else is."""
        problem = sys.exception()
        if not isinstance(problem, (ConnectionError, TimeoutError)):
            log.error("A connection failed: %s", trail(problem))
