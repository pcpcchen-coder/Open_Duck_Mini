> [繁體中文](voice-move-mapping-proposal.md) | [English](voice-move-mapping-proposal.en.md)

# Proposal: mapping voice commands ↔ duck moves (configurable on the settings page)

Status: **proposal, not implemented; on 2026-11-29 the user agreed to follow the recommendations for the three items in §5** (their words: "照建議走", "go with the recommendations"). Date: 2026-11-29. It changes the duck-link protocol, AIOS, duckd and the settings page.

## 1. Why

The user wants to say "duck, look up", "duck, look left", "duck, nod" during a conversation and have the duck do it, and wants "which phrase maps to which move" to be configurable on a web page (2026-11-29).

The real-hardware diagnosis on the same day ([validation record](../../docs/validation/duck-voice-command-diagnosis-2026-11-29.md)):
- The tools are in fact given to the model, and for "look up" the model did call `app.duck.look`.
- But the head did not tilt up; for the other two sentences the voice model did not delegate at all; and after the first tool call Nous stopped responding.

Today's `look` makes the model choose radians itself, so it has to guess both the direction and the size of "look up"; for "nod" the model has to query `status` first to learn the move names. The user also has nowhere to change the mapping.

## 2. Recommended approach (in one sentence)

**The mapping table lives in the duck's settings** (ADR-0019, single source). One entry = one **named move**: a name, a few phrases the user might say, and the move's content. duckd reports the named moves to Nous; AIOS puts the names and phrases into the model's instructions and tool description; when the model hears a phrase it calls "perform this named move". The move's angles, timing and clamping stay on the duck, and Nous does not send joint angles (ADR-0001).

### 2.1 Why on the duck, not in AIOS (agreeing with the integration line's direction)

- The move content and the safety clamps are already on the duck: only there can the settings page reject illegal angles against the head limits, and only there can a move be tried locally.
- A different Nous, or no Nous at all (the later local short phrases), can use the same table.
- AIOS only needs "name + phrases", not the angles.

### 2.2 Format of one entry (the duck's local settings, not the protocol)

```json
{
  "id": "look_up",
  "label": "抬頭",
  "phrases": ["抬頭", "頭抬起來", "看上面"],
  "enabled": true,
  "builtin": true,
  "steps": [
    { "kind": "pose", "head_pitch_deg": 15, "duration_s": 0.8, "hold_s": 2.0 },
    { "kind": "home", "duration_s": 0.8 }
  ]
}
```

- `id`: lowercase alphanumerics and underscores (same rule as the move library and `gesture` names); built-in entries cannot change `id` and cannot be deleted, only their phrases or content changed, or disabled.
- `phrases`: 1–8 phrases, each 1–20 characters; the same phrase cannot appear in two entries (the settings page blocks it).
- `steps`: 1–6 steps, of three kinds:
  - `pose`: a target head pose (in **degrees**, the unit people read; `neck_pitch_deg`, `head_pitch_deg`, `head_yaw_deg`, `head_roll_deg`, axes not given stay put) plus a time to reach it and a hold time.
  - `gesture`: play a move from the move library (`nod`, `shake`, `tilt`, `look_around`).
  - `home`: return to centre.
- Ranges: the settings page checks against the head limits reported by duckd (currently ±45° left/right, `head_pitch` about −45° to +17°, positive = up, direction not yet confirmed on the real hardware); **out of range is rejected with an explanation, never silently clamped** (ADR-0019 §2.1). duckd clamps again when executing.

Built-in defaults (the angles are **placeholders, to be tuned with the user present**):

| id | Name | Phrases | Content |
|---|---|---|---|
| `look_up` | 抬頭 (look up) | 抬頭、頭抬起來 | pose up 15°, hold 2 s → home |
| `look_down` | 低頭 (look down) | 低頭、看下面 | pose down 20°, hold 2 s → home |
| `look_left` | 看左邊 (look left) | 看左邊、往左看 | pose left 40°, hold 2 s → home |
| `look_right` | 看右邊 (look right) | 看右邊、往右看 | pose right 40°, hold 2 s → home |
| `look_front` | 看前面 (look ahead) | 看前面、看我、回正 | home |
| `nod` | 點頭 (nod) | 點頭、點點頭 | gesture `nod` |
| `shake` | 搖頭 (shake head) | 搖頭 | gesture `shake` |
| `tilt` | 歪頭 (tilt head) | 歪頭 | gesture `tilt` |

## 3. What each of the three parts changes

### 3.1 duck-link protocol (B line writes the proposal; schema first, with a version bump)

v0 gains two fields; an older end that ignores them still works:
- `hello` gains `moves` (moved during implementation from `hello.capabilities` to the top level of `hello`, next to `gestures`; inside `capabilities` it would make a 0.1 validator reject the whole message, see the [protocol README](../../protocol/README.en.md)): `[{ "name": "look_up", "label": "抬頭", "phrases": ["抬頭", …] }]`, listing only `enabled` entries.
- ~~A new event `moves_changed`~~: changed during implementation to **re-sending `hello` when the mapping changes** (no reconnect needed). A new event and a version bump would first need version negotiation: today both ends refuse a version they do not know (duckd dropping `heartbeat` makes it stop), so there is no version bump; see the [protocol README](../../protocol/README.en.md).
- **Execution reuses `gesture`**: `gesture`'s `name` can be a move-library name or a named move's `id` (one shared name space; the settings page blocks duplicates). That way AIOS needs no new tool, and the Dispatcher and readback rules stay the same.

### 3.2 AIOS / `nous_adapter` (B line, behind `NOUS_DUCK`)

1. **The voice model's instructions** gain a duck rule (only while the duck is connected): "you now live in a duck body; when the user asks the duck to move, always delegate, never say on your own that you cannot or that it is done", listing the named moves' names and phrases.
2. `app.duck.gesture`'s tool description is **generated dynamically from the `moves` reported by the duck** (names, phrases), so the model does not need to query `status` first. This needs the integration layer to support "a tool description can change with the connection state", a small change in the AIOS integration layer.
3. Reporting as before: only when the `gesture_done` event arrives is it `confirmed`; head not engaged → `unsupported`, and the model says so truthfully.
4. The integration layer's log records the duck commands' parameters (only move names and angles, never the conversation).
5. Fix what the diagnosis found: after the first tool call Nous stopped responding (reproduce first).

### 3.3 duckd (A line)

1. Read the mapping table (a new part of `duck_settings`, see 3.4), validate it and turn it into playable moves; `hello` carries `moves`, and when the table changes re-send `hello`.
2. When `gesture` receives a named move's `id`, play it by its `steps`, with clamping and speed limits as in the existing safety arbiter.
3. **`look` and named moves must not be overridden by a presence state change**: until the hold time ends, the conversation idle motion and turning toward sound must not take the head (the likely reason "look up" was overridden in the diagnosis).
4. Confirm the sign of `head_pitch` on the real hardware and write it into a validation record.
5. Add "try" to the local control interface (`{"cmd": "try_move", "id": …}`, or carrying an entry that has not been saved yet), for the settings page.

### 3.4 Settings page (E line)

1. A new "voice moves" section: a list where each entry can be added, edited, deleted (built-ins can only be disabled) and tried.
2. It needs a new editing widget: **a list you can add to and remove from** (the phrase list, the step list). Today's schema only has single-value items, so either `duck_settings` gains a "list" kind of item, or the table is stored in `~/duck/settings/moves.json` and validated separately; the latter is recommended, in the §2.2 format, still with history versions and a change log.
3. Angle input uses a slider plus a number, ranged by the head limits reported by duckd; out of range cannot be saved.
4. **Try**: an explicit button; pressing it moves the head. If the head is not engaged, duckd briefly engages it and releases it after playing (decided in §5); if engaging fails (e.g. during an emergency stop, or a servo does not respond) it **will not move**, and the page shows the reason truthfully instead of showing success.
5. Duplicates (phrase or `id`) are blocked, naming the conflicting entry.

## 4. The other route: the duck recognising "duck, look up" locally

**Recommended for later, not now.** Reasons:
- The route through Nous does not work yet (none of the problems above are fixed); fix it first, and only then do we know whether its latency is really not good enough.
- The current wake engine is designed for one wake word; every extra fixed phrase needs another model or another set of thresholds, and false triggers for short Chinese phrases need their own measurement (especially with the TV on).
- The phrases would have to be fixed, which conflicts with "phrases you can configure yourself".

Later we can evaluate it for just a few phrases (e.g. "duck, stop", "duck, look at me"); the `phrases` format does not need to change.

## 5. Decisions (the user, 2026-11-29: go with the recommendations)

1. When trying a move with the head not engaged: only show "will not move", or let the try briefly engage the head itself (release after playing)? **Decision: briefly engage** (release after playing), because the user is right there at the settings page.
2. Should the built-in moves' angles be tuned with the user present before they go into the defaults? **Decision: yes**, tune them with the user present first, then put them into the defaults.
3. The protocol field names `moves` / `moves_changed`, and sharing the name space with `gesture`. **Decision: as in §3.1.**

## 6. Order

1. ~~The user and the integration line confirm this proposal.~~ Confirmed by the user on 2026-11-29.
2. B line: the protocol proposal and schema version bump (one PR).
3. A line (duckd) and E line (settings page) in parallel; B line does AIOS (a separate AIOS PR).
4. With the user present: tune the built-in angles, try the three sentences, write a record.
