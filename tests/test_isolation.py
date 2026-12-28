"""Pictures that hang or crash the process checking them. The stand-in model does it on purpose, by colour."""

import contextlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from federal import Engine, ModelUnavailable, Store, UnreadablePicture, pictures
from federal.isolation import IsolatedEngine, ScanFailed, ScanTimedOut
from federal.server import Server
from tests.pictures import ByRed, drawing, red, saved

HANGS, CRASHES, FAILS, NO_MODEL = (saved(Image.new("RGB", (64, 64), colour)) for colour in
                                   ("#0000ff", "#00ff00", "#ffffff", "#ffff00"))
TOKEN = "t" * 40


class Troubled(ByRed):
    def classify(self, picture):
        colour = picture.getpixel((0, 0))
        if colour == (0, 0, 255):
            while True:
                pass
        if colour == (0, 255, 0):
            os._exit(3)
        if colour == (255, 255, 255):
            raise KeyError("something private")
        if colour == (255, 255, 0):
            raise ModelUnavailable("The stand-in model doesn't work.")
        return super().classify(picture)


def troubled():
    return Engine(Troubled())


def talkative():
    os.write(1, b"noise")
    print("more noise", flush=True)
    return troubled()


def stuck_opening():
    def read(*_):
        time.sleep(600)

    pictures.read = read
    return Engine(ByRed())


class IsolationTests(unittest.TestCase):
    def engine(self, **options):
        engine = IsolatedEngine(Store(":memory:"), **{"make": troubled, "workers": 1, "seconds": 30} | options)
        self.addCleanup(engine.store.close)
        self.addCleanup(engine.close)
        return engine

    def process(self, engine):
        return engine.idle.queue[-1].process.pid

    def stalls(self, engine, data):
        """Scan with a short limit, once a worker is running."""
        engine.status()
        engine.seconds, started = 1, time.monotonic()
        with self.assertLogs("federal", "ERROR"), self.assertRaises(ScanTimedOut):
            engine.scan(data, "a")
        self.assertLess(time.monotonic() - started, 8)
        engine.seconds = 30

    def test_a_worker_does_not_load_the_program_that_started_it(self):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "program.py"
            program.write_text("""print("loaded", flush=True)
from federal.isolation import IsolatedEngine
from tests.pictures import drawing, saved
from tests.test_isolation import troubled
engine = IsolatedEngine(make=troubled)
print(engine.scan(saved(drawing())).decision)
engine.close()
""")
            root = str(Path(__file__).parents[1])
            shown = subprocess.run([sys.executable, "-B", str(program)], env=os.environ | {"PYTHONPATH": root},
                                   capture_output=True, text=True, timeout=60)
        self.assertEqual((shown.stdout.split(), shown.stderr), (["loaded", "clear"], ""))

    def test_what_a_library_prints_does_not_spoil_the_answers(self):
        self.assertEqual(self.engine(make=talkative).scan(saved(red())).decision, "flagged")

    def test_it_answers_like_an_ordinary_engine_and_keeps_its_worker(self):
        engine, plain = self.engine(), Engine(ByRed(), store=Store(":memory:"))
        self.addCleanup(plain.store.close)
        for data in (saved(drawing()), saved(red()), saved(drawing(1), red())):
            one, two = engine.scan(data, "a").as_dict(), plain.scan(data, "a").as_dict()
            for name in ("id", "ms"):
                del one[name], two[name]
            self.assertEqual(one, two)
        first = self.process(engine)
        with self.assertRaises(UnreadablePicture):
            engine.scan(b"not a picture", "a")
        found = engine.scan(saved(red()), "a")
        engine.review("a", found.id, False)
        self.assertEqual(engine.scan(saved(red().resize((200, 150))), "a").decision, "clear")
        self.assertEqual((self.process(engine), engine.store.stats("a")["unreadable"]), (first, 1))

    def test_a_check_that_never_ends_is_stopped_and_the_next_one_works(self):
        engine = self.engine()
        self.stalls(engine, HANGS)
        self.assertEqual(engine.scan(saved(red()), "a").decision, "flagged")
        self.assertEqual(engine.status()["state"], "operational")

    def test_a_picture_that_never_finishes_opening_is_stopped(self):
        self.stalls(self.engine(make=stuck_opening), saved(drawing()))

    def test_a_crash_or_surprise_only_costs_that_picture(self):
        engine = self.engine()
        for data in (CRASHES, FAILS):
            with self.assertLogs("federal", "ERROR") as logged, self.assertRaises(ScanFailed) as failed:
                engine.scan(data)
            self.assertNotIsInstance(failed.exception, ScanTimedOut)
            self.assertNotIn("private", str(logged.output) + str(failed.exception))
            self.assertEqual(engine.scan(saved(drawing())).decision, "clear")
        before = self.process(engine)
        with self.assertLogs("federal", "ERROR"), self.assertRaisesRegex(ModelUnavailable, "doesn't work"):
            engine.scan(NO_MODEL)
        self.assertEqual(self.process(engine), before)

    def test_an_idle_worker_that_was_ended_costs_nothing(self):
        engine = self.engine()
        engine.status()
        worker = engine.idle.queue[-1]
        worker.kill()
        with patch.object(worker.process, "poll", lambda: None):  # As if the system hadn't noticed yet.
            self.assertEqual(engine.scan(saved(red())).decision, "flagged")

    def test_asking_how_it_is_never_starts_another_worker(self):
        engine = self.engine(workers=2)
        engine.status()
        with engine.worker():
            self.assertEqual(engine.status()["state"], "operational")
            self.assertEqual([worker for worker in engine.idle.queue if worker], [])

    def test_the_api_survives_and_says_what_happened(self):
        engine = self.engine()
        server = Server(("127.0.0.1", 0), engine, TOKEN, at_once=1)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(method, path, body=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=60)
            with contextlib.closing(connection):
                connection.request(method, path, body, {"Authorization": f"Bearer {TOKEN}"})
                reply = connection.getresponse()
                return reply.status, json.loads(reply.read())

        self.assertTrue(ask("GET", "/v1/health")[1]["ready"])
        with self.assertLogs("federal", "ERROR"):
            engine.seconds = 1
            self.assertEqual((ask("POST", "/v1/scan", HANGS)[0]), 504)
            engine.seconds = 30
            status, answer = ask("POST", "/v1/scan", CRASHES)
        self.assertEqual((status, answer["error"]), (500, "check_failed"))
        self.assertEqual(ask("POST", "/v1/scan", saved(red()))[1]["decision"], "flagged")
        self.assertEqual(ask("GET", "/v1/health")[1]["state"], "operational")
