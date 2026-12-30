> [繁體中文](f-projector.md) | [English](f-projector.en.md)

# Protocol proposal (line F): `show`, `show_off` — projecting a picture on the floor

Status: **proposal; neither end is implemented and the schema is unchanged**. Date: 2026-12-30. For the design and the reasons, see [ADR-0040](../../docs/adr/ADR-0040-floor-projector.md) (Chinese).

It only adds, per the [version rule](../README.en.md#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21); `protocol_version` stays `"0.1"`.

## 1. `hello.projector` (duck, optional)

```json
{"status": "degraded", "reason": "light on the floor cannot be read back", "kinds": ["card", "image", "test"],
 "icons": ["info", "check"], "card": {"title_chars": 16, "lines": 4, "line_chars": 24}}
```

- Present means that the duck knows `show` and the feature is switched on in the settings page. Nous sends the commands **only to a duck that has it**. The duck re-sends `hello` when the switch changes.
- `status` means the same as in a `capabilities` item; a simulated screen or power switch is `mock`.
- `icons` lists the usable icon names and `card` the text limits. The duck's values are authoritative; Nous does not hard-code them.

## 2. Commands

### `show`

`params` is a closed object, one of three by `kind`:

| `kind` | Other fields |
|---|---|
| `card` | At least one of `title` and `lines` (array of strings); `icon` is optional |
| `image` | `jpeg_b64`, at most 44,000 bytes (58,668 characters in base64), the same as `photo` |
| `test` | None |

```json
{"type": "command", "action": "show", "request_id": "r_0123456789", "ttl_ms": 5000,
 "params": {"kind": "card", "title": "晚餐", "lines": ["六點半", "記得洗手"], "icon": "info"}}
```

- How long it stays, the rotation and the light or dark background are settings on the duck and are **not in the command**: the settings apply to all content alike.
- The whole message must fit one 64 KiB frame; a larger one closes the connection. Nous scales the picture down before sending it.
- A `show` during projection replaces the picture directly.

### `show_off`

No parameters. It is `accepted` even when the projection is already off.

## 3. `ack`

- For `show`, `accepted` only means that the duck **has started**. It carries `applied.expect_s`: the result comes within this many seconds, warm-up included.
- Rejections:

| `reason` | `cause` | Meaning |
|---|---|---|
| `unsupported` | `projector_disabled` | The feature is off in the settings page |
| `unsupported` | `projector_closed` | duckd is shutting down |
| `hardware_fault` | `hdmi_disconnected` | No device detected on HDMI |
| `hardware_fault` | `hdmi_unknown` | The HDMI status cannot be read |
| `hardware_fault` | `screen_unavailable` | The screen output cannot be opened |
| `invalid` | `too_long` | The text exceeds `hello.projector.card` |
| `invalid` | `unknown_icon` | There is no such icon |
| `invalid` | `bad_image` | The picture cannot be decoded |

`cause` is an open string: for an unknown value, say "I can't project, and I don't know why".

## 4. Events (duck → Nous)

Two names are added to the event list. They are sent only when Nous has sent a `show`; a test picture started from the settings page sends none.

**`show_result`**: **exactly one** for each accepted `show`, with the same `request_id`.

```json
{"type": "event", "event": "show_result", "event_id": "e_1", "request_id": "r_0123456789",
 "data": {"ok": true, "kind": "card", "mock": false, "hdmi": "connected", "power": "unknown"}}
```

`ok: true` means that the contents of the frame memory were checked and HDMI still has a device. When `ok` is `false`, `reason` is one of: `superseded` (replaced by a newer one before it was shown), `cancelled` (switched off before it was shown), `power_failed`, `render_failed`, `screen_write_failed`, `hdmi_disconnected`, `timeout`.

**`show_ended`**: one when the projection is switched off; `request_id` is the last one shown. `reason` is `hold` (the stay time is over), `requested` (Nous asked), `local` (from the settings page), `max_on`, `hdmi_disconnected`, `disabled`, `screen_failed` or `shutdown`. If the power cannot be switched off it carries `data.power_off_failed: true`.

Events are not re-sent after a disconnect; read `state.projector` after reconnecting.

## 5. `state.projector` (optional)

```json
{"ready": false, "reason": "hdmi_disconnected", "on": false, "kind": null, "hdmi": "disconnected", "power": "unknown", "mock": false}
```

- `ready`: whether it can project now. When `false`, `reason` is required, with the same values as the `cause` of an `ack`. It only lets Nous explain why; when the user asks, send `show` anyway and go by the `ack`.
- `on`: whether the duck is projecting, warm-up included. `kind`: what is being shown, or `null`.
- `hdmi`: `connected`, `disconnected` or `unknown`.
- `power`: `on`, `off` or `unknown`. It is `unknown` when the duck does not control the power or cannot read it.

## 6. Tool interface for line B

A separate flag on the Nous side, off by default. The names follow the existing tools.

| Tool | effect | Parameters |
|---|---|---|
| `app.duck.show` | reversible_write | `kind`, `title`, `lines`, `icon`; the program inserts the picture, **the model never writes base64 itself** |
| `app.duck.show_off` | reversible_write | None |

| Status | When |
|---|---|
| `confirmed` | `show`: a `show_result` with `ok: true` arrived. `show_off`: `state.projector.on` became `false`, or `show_ended` arrived. `data` must note "the picture was sent; whether light reached the floor is unknown" |
| `refused` | The `ack` is `rejected`, or the duck has no `hello.projector` |
| `failed` | A `show_result` with `ok: false` |
| `unknown` | No `ack`, or no result within `expect_s` plus 5 seconds after the `ack` |

- With `mock: true`, say that it is simulated.
- It **may say** "I sent the picture to the projector"; it **must not say** "it is on the floor now".
- Line B decides where pictures come from (given by the user, generated, taken by the duck). Pictures taken by the duck have their own rules (ADR-0039), and this new path does not loosen them.

## 7. Privacy

- Neither end writes `title`, `lines` or `jpeg_b64` to a file, a log or a trace; only the kind, size and seconds are recorded.
- A failed format check may record only the field name and the rule, **never the value of the field**; both ends need a test for this.

## 8. Older peers

- An older Nous ignores `hello.projector` and `state.projector` and never sends the commands, so it never receives the two new events.
- An older duckd answers both commands with `rejected`, `invalid` and does nothing.
- It is not in `capabilities`: the item names there are closed, and one more would make an older Nous drop the whole `hello`.
- Safety decisions do not read these fields.
