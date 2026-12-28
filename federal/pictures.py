"""Opening pictures safely, choosing which frames of an animation to check, and fingerprinting them."""

import time
from dataclasses import dataclass, field
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps

FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
MAX_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 40_000_000  # In one frame.
MAX_SIDE = 12_000
MAX_FRAMES = 2_000
MAX_TOTAL_PIXELS = 500_000_000  # Across every frame of an animation.
MAX_SECONDS = 20.0
KEEP = 24  # The most frames of one animation that are sent to a model.
BACKGROUND = (49, 51, 56)  # Shown through clear pixels, so colours hidden under them can't fool the model.

SAME = 6.0  # Frames closer than this look the same, so one check covers both.
LOOSE = 40.0  # Past this, the frames that were kept no longer stand for the ones that weren't.
PRINT = 80  # Bytes in one frame's fingerprint: 32 of shape, then 48 of colour.
# How far a copy may drift. Resized and recompressed copies measured up to 18 bits, and different pictures at least 56.
SHAPE_BITS, COLOUR_STEP = 24, 26


class UnreadablePicture(ValueError):
    pass


@dataclass
class Frame:
    index: int
    tiny: np.ndarray
    print: bytes
    views: dict  # Model input side -> RGB picture of that size.


@dataclass
class Picture:
    frames: list = field(default_factory=list)
    total: int = 0
    complete: bool = True  # False if part of an animation wasn't covered.


def flatten(image):
    if image.has_transparency_data:
        clear = image.convert("RGBA")
        solid = Image.new("RGB", clear.size, BACKGROUND)
        solid.paste(clear, mask=clear)
        return solid
    return image.convert("RGB")


def differences(tiny, others):
    """How different a frame looks from each of the others, from 0 to 255. It's the quarter that changed most, so a
    small picture appearing in a corner isn't averaged away."""
    cells = np.abs(tiny.astype(np.int16) - np.stack(others)).max(axis=3).reshape(len(others), 256)
    return np.partition(cells, 192, axis=1)[:, 192:].mean(axis=1)


def fingerprint(picture, tiny):
    grey = np.asarray(picture.convert("L").resize((17, 16), Image.Resampling.BOX), dtype=np.int16)
    shape = np.packbits(grey[:, 1:] > grey[:, :-1] + 2)
    colour = tiny.reshape(4, 4, 4, 4, 3).mean(axis=(1, 3)).astype(np.uint8)
    return shape.tobytes() + colour.tobytes()


def alike(prints, known):
    """A table of which fingerprints (rows) match which known ones (columns)."""
    one = np.frombuffer(prints, np.uint8).reshape(-1, 1, PRINT)
    two = np.frombuffer(known, np.uint8).reshape(1, -1, PRINT)
    bits = np.bitwise_count(one[..., :32] ^ two[..., :32]).sum(axis=2, dtype=np.int32)
    colour = np.abs(one[..., 32:].astype(np.int16) - two[..., 32:]).max(axis=2)
    # A nearly blank frame has almost no shape, so it would match other blank ones that differ in the details.
    detailed = np.bitwise_count(one[..., :32]).sum(axis=2, dtype=np.int32) >= 24
    return (bits <= SHAPE_BITS) & (colour <= COLOUR_STEP) & detailed


class Spread:
    """Keeps the frames that differ most from each other, without holding the whole animation in memory.

    Each new-looking frame is kept. When there's one too many, the newer of the closest two is dropped, and a
    frame then has to differ by at least that much to count as new.
    """

    def __init__(self, sides, most=KEEP):
        self.sides, self.most, self.gap, self.kept = sides, most, SAME, []
        self.table = np.full((most + 1, most + 1), np.inf)  # How far each kept frame is from the ones before it.

    def add(self, index, picture):
        tiny = np.asarray(picture.resize((16, 16), Image.Resampling.BOX))
        count = len(self.kept)
        if count:
            away = differences(tiny, [frame.tiny for frame in self.kept])
            if away.min() <= self.gap:
                return
            self.table[count, :count] = away
        views = {side: picture.resize((side, side), Image.Resampling.BILINEAR) for side in self.sides}
        self.kept.append(Frame(index, tiny, fingerprint(picture, tiny), views))
        if len(self.kept) > self.most:
            newer = int(self.table.argmin()) // len(self.table)
            self.gap = float(self.table[newer].min())
            del self.kept[newer]
            left = [at for at in range(self.most + 1) if at != newer]
            self.table[:self.most, :self.most] = self.table[np.ix_(left, left)]
            self.table[self.most] = np.inf


def check_size(image):
    width, height = image.size
    if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
        raise UnreadablePicture("The picture has too many pixels.")
    return width * height


def read(data, sides=(224,), *, clock=time.monotonic):
    """The frames worth checking. Raises UnreadablePicture if it isn't a picture, or is too big to open safely."""
    if len(data) > MAX_BYTES:
        raise UnreadablePicture("The file is too large.")
    result, spread, started = Picture(), Spread(sides), clock()
    try:
        with Image.open(BytesIO(data), formats=FORMATS) as image:
            pixels = check_size(image)
            moving = getattr(image, "is_animated", False)
            if image.format == "JPEG":
                image.draft("RGB", (2 * max(sides), 2 * max(sides)))  # Much faster than opening it full size.
            while True:
                spread.add(result.total, flatten(image) if moving else flatten(ImageOps.exif_transpose(image)))
                result.total += 1
                if not moving:
                    break
                if (result.total >= MAX_FRAMES or pixels * (result.total + 1) > MAX_TOTAL_PIXELS
                        or clock() - started > MAX_SECONDS):
                    result.complete = result.total >= image.n_frames
                    break
                try:
                    image.seek(result.total)
                except EOFError:
                    break
    except UnreadablePicture:
        raise
    except Image.DecompressionBombError:
        raise UnreadablePicture("The picture has too many pixels.") from None
    except (OSError, ValueError, SyntaxError, IndexError) as problem:
        if not result.total:
            raise UnreadablePicture("That isn't a PNG, JPEG, WebP or GIF that can be opened.") from problem
        result.complete = False  # Damaged part way through. Check the frames that did open.
    result.frames = spread.kept
    result.complete = result.complete and spread.gap <= LOOSE
    return result
