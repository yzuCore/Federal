<img src="media/federal-banner.png" alt="Federal" width="560">

Federal checks pictures and GIFs for NSFW and graphic content. It runs entirely on your own machine: no picture is
sent anywhere or saved.

Despite the logo, it has nothing to do with any government. It's made for [Actualic](https://actualic.net/), but it
doesn't need it. Use it from Python, over HTTP or from the command line.

- **Whole animations.** Every frame of a GIF, animated WebP or APNG is looked at, and the ones that differ are checked.
- **Second opinions.** Two larger models decide when the first one isn't sure. If they disagree, it's left to a person.
- **Separate thresholds** for NSFW and graphic content.
- **It learns from people.** Dismiss a flag and that picture isn't flagged again, even resized or recompressed.
- **Counts that last.** See how much was scanned and how often flags were right.

Federal makes mistakes, like any model. Use it to bring pictures to a person, not to punish anyone by itself.

## Start

You need Python 3.12 or newer.

```
python -m pip install .
federal install
federal scan picture.png party.gif my-folder
```

`federal install` downloads three models (213 MB together) and checks they're exactly the pinned files. For the
smallest setup, use `federal install small` (13 MB) and go without second opinions.

## From Python

```python
from federal import Engine, Store

engine = Engine.installed(Store("federal.db"))
result = engine.scan(data, scope="my-server")  # data is the file's bytes

if result.decision in ("flagged", "review"):
    print(result.category, result.confidence, result.id)
elif result.decision == "incomplete":
    print("Nothing found, but part of it wasn't covered.")

engine.review("my-server", result.id, correct=False)  # Someone looked, and it was fine.
```

A **scope** is whatever should keep its own decisions and counts, such as one Discord server. Leave it out to save
nothing. Everything blocks, so in async code use `asyncio.to_thread(engine.scan, data, scope)`.

`engine.status()` says whether the models really work: `operational`, `degraded` (a second model is broken, so the
rest carry on without it) or `unavailable`.

An `Engine` checks pictures in your own process, where nothing can stop one that hangs. `IsolatedEngine` uses separate
ones, stops them after 40 seconds and replaces any that crash:

```python
from federal.isolation import IsolatedEngine, ScanFailed

engine = IsolatedEngine(Store("federal.db"))
```

It raises `ScanFailed` when a picture couldn't be checked, or `ScanTimedOut`, which is one kind of it. The HTTP API
always works this way. It's for accidents and damaged files, not a sandbox against attackers.

To use it from another program or language, see [the HTTP API](docs/API.md).

## How it decides

| First model's score | What happens |
|---|---|
| Below `unsure` | Clear |
| From `unsure` to `certain` | The other models are asked, and their average decides: `flag` or above is flagged, and below `unsure` is clear. In between, or if one of them is sure by itself, it's `review` |
| `certain` or above | Flagged |

In an animation, the three most suspicious frames get a second opinion. If those are cleared but others were suspicious
too, it's `review`. It's also `review` if every model that was asked broke.

Only models that know the category are asked. If none are installed, `flag` is the line. The defaults are starting
points. Adjust them with your own counts.

| | unsure | flag | certain |
|---|---|---|---|
| `nsfw` | 0.50 | 0.85 | 0.97 |
| `gore` | 0.70 | 0.90 | 0.98 |

```python
from federal import Level, Thresholds

engine.scan(data, thresholds=Thresholds(nsfw=Level(0.4, 0.8, 0.95)))
```

## How well it does

Measured on 27 December 2026 with harmless pictures only: 117 wallpapers, logos and screenshots, and 1,872 crops,
blurred and tinted copies of them.

- The first model was never certain about any of them. It was unsure about 72 of the altered copies.
- Second opinions cleared 61 of those, sent 10 to review and wrongly flagged 1, a close-up of glossy orange shapes.
- `large` by itself wrongly flagged 10, which is why there are two.

Most of the 72 came from a handful of pictures, so treat this as a rough guide. How much harmful content Federal
misses hasn't been measured here. The first two models' author reports 97.8% and 98.2% overall accuracy, and says
graphic content was rare in what they learned from, so expect `gore` to be the weaker of the two.

Each check takes about 20 ms with the first model, and about half a second more for a second opinion (one desktop
processor core, plus the time to open the file). Python with all three models loaded uses about 450 MB of memory, or
about 100 MB with only the first. The HTTP API needs that for each process that checks pictures: one normally, and a
second when two pictures arrive at once. `--workers 1` keeps it to one.

## Animations

Frames that look the same are checked once. If more than 24 look different, Federal keeps the 24 that best cover the
whole animation. `complete` is false when that wasn't enough, or when the file was damaged or took too long to open.
If nothing was found in an animation like that, the decision is `incomplete` instead of `clear`.

Videos aren't supported.

## What it saves

Only with a scope, and only on your machine:

- **Fingerprints of flagged pictures**, to recognise them again. A fingerprint is a SHA-256 of the file and 80 bytes
  per checked frame describing its rough shape and colours. Deleted after 90 days, or past 1,000 per scope.
- **How many frames each flagged picture has**, whether they were all covered, and the day it was reviewed.
- **Counts**, by day for 90 days and as a total.

To use a database you already have, give the tables a prefix: `Store("my.db", prefix="federal_")`.

`store.forget(scope)` deletes everything about a scope. If you run Federal for other people, mention this in your
privacy policy.

## Settings

| Variable | What it is | Normally |
|---|---|---|
| `FEDERAL_MODELS` | Folder for the models | `~/.federal/models` |
| `FEDERAL_DATA` | The database used by `serve` and `stats` | `~/.federal/federal.db` |
| `FEDERAL_TOKEN` | The API's token, 32 characters or more | None, and the API won't start without it |

## Models

| Name | Model | Size | Licence |
|---|---|---|---|
| `small` (first look) | [image-safety-classifier-xs](https://huggingface.co/OwenElliott/image-safety-classifier-xs) | 13 MB | MIT |
| `large` (second opinion) | [image-safety-classifier-l](https://huggingface.co/OwenElliott/image-safety-classifier-l) | 111 MB | MIT |
| `independent` (second opinion) | [vit-base-nsfw-detector](https://huggingface.co/AdamCodd/vit-base-nsfw-detector) | 89 MB | Apache 2.0 |

`independent` comes from someone else, so it tends to make different mistakes. It doesn't cover graphic content, so
only `large` is asked about that. To choose, install only the ones you want or pass `second=("large",)` to
`Engine.installed`.

## In Actualic

Actualic has its own copy of the engine in `security/federal`, without the server and command line. After committing a change here:

```
python tools/copy_to_actualic.py ../Actualic
```

`--check` says whether the copy matches, and changes nothing.

## Tests

```
python -m unittest
```

They use made-up pictures and a stand-in model, so nothing has to be downloaded. A few more run on the real models
if they're installed.

## Licence

Federal's code is under the [Apache License 2.0](LICENSE). You can use, change and share it, including commercially, as long as you keep the licence and [NOTICE](NOTICE) and say what you changed. The Federal name and logos aren't included.

The models have their own licences, listed above.
