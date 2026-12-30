> [繁體中文](f-projector.md) | [English](f-projector.en.md)

# Protocol proposal (line F): `show`, `show_off` — projecting a picture on the floor

Status: **the fields are now in the schema and the [README](../README.en.md#projecting-a-picture-on-the-floor-2026-12-30-no-version-bump), which is authoritative**; only the interface for the Nous side stays here. The duckd side is in place (off by default, unit tests only); the Nous side is not done. Date: 2026-12-30. For the design and the reasons, see [ADR-0040](../../docs/adr/ADR-0040-floor-projector.md) (Chinese).

It only adds, per the [version rule](../README.en.md#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21); `protocol_version` stays `"0.1"`.

## 1–5. Fields

Moved to the [projecting section of the README](../README.en.md#projecting-a-picture-on-the-floor-2026-12-30-no-version-bump). Differences from the proposal of the morning of 2026-12-30, after review by line B and the integration line:

- `state.projector` has `request_id` and `power_off_failed`.
- The `ack` of `show_off`: `applied.on: false` if it was already off; otherwise a later `state` confirms it.
- New `cause` values `unsupported_char`, `renderer_missing`, `font_missing` and `bad_content`.
- Text length is in Unicode code points, with samples shared by both ends.

## 6. Tool interface for line B

A separate flag on the Nous side, off by default. The names follow the existing tools.

| Tool | effect | Parameters |
|---|---|---|
| `app.duck.show` | reversible_write | `kind`, `title`, `lines`, `icon`; the program inserts the picture, **the model never writes base64 itself** |
| `app.duck.show_off` | reversible_write | None |

| Status | When |
|---|---|
| `confirmed` | `show`: a `show_result` with `ok: true` arrived. `show_off`: the `ack` carries `applied.on: false`, `state.projector.on` became `false`, or `show_ended` arrived. `data` must note "the picture was sent; whether light reached the floor is unknown" |
| `refused` | The `ack` is `rejected`, or the duck has no `hello.projector` |
| `failed` | A `show_result` with `ok: false`; or there is no connection and the command was not sent |
| `unconfirmed` | `accepted`, but no result: the warm-up is longer than Nous is willing to wait (about 50 seconds at most), a timeout or a disconnect. Look at `state.projector` later |
| `unknown` | Sent, but no `ack` |

- In the tool, `lines` is one string separated by newlines (Nous parameters do not support arrays); the program splits it before sending.
- The tool description must say: no emoji, use `icon` for a symbol; the text limits come from `hello.projector.card`.
- When `state.projector.power_off_failed` is `true`, say only that "the picture is off, but the projector could not be switched off".
- With `mock: true`, say that it is simulated.
- It **may say** "I sent the picture to the projector"; it **must not say** "it is on the floor now".
- Line B decides where pictures come from (given by the user, generated, taken by the duck). Pictures taken by the duck have their own rules (ADR-0039), and this new path does not loosen them.

## 7. Privacy

- Neither end writes `title`, `lines` or `jpeg_b64` to a file, a log or a trace; only the kind, size and seconds are recorded.
- A failed format check may record only the field name and the rule, **never the value of the field**; both ends need a test for this.
