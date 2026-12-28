import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from PIL import Image

from federal import Engine, Level, ModelUnavailable, Store, Thresholds, UnreadablePicture, pictures
from tests.pictures import ByRed, drawing, red, saved


class AnimationTests(unittest.TestCase):
    def setUp(self):
        self.engine = Engine(ByRed())

    def test_one_bad_frame_is_found_anywhere_in_an_animation(self):
        for kind in ("GIF", "WEBP", "PNG"):
            for place in (0, 1, 37, 59):
                frames = [drawing(1)] * 60
                frames[place] = red()
                with self.subTest(kind=kind, place=place):
                    result = self.engine.scan(saved(*frames, kind=kind))
                    self.assertEqual((result.decision, result.category), ("flagged", "nsfw"))

    def test_repeated_frames_are_only_checked_once(self):
        frames = [drawing(1)] * 30 + [drawing(2)] * 30
        result = self.engine.scan(saved(*frames, kind="WEBP", lossless=True))
        self.assertLessEqual(result.frames_checked, 2)
        self.assertEqual((result.decision, result.complete), ("clear", True))

    def test_a_bad_frame_is_found_among_hundreds_of_different_ones(self):
        frames = [drawing(seed, (96, 72)) for seed in range(300)]
        frames[211] = red(size=(96, 72))
        result = self.engine.scan(saved(*frames))
        self.assertEqual((result.decision, result.frame, result.frames), ("flagged", 211, 300))
        self.assertLessEqual(result.frames_checked, pictures.KEEP)

    def test_the_frames_kept_cover_the_whole_animation(self):
        moving = [red(at / 200) for at in range(200)]
        spread = pictures.Spread((32,), most=10)
        for at, frame in enumerate(moving):
            spread.add(at, frame)
        kept = [frame.index for frame in spread.kept]
        self.assertGreaterEqual(len(kept), 8)
        self.assertEqual(kept, sorted(kept))
        for at, frame in enumerate(moving):
            tiny = np.asarray(frame.resize((16, 16), Image.Resampling.BOX))
            self.assertLess(pictures.differences(tiny, [other.tiny for other in spread.kept]).min(), 2 * spread.gap, at)

    def test_completely_different_frames_use_every_check_allowed(self):
        result = self.engine.scan(saved(*[drawing(seed, (96, 72)) for seed in range(80)]))
        self.assertEqual((result.frames_checked, result.complete), (pictures.KEEP, False))

    def test_an_animation_that_was_not_covered_is_never_called_clear(self):
        many = [drawing(seed, (96, 72)) for seed in range(80)]
        self.assertEqual(self.engine.scan(saved(*many)).decision, "incomplete")
        damaged = saved(*many[:10])
        self.assertEqual(self.engine.scan(damaged[:len(damaged) * 2 // 3]).decision, "incomplete")
        self.assertEqual(Engine(ByRed(answer=0.99)).scan(saved(*many)).decision, "flagged")

    def test_a_small_change_in_one_corner_counts_as_a_new_frame(self):
        plain, corner = drawing(1), drawing(1)
        corner.paste(red(size=(110, 80)), (0, 0))
        self.assertEqual(self.engine.scan(saved(plain, corner)).frames_checked, 2)

    def test_stopping_early_is_reported(self):
        data, times = saved(*[drawing(seed) for seed in range(6)]), iter(range(0, 1000, 15))
        picture = pictures.read(data, clock=lambda: next(times))
        self.assertLess(picture.total, 6)
        self.assertFalse(picture.complete)

    def test_a_damaged_animation_still_has_its_good_frames_checked(self):
        data = saved(red(), *[drawing(seed) for seed in range(10)])
        self.assertEqual(self.engine.scan(data[:len(data) * 2 // 3]).decision, "flagged")


class ReadingTests(unittest.TestCase):
    def test_colours_hidden_under_clear_pixels_are_ignored(self):
        hidden = np.zeros((200, 200, 4), np.uint8)
        hidden[..., 0] = 255
        self.assertEqual(Engine(ByRed()).scan(saved(Image.fromarray(hidden))).decision, "clear")

    def test_refuses_what_it_cannot_open_safely(self):
        huge, other = BytesIO(), BytesIO()
        Image.new("1", (20_000, 20_000)).save(huge, "PNG")
        Image.new("RGB", (10, 10)).save(other, "BMP")
        for data in (b"", b"not a picture", b"x" * (pictures.MAX_BYTES + 1), huge.getvalue(), other.getvalue()):
            with self.assertRaises(UnreadablePicture):
                Engine(ByRed()).scan(data)
        with self.assertRaisesRegex(UnreadablePicture, "too many pixels"):
            Engine(ByRed()).scan(huge.getvalue())


class SecondLookTests(unittest.TestCase):
    def scan(self, first, second, **options):
        engine = Engine(ByRed(answer=first), () if second is None else [ByRed(side=96, answer=second, **options)])
        return engine, engine.scan(saved(drawing()))

    def test_the_second_model_decides_uncertain_pictures(self):
        for first, second, decision in ((0.90, 0.10, "clear"), (0.60, 0.95, "flagged"), (0.90, 0.60, "review")):
            with self.subTest(first=first, second=second):
                _, result = self.scan(first, second)
                self.assertEqual((result.decision, result.decided_by), (decision, "second"))

    def test_the_second_model_is_left_alone_when_the_first_is_sure(self):
        for first, decision in ((0.20, "clear"), (0.99, "flagged")):
            engine, result = self.scan(first, 0.5)
            self.assertEqual((result.decision, result.decided_by, engine.second[0].calls), (decision, "first", 0))

    def test_without_a_second_model_the_flag_line_decides(self):
        self.assertEqual(self.scan(0.84, None)[1].decision, "clear")
        self.assertEqual(self.scan(0.85, None)[1].decision, "flagged")
        self.assertEqual(self.scan(0.90, 0.0, categories=("gore",))[1].decision, "flagged")

    def test_second_opinions_are_averaged_so_a_disagreement_goes_to_a_person(self):
        for one, two, decision in ((0.95, 0.30, "review"), (0.90, 0.02, "review"), (0.95, 0.90, "flagged"),
                                   (0.60, 0.10, "clear")):
            with self.subTest(one=one, two=two):
                engine = Engine(ByRed(answer=0.9), [ByRed(answer=one), ByRed(side=96, answer=two, categories=("nsfw",))])
                result = engine.scan(saved(drawing()))
                self.assertEqual(result.decision, decision)
                self.assertEqual(result.second_scores, {"nsfw": round((one + two) / 2, 4), "gore": 0.0})

    def test_only_models_that_know_the_category_are_asked(self):
        gore, nsfw = ByRed(answer=0.9, categories=("gore", "nsfw")), ByRed(answer=0.0, categories=("nsfw",))
        first = ByRed()
        first.classify = lambda picture: {"gore": 0.92, "nsfw": 0.0}
        gore.classify = lambda picture: {"gore": 0.95, "nsfw": 0.0}
        result = Engine(first, [nsfw, gore]).scan(saved(drawing()))
        self.assertEqual((result.decision, result.category, nsfw.calls), ("flagged", "gore", 0))

    def test_suspicions_past_the_last_second_look_go_to_a_person(self):
        frames = saved(*[drawing(seed) for seed in range(5)])
        calm = ByRed(answer=0.1)
        result = Engine(ByRed(answer=0.9), [calm]).scan(frames)
        self.assertEqual((calm.calls, result.decision, result.category, result.confidence, result.decided_by),
                         (3, "review", "nsfw", 0.9, "first"))
        self.assertEqual(Engine(ByRed(answer=0.9), [calm]).scan(saved(drawing(1), drawing(2))).decision, "clear")

    def test_a_category_without_a_second_model_is_still_flagged_after_the_last_look(self):
        first = ByRed()
        first.classify = lambda picture: {"nsfw": 0.96, "gore": 0.91}
        result = Engine(first, [ByRed(answer=0.1, categories=("nsfw",))]).scan(saved(*[drawing(seed) for seed in range(5)]))
        self.assertEqual((result.decision, result.category), ("flagged", "gore"))

    def test_a_second_model_that_breaks_is_left_out(self):
        class Broken(ByRed):
            def classify(self, picture):
                raise ModelUnavailable("It broke.")

        for others, decision, by in (([Broken()], "review", "first"), ([Broken(), ByRed(answer=0.1)], "clear", "second")):
            with self.subTest(decision=decision), self.assertLogs("federal", "WARNING"):
                result = Engine(ByRed(answer=0.9), others).scan(saved(drawing()))
                self.assertEqual((result.decision, result.decided_by), (decision, by))

    def test_each_category_has_its_own_thresholds(self):
        limits = Thresholds.read({"nsfw": {"flag": 0.6, "certain": 0.6}})
        self.assertEqual((limits.nsfw, limits.gore), (Level(0.5, 0.6, 0.6), Thresholds().gore))
        self.assertEqual(Engine(ByRed(answer=0.65)).scan(saved(drawing()), thresholds=limits).decision, "flagged")
        for wrong in ({"other": {}}, {"nsfw": {"flag": 2}}, {"nsfw": {"flag": "1"}}, {"nsfw": {"flag": True}},
                      {"nsfw": {"unsure": 0.9}}, {"nsfw": {"flag": float("nan")}}, [], {"nsfw": 1}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                Thresholds.read(wrong)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.now = 2_000_000_000
        self.store = Store(":memory:", clock=lambda: self.now)
        self.addCleanup(self.store.close)
        self.engine = Engine(ByRed(), store=self.store)

    def test_a_dismissed_picture_is_not_flagged_again_even_resized(self):
        first = self.engine.scan(saved(red()), "a")
        self.assertTrue(self.engine.review("a", first.id, False))
        for copy in (saved(red()), saved(red().resize((200, 150))), saved(red(), kind="JPEG", quality=70)):
            result = self.engine.scan(copy, "a")
            self.assertEqual((result.decision, result.decided_by), ("clear", "person"))
        self.assertEqual(self.engine.scan(saved(red()), "b").decision, "flagged")  # Another server decides for itself.

    def test_nothing_can_be_added_to_a_dismissed_animation(self):
        frames = [drawing(1), red()]
        self.engine.review("a", self.engine.scan(saved(*frames), "a").id, False)
        self.assertEqual(self.engine.scan(saved(*frames), "a").decision, "clear")
        other = red().transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        self.assertEqual(self.engine.scan(saved(*frames, other), "a").decision, "flagged")

    def test_a_confirmed_picture_is_recognised_inside_an_animation(self):
        self.engine.review("a", self.engine.scan(saved(red()), "a").id, True)
        self.engine.first.answer = 0.0
        result = self.engine.scan(saved(drawing(1, (240, 180)), red().resize((240, 180))), "a")
        self.assertEqual((result.decision, result.category, result.decided_by), ("flagged", "nsfw", "person"))
        self.assertEqual(self.engine.scan(saved(drawing(1), drawing(2)), "a").decision, "clear")

    def test_blank_pictures_never_match_each_other(self):
        blank = saved(Image.new("RGB", (100, 100), (250, 0, 0)))
        self.engine.review("a", self.engine.scan(blank, "a").id, False)
        self.assertEqual(self.engine.scan(blank, "a").decision, "clear")  # Exactly the same file.
        self.assertEqual(self.engine.scan(saved(Image.new("RGB", (100, 100), (255, 0, 0))), "a").decision, "flagged")

    def test_changing_a_decision_corrects_the_counts(self):
        name = self.engine.scan(saved(red()), "a").id
        for correct in (True, True, False):
            self.engine.review("a", name, correct)
        stats = self.store.stats("a")
        self.assertEqual((stats["confirmed"], stats["dismissed"], stats["correct_flags"]), (0, 1, 0.0))
        self.assertFalse(self.engine.review("b", name, True))

    def test_changing_a_decision_on_another_day_corrects_the_first_day(self):
        name = self.engine.scan(saved(red()), "a").id
        self.engine.review("a", name, True)
        self.now += 3 * 86_400
        for correct, share in ((False, 0.0), (True, 1.0), (False, 0.0)):
            self.engine.review("a", name, correct)
            today, week, total = (self.store.stats("a", days) for days in (1, 7, None))
            self.assertEqual((today["confirmed"], today["dismissed"], today["correct_flags"]), (0, 0, None))
            for stats in (week, total):
                self.assertEqual((stats["confirmed"], stats["dismissed"], stats["correct_flags"]),
                                 (int(correct), int(not correct), share))
        self.assertGreaterEqual(self.store.db.execute("SELECT MIN(amount) FROM counts").fetchone()[0], 0)

    def test_an_exact_repeat_keeps_what_was_known_without_opening_it_again(self):
        for frames, place in ((40, 7), (3, 1)):
            moving = [drawing(seed) for seed in range(frames)]
            moving[place] = red(size=(320, 240))
            data = saved(*moving)
            scope = f"with-{frames}"
            first = self.engine.scan(data, scope)
            for correct, frame in ((True, place), (False, None)):
                self.engine.review(scope, first.id, correct)
                with patch.object(pictures, "read", side_effect=AssertionError("It was opened again.")):
                    again = self.engine.scan(data, scope)
                self.assertEqual((again.frames, again.complete, again.frame, again.decided_by),
                                 (frames, first.complete, frame, "person"))
                self.assertEqual(again.decision, "flagged" if correct else "clear")

    def test_a_dismissal_does_not_clear_the_part_of_a_copy_that_was_not_covered(self):
        frames = [red(size=(96, 72)), *[drawing(seed, (96, 72)) for seed in range(80)]]
        data = saved(*frames)
        self.engine.review("a", self.engine.scan(data, "a").id, False)
        self.assertEqual(self.engine.scan(data, "a").decision, "clear")  # Somebody saw this very file.
        copy = self.engine.scan(data + b"!", "a")
        self.assertEqual((copy.decision, copy.decided_by, copy.complete), ("incomplete", "person", False))

    def test_a_database_from_the_version_before_still_works_in_both_directions(self):
        with TemporaryDirectory() as folder:
            path, data = Path(folder) / "old.db", saved(red(), drawing(1))
            store = Store(path, clock=lambda: self.now)
            engine = Engine(ByRed(), store=store)
            name = engine.scan(data, "a").id
            engine.review("a", name, True)
            with store.db:
                store.db.execute("DROP TABLE details")
            store.close()
            self.now += 86_400
            store = Store(path, clock=lambda: self.now)
            engine = Engine(ByRed(), store=store)
            self.assertEqual(engine.scan(data, "a").frames, 2)
            with patch.object(pictures, "read", side_effect=AssertionError("It was opened again.")):
                self.assertEqual(engine.scan(data, "a").frames, 2)
            engine.review("a", name, False)
            self.assertEqual((store.stats("a")["confirmed"], store.stats("a")["dismissed"]), (0, 1))
            self.assertEqual(store.stats("a", 1)["confirmed"], 0)
            with store.db:  # How the version before saves one.
                store.db.execute("INSERT INTO pictures VALUES ('x', 'a', x'00', x'', x'', 'nsfw', NULL, ?)", (self.now,))
            self.assertTrue(store.review("a", "x", True))
            store.close()

    def test_details_go_when_their_picture_does(self):
        one, two = (self.engine.scan(saved(red()), scope).id for scope in ("a", "b"))
        self.store.forget("a")
        self.assertEqual((self.store.about(one), self.store.about(two)), (None, (1, True, 0)))
        self.now += 91 * 86_400
        self.store.tidy()
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM details").fetchone(), (0,))

    def test_a_decision_can_be_changed_when_the_picture_comes_back(self):
        name = self.engine.scan(saved(red()), "a").id
        for correct, decision in ((True, "flagged"), (False, "clear"), (True, "flagged")):
            self.engine.review("a", name, correct)
            for copy in (saved(red()), saved(red().resize((200, 150)))):
                again = self.engine.scan(copy, "a")
                self.assertEqual((again.decision, again.id), (decision, name))

    def test_old_fingerprints_and_days_are_forgotten_but_totals_stay(self):
        self.engine.review("a", self.engine.scan(saved(red()), "a").id, False)
        self.now += 91 * 86_400
        self.store.tidy()
        self.assertIsNone(self.store.stats("a", days=90)["average_ms"])
        self.assertEqual(self.store.stats("a")["scanned"], 1)
        self.assertEqual(self.engine.scan(saved(red()), "a").decision, "flagged")

    def test_fingerprints_expire_even_if_nothing_else_is_flagged(self):
        name = self.engine.scan(saved(red()), "a").id
        self.now += 91 * 86_400
        self.engine.scan(saved(drawing()), "a")
        self.assertFalse(self.engine.review("a", name, True))

    def test_it_can_share_a_database_without_touching_the_rest(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "shared.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE pictures (mine TEXT)")
                db.execute("INSERT INTO pictures VALUES ('kept')")
                db.execute("PRAGMA user_version = 7")
            store = Store(path, prefix="federal_", journal="delete")
            engine = Engine(ByRed(), store=store)
            self.assertTrue(engine.review("a", engine.scan(saved(red()), "a").id, False))
            self.assertEqual((store.stats("a")["dismissed"], store.forget("a")), (1, 1))
            store.close()
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT * FROM pictures").fetchall(), [("kept",)])
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (7,))
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        for wrong in ({"prefix": "a b"}, {"prefix": "x;"}, {"journal": "off"}):
            with self.assertRaises(ValueError):
                Store(":memory:", **wrong)

    def test_forgetting_a_scope_removes_everything_about_it(self):
        for scope in ("a", "b"):
            self.engine.scan(saved(red()), scope)
        self.assertEqual(self.store.forget("a"), 1)
        self.assertEqual((self.store.stats("a")["scanned"], self.store.stats("b")["scanned"]), (0, 1))
