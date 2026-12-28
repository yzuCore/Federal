"""Made-up pictures and a stand-in model. Nothing here needs a real model or real content."""

from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw


def drawing(seed=1, size=(320, 240)):
    """A harmless picture with plenty of blue and green detail and no red."""
    random = np.random.default_rng(seed)
    image = Image.new("RGB", size, (0, 90, 120))
    draw = ImageDraw.Draw(image)
    for _ in range(25):
        x, y = int(random.integers(size[0])), int(random.integers(size[1]))
        wide, tall = (int(value) for value in random.integers(15, 90, 2))
        draw.ellipse((x, y, x + wide, y + tall), fill=(0, *(int(value) for value in random.integers(0, 255, 2))))
    return image


def red(amount=1.0, size=(320, 240)):
    """What the stand-in model calls NSFW, this strongly. The dark stripes give it a shape to fingerprint."""
    image = Image.new("RGB", size, (round(255 * amount), 0, 0))
    draw = ImageDraw.Draw(image)
    for at in range(0, size[0], 40):
        draw.polygon([(at, 0), (at + 12, 0), (at + 30, size[1]), (at + 18, size[1])], fill=(round(255 * amount), 60, 0))
    return image


def saved(*frames, kind=None, **options):
    file, kind = BytesIO(), kind or ("GIF" if len(frames) > 1 else "PNG")
    if len(frames) > 1:
        options = {"save_all": True, "append_images": frames[1:], "duration": 40, "loop": 0} | options
    frames[0].save(file, kind, **options)
    return file.getvalue()


class ByRed:
    """Scores NSFW by how red a picture is."""

    def __init__(self, side=224, categories=("nsfw", "gore"), answer=None):
        self.side, self.categories, self.answer, self.calls = side, categories, answer, 0

    def available(self):
        return True

    def problem(self):
        return None

    def classify(self, picture):
        assert picture.size == (self.side, self.side)
        self.calls += 1
        score = self.answer if self.answer is not None else float(np.asarray(picture)[..., 0].mean() / 255)
        return {category: score if category == "nsfw" else 0.0 for category in self.categories}
