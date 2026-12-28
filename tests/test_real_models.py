"""The downloaded models still answer the way they did when they were chosen. Skipped for any that aren't installed.

The picture is Actualic's own wordmark. It's harmless, but the models disagree about it, so a mistake in how pictures
are sized, scaled or read back changes these scores.
"""

import unittest
from pathlib import Path

from federal import Engine, Model
from federal.isolation import IsolatedEngine
from federal.models import SPECS
from federal.pictures import read
from tests.pictures import drawing, saved

WORDMARK = (Path(__file__).parent / "wordmark.png").read_bytes()
SCORES = {"small": {"gore": 0.0396, "nsfw": 0.3337}, "large": {"gore": 0.0660, "nsfw": 0.6521}, "independent": {"nsfw": 0.0049}}


class RealModelTests(unittest.TestCase):
    def test_each_model_gives_the_scores_it_was_chosen_with(self):
        for name in SPECS:
            with self.subTest(model=name):
                model = Model(name)
                if not model.available():
                    self.skipTest(f"The {name} model isn't installed.")
                found = model.classify(read(WORDMARK, (model.side,)).frames[0].views[model.side])
                self.assertEqual(set(found), set(SCORES[name]))
                for category, score in SCORES[name].items():
                    self.assertAlmostEqual(found[category], score, delta=0.02)

    def test_the_usual_setup_clears_harmless_pictures(self):
        engine = Engine.installed()
        if not engine.available():
            self.skipTest("The small model isn't installed.")
        for data in (WORDMARK, saved(drawing()), saved(*[drawing(seed) for seed in range(5)])):
            self.assertEqual(engine.scan(data).decision, "clear")

    def test_the_installed_models_pass_their_own_check_in_a_worker(self):
        if not Model("small").available():
            self.skipTest("The small model isn't installed.")
        engine = IsolatedEngine()
        self.addCleanup(engine.close)
        self.assertEqual(engine.status()["state"], "operational")
        self.assertEqual(engine.scan(WORDMARK).decision, "clear")
