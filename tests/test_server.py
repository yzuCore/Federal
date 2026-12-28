import contextlib
import hashlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from federal import Engine, Model, ModelUnavailable, Store
from federal.__main__ import main
from federal.models import SPECS, install
from federal.server import Server
from tests.pictures import ByRed, drawing, red, saved

TOKEN = "t" * 40


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.server = Server(("127.0.0.1", 0), Engine(ByRed(), store=self.store), TOKEN, at_once=1, wait=0.1)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.store.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        with contextlib.closing(connection):
            connection.request(method, path, body, {"Authorization": f"Bearer {TOKEN}"} if headers is None else headers)
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())

    def test_scan_then_review_then_scan_again(self):
        status, result = self.ask("POST", "/v1/scan?scope=server-1", saved(red()))
        self.assertEqual((status, result["decision"], result["category"]), (200, "flagged", "nsfw"))
        status, _ = self.ask("POST", f"/v1/reviews/{result['id']}?scope=server-1", '{"correct": false}')
        self.assertEqual(status, 200)
        self.assertEqual(self.ask("POST", "/v1/scan?scope=server-1", saved(red()))[1]["decision"], "clear")
        stats = self.ask("GET", "/v1/stats?scope=server-1&days=7")[1]
        self.assertEqual((stats["scanned"], stats["flagged"], stats["dismissed"], stats["repeats"]), (2, 1, 1, 1))
        self.assertEqual(self.ask("DELETE", "/v1/scopes/server-1")[1], {"forgotten": 1})

    def test_every_address_needs_the_token(self):
        for method, path in (("GET", "/v1/health"), ("POST", "/v1/scan"), ("GET", "/v1/stats"), ("DELETE", "/v1/scopes/a"),
                             ("GET", "/anything")):
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
                self.assertEqual(self.ask(method, path, headers=headers)[0], 401)
        with self.assertRaises(ValueError):
            Server(("127.0.0.1", 0), self.server.engine, "short")

    def test_wrong_requests_get_a_clear_answer(self):
        limits = quote('{"nsfw": {"flag": 5}}')
        for method, path, body, status, code in (
                ("POST", "/v1/scan", b"not a picture", 422, "unreadable"),
                ("POST", "/v1/scan?scope=no%20spaces", saved(drawing()), 400, "bad_scope"),
                ("POST", f"/v1/scan?thresholds={limits}", saved(drawing()), 400, "bad_thresholds"),
                ("POST", "/v1/reviews/0123456789abcdef?scope=a", '{"correct": true}', 404, "unknown_picture"),
                ("POST", "/v1/reviews/0123456789abcdef?scope=a", '{"correct": "yes"}', 400, "bad_review"),
                ("GET", "/v1/stats?days=0", None, 400, "bad_days"), ("GET", "/v1/nothing", None, 404, "not_found")):
            with self.subTest(path=path, body=body):
                found, answer = self.ask(method, path, body)
                self.assertEqual((found, answer["error"]), (status, code))

    def test_too_large_a_picture_is_refused_before_it_is_sent(self):
        headers = {"Authorization": f"Bearer {TOKEN}", "Content-Length": "999999999"}
        self.assertEqual(self.ask("POST", "/v1/scan", headers=headers)[0], 413)

    def test_says_when_it_is_busy_or_has_no_model(self):
        self.server.scans.acquire()
        self.assertEqual(self.ask("POST", "/v1/scan", saved(drawing()))[1]["error"], "busy")
        self.server.scans.release()
        self.server.engine.first = Model("small", "no-such-folder")
        self.assertEqual(self.ask("POST", "/v1/scan", saved(drawing()))[1]["error"], "model_unavailable")
        health = self.ask("GET", "/v1/health")[1]
        self.assertEqual((health["ready"], health["state"]), (False, "unavailable"))
        self.assertIn("federal install", health["problems"][0])

    def test_health_says_when_only_a_second_opinion_is_broken(self):
        self.assertEqual(self.ask("GET", "/v1/health")[1]["state"], "operational")
        self.server.engine.second = (ByRed(), Model("large", "no-such-folder"))
        health = self.ask("GET", "/v1/health")[1]
        self.assertEqual((health["ready"], health["state"], health["second_models"]), (True, "degraded", 1))

    def test_an_unexpected_failure_still_gets_an_answer_and_a_private_log(self):
        def fail(picture):
            raise LookupError("something private")

        self.server.engine.first.classify = fail
        with self.assertLogs("federal", "ERROR") as logged:
            status, answer = self.ask("POST", "/v1/scan", saved(drawing()))
        self.assertEqual((status, answer["error"]), (500, "internal"))
        self.assertIn("LookupError at test_server.py", logged.output[0])
        self.assertNotIn("private", logged.output[0] + answer["message"])

    def test_a_refused_caller_that_is_still_sending_gets_the_answer(self):
        self.server.scans.acquire()
        self.addCleanup(self.server.scans.release)
        large = b"x" * 20_000_000
        for headers, status in ((None, 503), ({"Authorization": "Bearer wrong"}, 401)):
            for _ in range(3):
                self.assertEqual(self.ask("POST", "/v1/scan", large, headers)[0], status)

    def test_a_short_queue_waits_instead_of_being_refused(self):
        self.server.wait = 5
        self.server.scans.acquire()
        threading.Timer(0.2, self.server.scans.release).start()
        self.assertEqual(self.ask("POST", "/v1/scan", saved(drawing()))[0], 200)


class BrokenModelTests(unittest.TestCase):
    """With the real onnxruntime, so its own errors are the ones being handled."""

    def model(self, data, pinned=True):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        (Path(folder.name) / "small.onnx").write_bytes(data)
        model = Model("small", folder.name)
        if pinned:
            model.spec = replace(model.spec, sha256=hashlib.sha256(data).hexdigest())
        return model

    def test_a_file_that_is_there_but_wrong_is_not_ready(self):
        for pinned, why in ((False, "isn't the one that was pinned"), (True, "can't be loaded")):
            with self.subTest(pinned=pinned):
                engine = Engine(self.model(b"not a model", pinned))
                self.assertTrue(engine.first.available())
                status = engine.status()
                self.assertEqual(status["state"], "unavailable")
                self.assertRegex(status["problems"][0], why)
                with self.assertRaises(ModelUnavailable):
                    engine.scan(saved(drawing()))

    def test_a_model_that_fails_while_answering_is_reported_and_can_recover(self):
        model, answers = self.model(b""), [RuntimeError("private"), [[[0.2, 0.2]]], [[]], [[[0.1, 0.2, 0.7]]]]

        class Session:
            def get_inputs(self):
                return [replace(model.spec)]

            def run(self, *_):
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

        model.session = Session()
        for _ in range(3):
            self.assertIn("The small model", model.problem())
        self.assertIsNone(model.problem())
        self.assertEqual((model.problem(), answers), (None, []))  # It worked, so it isn't tried again.

    def test_a_broken_file_is_not_read_again_until_it_changes(self):
        model = self.model(b"not a model")
        self.assertIsNotNone(model.problem())
        with patch("federal.models.digest", side_effect=AssertionError("It was read again.")):
            self.assertIn("can't be loaded", model.problem())
        model.path.write_bytes(b"something longer than before")
        self.assertIn("isn't the one that was pinned", model.problem())


class InstallTests(unittest.TestCase):
    def test_only_the_pinned_file_is_kept(self):
        good = b"the pinned model"
        spec = replace(SPECS["small"], size=len(good), sha256=hashlib.sha256(good).hexdigest())
        with tempfile.TemporaryDirectory() as folder, patch.dict(SPECS, {"small": spec}):
            for data in (b"something else..", good + b"!", b""):
                with self.assertRaises(ValueError):
                    install("small", folder, lambda url, timeout, data=data: io.BytesIO(data))
                self.assertEqual(list(Path(folder).iterdir()), [])
            path = install("small", folder, lambda url, timeout: io.BytesIO(good))
            self.assertEqual(path.read_bytes(), good)
            self.assertEqual(install("small", folder, None), path)  # Already here, so nothing is downloaded.
            path.write_bytes(b"changed afterwards")
            with patch.object(Model, "available", lambda self: True), self.assertRaises(ModelUnavailable):
                Model("small", folder).load()

    def test_the_command_line_checks_a_folder_and_carries_on_past_bad_files(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, data in (("a.png", saved(drawing())), ("b.PNG", saved(red())), ("c.gif", b"broken"), ("d.txt", b"")):
                (Path(folder) / name).write_bytes(data)
            shown = io.StringIO()
            with patch.object(Engine, "installed", lambda: Engine(ByRed())), contextlib.redirect_stdout(shown):
                with self.assertRaises(SystemExit) as stopped:
                    main(["scan", str(Path(folder) / "missing.png"), folder])
        lines = shown.getvalue().splitlines()
        self.assertEqual([line.split(" · ")[0] for line in lines[:4]],
                         ["missing.png: not checked", "a.png: clear", "b.PNG: flagged", "c.gif: not checked"])
        self.assertEqual((lines[4:], stopped.exception.code), (["1 clear · 1 flagged · 2 not checked"], 1))

    def test_the_command_line_explains_a_missing_model(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"FEDERAL_MODELS": folder}):
            picture = Path(folder) / "a.png"
            picture.write_bytes(saved(drawing()))
            with self.assertRaisesRegex(SystemExit, "federal install"):
                main(["scan", str(picture)])
