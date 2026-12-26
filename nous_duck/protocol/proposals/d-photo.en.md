> [繁體中文](d-photo.md) | [English](d-photo.en.md)

# Protocol proposal (line D): `photo` — one picture when the user asks the duck to look

Status: **proposal**; the schema has not been changed and neither end implements it. Date: 2026-12-26. Proposed by: line D (duck-side perception).
For the decision and privacy, see [ADR-0039](../../docs/adr/ADR-0039-look-and-tell-photo.md) (Chinese). **Where the picture may go has not been decided**; this must not be enabled before that.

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
- The previous request has no result yet: `rejected`, `not_allowed` with `cause: photo_pending` (`busy_mission` does not apply).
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
| `reason` | Required when `ok` is `false`: `privacy`, `busy`, `mission`, `eyes_down`, `ring_not_shown`, `no_camera`, `timeout`, `too_large`, `internal` |

`ok: true` for `want: open` means the camera is open **and the cyan ring is already lit**. Only then may Nous say "it's open".

## 3. Why not in `ack` or `event`

Both places would keep the picture:

- duckd remembers recent `ack`s and answers a repeated `request_id` with the same one. A picture in there would stay in memory and be sent again.
- The Nous hub hands every `event` to all listeners and records the events it has seen.

A separate type can go only to whoever asked and be dropped after use. For `photo` messages both ends must:

- write no file, and keep them out of logs, traces and diagnostic observation records;
- **keep the content out of error messages when validation fails.** Some validators print the whole field;
- drop them on disconnect, without sending them later.

## 4. Confirmation semantics

| Case | Tool result |
|---|---|
| `ok: true` received | `confirmed` |
| `ok: false` received | `refused`, and say why |
| No `photo` message within 12 seconds of the `ack` | `unknown`: say that no picture arrived. **The model must not guess** |

The duck has a result within 8 seconds at most; the other 4 are for transfer.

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
- The existing `core.local_conversation()` can decide whether there is a conversation. It has a 30-second tail; to close as soon as the conversation ends, also check `presence`.

**The result goes to the same socket**:

```json
{"cmd": "photo-result", "session": "ph_7f3a", "req": 3, "want": "photo", "ok": true, "mock": false, "jpeg_b64": "…"}
```

- The fields match §2.3, plus `quality` (the JPEG quality, not to be sent on). duckd finds the `request_id` from `session` and `req`.
- duckd answers `{"ok": true}` within 0.5 seconds when it takes the result. For one that does not match, it answers `ok: false` and drops the picture.
- duckd needs its own timeout (9 seconds suggested): when the camera service is not running there is no reply at all, and duckd has to send `ok: false`, `timeout` itself.

## 7. To be confirmed by each line

1. **Line A**: whether §6 works; whether a frame of about 59 KB affects heartbeats or the control loop; one frame per picture or chunks (trade-offs in [ADR-0039 §4.2](../../docs/adr/ADR-0039-look-and-tell-photo.md#42-大小)).
2. **Line B**: whether a new message type works; whether §3 misses any place that keeps records; whether 12 seconds is enough.
3. Only after agreement: change `schemas/`, add valid and invalid examples, then change both ends.
