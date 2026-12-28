# HTTP API

Start it with a token of at least 32 characters:

```
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Put that in the `FEDERAL_TOKEN` environment variable, then run `federal serve`. It listens on
`http://127.0.0.1:8791`, which only this machine can reach. It has no encryption of its own, so don't open it to the
internet. To use it from another machine, go through a private network or an HTTPS proxy.

Every request needs `Authorization: Bearer <token>`. Every answer is JSON.

## Check a picture

`POST /v1/scan`

Send the file's bytes as the body (PNG, JPEG, WebP or GIF, up to 25 MB). Federal never opens links.

| In the address | |
|---|---|
| `scope` | Optional. Uses and saves that scope's fingerprints and counts. 1 to 64 letters, numbers, or `_ . : -` |
| `thresholds` | Optional JSON, such as `{"nsfw": {"unsure": 0.4, "flag": 0.8, "certain": 0.95}}`. Anything left out keeps its default |

```
curl --data-binary @party.gif -H "Authorization: Bearer $FEDERAL_TOKEN" "http://127.0.0.1:8791/v1/scan?scope=my-server"
```

```json
{
  "decision": "flagged",
  "category": "nsfw",
  "confidence": 0.9931,
  "decided_by": "first",
  "scores": {"gore": 0.0012, "nsfw": 0.9931},
  "second_scores": null,
  "frame": 37,
  "frames": 60,
  "frames_checked": 9,
  "complete": true,
  "id": "9f2c51d07be3a846",
  "ms": 212.4
}
```

| Field | |
|---|---|
| `decision` | `clear`, `flagged`, `review` when a suspicion couldn't be settled, or `incomplete` when nothing was found but part of an animation wasn't covered |
| `category` | `nsfw`, `gore`, or null when nothing was found |
| `confidence` | The score behind the decision, or null |
| `decided_by` | `first` for the first model, `second` for the second opinion, or `person` for an earlier review of the same picture |
| `scores`, `second_scores` | The highest score per category from the first model, and from the average of the others. `second_scores` is null if they weren't asked |
| `frame` | The frame the decision is about, counting from 0. Null when nothing was found, or it was recognised as a copy |
| `frames`, `frames_checked` | How many frames there are, and how many the first model checked this time. A picture that's recognised isn't checked again, so that's 0 |
| `complete` | False if part of an animation wasn't covered |
| `id` | For reviews. If a person already decided, it's that decision's id, so it can be changed. Null when nothing was found or it had no scope |
| `ms` | How long it took |

## Say if a flag was right

`POST /v1/reviews/<id>?scope=<scope>` with `{"correct": true}` or `{"correct": false}`

The same picture is then flagged or cleared at once in that scope, and only there. Send it again to change your mind.
That corrects the counts of the day it was first reviewed.

## Counts

`GET /v1/stats`

Add `scope` for one scope, and `days` (1 to 90) for recent ones. These are always there: `scanned`, `flagged`,
`review`, `confirmed`, `dismissed`, `average_ms` and `correct_flags` (the share of reviewed flags that were right, or
null). Others appear once they've happened, such as `flagged_nsfw`, `second_looks`, `second_cleared`, `repeats`,
`incomplete` and `unreadable`.

## Forget a scope

`DELETE /v1/scopes/<scope>` deletes its fingerprints and counts, and returns `{"forgotten": <fingerprints>}`.

## Check it's running

`GET /v1/health`

```json
{"version": "0.3.1", "ready": true, "state": "operational", "second_models": 2, "problems": []}
```

Each model has been loaded and tried, so this says whether they work and not only whether they're installed.

| `state` | |
|---|---|
| `operational` | Every installed model works |
| `degraded` | The first model works, but one that gives second opinions doesn't. Pictures are still checked without it |
| `unavailable` | The first model is missing or broken, so nothing can be checked. `ready` is false |

`second_models` is how many second models work, and `problems` says what's wrong in words. While every worker is busy,
you get the last answer.

## Errors

Errors look like `{"error": "busy", "message": "Too many pictures are being checked. Try again shortly."}`.

| Status | `error` | |
|---|---|---|
| 400 | `bad_scope`, `bad_thresholds`, `bad_days`, `bad_review`, `cut_short` | Something in the request is wrong |
| 401 | `unauthorised` | The token is missing or wrong |
| 404 | `not_found`, `unknown_picture` | Wrong address, or an id this scope doesn't know |
| 411, 413 | `length_required`, `too_large` | The body has no length, or is too big |
| 422 | `unreadable` | It isn't a picture Federal can open safely |
| 500 | `check_failed`, `internal` | The check crashed, or something else went wrong. The log says where |
| 503 | `busy`, `model_unavailable` | Try again shortly, or see what `/v1/health` says about the models |
| 504 | `timed_out` | The picture took more than 40 seconds, so it was stopped |

After `check_failed` or `timed_out` it isn't known whether the picture is safe. Federal carries on with the next one.
The log has the kind of error and the line of code, never pictures, scopes or messages from the file.

Two pictures are checked at once, each in its own process. Others wait up to 5 seconds before getting `busy`. Change it
with `federal serve --workers 4`, but each one can need 450 MB of memory. On Linux each is also limited to 4 GB of
address space.
