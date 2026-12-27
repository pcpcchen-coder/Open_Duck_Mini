> [繁體中文](d-photo.md) | [English](d-photo.en.md)

# Protocol proposal (line D): `photo` — one picture when the user asks the duck to look

Status: **written into the schema following the reviews by lines A and B** (the [protocol README](../README.en.md#one-picture-in-a-conversation-2026-12-26-no-version-bump) is authoritative for fields, reasons and time limits; this file keeps the reasoning and the interface inside the duck). Both ends are written and off by default; the real processes of both ends were connected on a Mac; the camera picture, the body, the cyan ring and the vision backend were all mock ([record of 2026-12-26](../../docs/validation/photo-e2e-mac-2026-12-26.md), Traditional Chinese). Nothing has run on the Pi, the real camera has never been opened for this, only one synthetic picture has been sent to the real cloud model, it has not been tried by voice, and it cannot be used yet. Date: 2026-12-26. Proposed by: line D (duck-side perception).
For the decision and privacy, see [ADR-0039](../../docs/adr/ADR-0039-look-and-tell-photo.md) (Chinese). On 2026-12-26 the user decided that this kind of picture may be sent to the cloud model used for the conversation.

## 1. Why the protocol has to change

The [protocol README](../README.en.md) currently says "Audio and video do not travel as duck-link JSON messages". This proposal makes an exception for one case: a **single** picture that the user asks for out loud in a conversation started by the wake word. Voice, video and continuous images still do not use duck-link.

## 2. What is added

Additions only, under the version rules in the [README](../README.en.md); `protocol_version` stays `"0.1"`.

### 2.1 `hello.photo: true` (duck, optional)

This duck accepts the `photo` command and the feature switch is on. Nous sends it **only to a duck that carries this field**; without it Nous does not offer the looking tool.

### 2.2 Command `photo` (Nous → duck)

```json
{"type": "command", "action": "photo", "request_id": "r_0123456789", "ttl_ms": 5000, "params": {"want": "photo"}}
```

| `want` | Meaning |
|---|---|
| `open` | Only open the camera |
| `photo` | Take a new picture; open the camera first if it is closed |
| `close` | Close the camera |

- The `ack` comes back at once and only means the **request was accepted**, not that a picture was taken. It does not wait because taking one can need several seconds.
- Not a conversation started by the wake word: `rejected`, `not_present`.
- Other rejections use `not_allowed` with a `cause`: `photo_pending`, `photo_limit`, `conversation_too_long` (no longer sent by duckd as of 2026-12-28). The duck also rejects it during a spoken move, navigation or an errand, or while the tracks are moving.
- `close` gets only an `ack`, with no `photo` message afterwards.

### 2.3 New message type `photo` (duck → Nous)

After an accepted `open` or `photo`, **at most one**:

```json
{"type": "photo", "request_id": "r_0123456789", "want": "photo", "ok": true, "mock": false,
 "jpeg_b64": "…", "width": 640, "height": 360, "age_s": 0.05, "luma": 141.2, "chroma": 23.4}
```

```json
{"type": "photo", "request_id": "r_0123456789", "want": "photo", "ok": false, "mock": false, "reason": "eyes_down"}
```

| Field | Meaning |
|---|---|
| `jpeg_b64` | One JPEG from the left eye, at most 44,000 bytes (58,668 characters in base64). Required when `want` is `photo` and `ok` is `true`; not allowed otherwise |
| `age_s` | Seconds from exposure to hand-over to duckd; clocks are not compared across machines |
| `luma`, `chroma` | Mean brightness and mean colour difference of the whole picture (0–255). Used to say "too dark" or "I cannot tell colours" |
| `reason` | Required when `ok` is `false`: `privacy`, `busy`, `mission`, `eyes_down`, `ring_not_shown`, `no_camera`, `timeout`, `too_large`, `cancelled`, `moving`, `internal` |

`ok: true` for `want: open` means the camera is open **and the cyan ring is already lit**. Only then may Nous say "it's open".

## 3. Why not in `ack` or `event`

Both places would keep the picture:

- duckd remembers recent `ack`s and answers a repeated `request_id` with the same one. A picture in there would stay in memory and be sent again.
- The Nous hub hands every `event` to all listeners and records the events it has seen.

A separate type can go only to whoever asked and be dropped after use. For `photo` messages both ends must:

- write no file, and keep them out of logs, traces and diagnostic observation records;
- **keep the content out of error messages when validation fails.** Line A tried it: when `jpeg_b64` is too long, the first 160 characters of the error message are picture data. Record only the field name and the rule, with a test on each end;
- drop them on disconnect, without sending them later.

Places that are easy to miss (found by line B):

| Place | Requirement |
|---|---|
| The first 40 characters of each delegated task in Nous's `nous.log` | No picture; line B says AIOS #191 already logs only the character count for duck calls |
| Upstream error messages when the cloud fails | Return only the kind of error, not its text |
| The transcript: sent to the duck terminal page, kept in memory until the call ends, and its latest 8 entries go to the cloud model with later delegated tasks | Text descriptions only |
| Tool results, and output held while a delegated task runs | Text only |
| Python's `JSONDecodeError.doc`, jsonschema's `ValidationError`, and uncaught exceptions that reach the journal | Catch them; record only the kind and the field name |

**What a program cannot guarantee**: crash reports and memory swap files may keep picture data; neither end can rule this out.

## 4. Confirmation semantics

| Case | Tool result |
|---|---|
| `ok: true` received | `confirmed`; with `mock: true`, say that it is a simulated picture |
| `ok: false` with `timeout`, `too_large` or `internal` | `failed` (tried without success) |
| `ok: false` with any other reason (including `cancelled` and `moving`) | `refused`, and say why |
| No `photo` message within 15 seconds, counted from receiving the `ack` | `unknown`: say that no picture arrived. **The model must not guess** |

duckd has a result within 12 seconds at most (3 for the head to settle, 8 for the picture, 1 spare); the other 3 are for transfer. After a timeout Nous sends `close` and drops a picture that arrives late. The real transfer time of about 59 KB has not been measured.

How the user's words map: "open the camera" sends `open`, and Nous says it is open only on success; "what do you see" sends `photo`.

## 5. What an old peer does

- Old Nous: never sends the `photo` command, so it never receives a `photo` message. It ignores `hello.photo`.
- Old duck: its `hello` has no `photo`, so Nous does not send the command. If it did, duckd would fail validation and answer `rejected`, `invalid`.
- No safety decision reads any of the new fields.

## 6. Inside the duck: duckd and the camera service

This is not part of duck-link; it is here for line A to check. The camera service half is written ([`photo.py`](../../robot/perception/duck_perception/photo.py), unit tests).

**duckd's `status` gains a `photo`**, absent when there is no conversation or the feature is off:

```json
{"photo": {"session": "ph_7f3a", "req": 3, "want": "photo", "expires_in_s": 4.2}}
```

- `session`: one per conversation; letters, digits, `_` and `-`, at most 64 characters.
- `req`: goes up by 1 for each accepted `open` or `photo`, starting at 1. The camera service handles each number once.
- `expires_in_s`: duckd keeps it above 0 during the conversation. **When the conversation ends or `close` arrives, duckd removes the whole `photo`** and the camera closes at once. A later request in the same conversation needs a new `session` or a larger `req`.
- duckd uses `core.local_conversation()` to decide whether there is a conversation, and also checks `presence`: the former has a 30-second tail, during which no picture may be taken. When the conversation ends or the link drops, `photo` is removed at once.
- **duckd is responsible for the head being still**: it puts the request in `status` only once the head has settled, and keeps the head still until there is a result. After 3 seconds of waiting the picture is taken anyway.

**The result goes to the same socket**:

```json
{"cmd": "photo-result", "session": "ph_7f3a", "req": 3, "want": "photo", "ok": true, "mock": false, "jpeg_b64": "…"}
```

- The fields match §2.3, plus `quality` (the JPEG quality, not to be sent on). duckd finds the `request_id` from `session` and `req`.
- duckd answers `{"ok": true}` within 2 seconds when it takes the result (`DELIVER_TIMEOUT_S` in the camera service). duckd receives it under its own small lock and does not wait for the control loop's main lock. For one that does not match, it answers `ok: false` and drops the picture.
- duckd needs its own timeout (12 seconds): when the camera service is not running there is no reply at all, and duckd has to send `ok: false`, `timeout` itself.

**The camera service reports "ready to take a picture" every 2 seconds** on the same socket (both sides are written to this format):

```json
{"cmd": "photo-ready", "ready": true, "mock": false}
```

```json
{"cmd": "photo-ready", "ready": false, "mock": false, "reason": "privacy"}
```

- Sent only with `--photo`. `reason` is one of `privacy`, `busy`, `no_camera`.
- `ready: true` only means that the service is running, the settings allow it and the camera is plugged in. The eyes and the cyan ring can be checked only once the camera is open, so they are not reported here; duckd knows about navigation missions itself, so those are not reported either.
- After 5 seconds without one, duckd treats the service as absent and answers `no_camera` at once instead of waiting 12 seconds. With `ready: false` it answers the given `reason` at once.
- A `photo-result` without a picture may leave out `mock`; duckd then uses the value from the latest `photo-ready`. **With a picture it is required**: without it the result is invalid and Nous receives `internal`.

## 7. Replies from each line

1. **Line A** (2026-12-26, passed on by the integration line): §6 works; one frame per picture preferred. The reasons, time limits, `cause` values and the still head above follow line A's conclusions. "At most 20 per conversation" and "no pictures after 10 minutes of conversation" were set by line A, not decided by the user. 2026-12-28: the number can now be set on the settings page (default 20), and the 10-minute rule was removed.
2. **Line B** (2026-12-26, passed on by the integration line): the new message type works; agrees with line A's reasons, `cause` values and time limits. The table in §3 and the mapping in §4 follow line B's comments. The whole Nous tool has a 35-second limit, including 10 for looking at the picture.
