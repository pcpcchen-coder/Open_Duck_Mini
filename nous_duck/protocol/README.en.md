> [繁體中文](README.md) | [English](README.en.md)

# ② duck-link protocol

Status: **v0 draft usable** (2026-11-25): [`schemas/duck-link.v0.schema.json`](schemas/duck-link.v0.schema.json), valid and invalid examples, and schema tests (level: unit tests). Fields may still change; the privacy policy schema is still planned. For the implementations on both ends see the [companion step tracker](../docs/companion/steps.md) (Traditional Chinese).

## v0 contents (2026-11-25)

| Path | Contents |
|---|---|
| [`schemas/duck-link.v0.schema.json`](schemas/duck-link.v0.schema.json) | One file, six message types: `hello`, `heartbeat`, `command`, `ack`, `state`, `event`; `protocol_version` is fixed at `"0.1"` (the optional `hello.moves` was added on 2026-11-29, see below) |
| [`examples/valid.jsonl`](examples/valid.jsonl), [`examples/invalid.jsonl`](examples/invalid.jsonl) | One message per line; shared by the tests on both ends |
| [`tests/test_schema.py`](tests/test_schema.py) | Every valid example passes and every invalid example is rejected; confirms the protocol has no torque-off, reboot, or offset-writing operations |

```bash
uv run --no-project --with jsonschema --with pytest python -m pytest nous_duck/protocol/tests -q
```

Key points of v0:

- **Transport**: WebSocket text frames, one JSON message per frame. The duck is the client and connects to its own `127.0.0.1:<port>/duck-link`, which an SSH tunnel carries to the Mac's loopback ([ADR-0009](../docs/adr/ADR-0009-duck-link-transport-and-command-bridge.md) §2.1).
- **Lease**: Nous sends a `heartbeat` every 500 ms; after 1.5 s without one the duck stops moving and sends `link_lost`.
- **Commands** (`action`): `settings_get`, `settings_change` (2026-12-04), `status`, `stop`, `resume`, `walk`, `look`, `track`, `gesture`, `express`, `antennas`, `sound`, `presence`, `where`, `places`, `mission_status`, `go_to`, `find_person`, `return_home`, `follow_me`, `wait_here`, `cancel_mission`, `dock_power` (2026-12-24, ADR-0033 proposed), `move` (ADR-0034), `errand_*` (ADR-0035, see [errands](#wake-up-errands-2026-12-24-no-version-bump)), `light` (2026-12-27, see [the duck's lamp](#the-ducks-lamp-2026-12-27-no-version-bump)), `show`, `show_off` (2026-12-30, see [projecting](#projecting-a-picture-on-the-floor-2026-12-30-no-version-bump)).
- **`presence`**: the real state of the Nous voice session (`idle` / `wake` / `listening` / `thinking` / `speaking` / `working` / `error` / `sleeping`); the duck acts it out with its eyes, head, and antennas.
- **`track`**: vision- or sound-linked head (optionally body) following, computed on the duck; Nous only switches it on and off.
- **`capabilities`**: each capability reports `available` / `degraded` / `unsupported` / `mock`. Hardware that is absent or unverified must not be reported as `available`.
- A simulated or mock end must set `mock: true` in `hello` and `state`.

## Version rule: when a change may skip the version bump (written down 2026-12-21)

The rule in [CLAUDE.md](../../CLAUDE.md) is "change the schema first and bump the version". The few "no version bump" changes since v0 were exceptions, each justified only in its own section; this section turns the exception into one rule, and later changes are judged by it.

**Why the version is not bumped for now**: both ends refuse a `protocol_version` they do not know — AIOS closes the connection; duckd drops that message, and a dropped `heartbeat` lets the lease expire so the duck stops. So a version bump needs version negotiation first; until then, bumping the version means old and new ends cannot connect at all.

**Changes that may skip the version bump** ("additions only") must meet all three conditions:

1. **Add only; never change or remove**: only new optional fields, new commands (`action`), new event names, or **new** values in an enum. Existing fields keep their type, meaning, unit and required-or-optional status; existing enum values are not renamed, removed or given a new meaning.
2. **When the old end receives something new, the outcome is only "not done" or "unknown", never a false success**. By location there are three cases:
   - **Locations the old end ignores** (the `hello` level has no `additionalProperties: false`): the new field is ignored and behaviour is unchanged.
   - **Locations where the old end rejects the whole message** (for example `command.params`, or a closed enum such as `ack.reason`): the section must say what happens after the rejection, and it must be one of these two:
     - the sending end checks that the peer supports it before sending (for example `express.until` is sent only to a duck whose `hello` lists `speech_emotions`); or
     - the receiving end drops that message and the result is "unknown", not success. For `ack`: an old Nous fails validation on the new `reason` and drops the whole ack; the command times out waiting for it and the tool result is `unknown` ("The command was sent but the duck did not reply in time. The outcome is unknown; please check the duck."), never success and never "not executed".
   - **Things only the new end sends**: the old end never meets them, but the two conditions above still hold.
3. **Safety does not depend on new fields**: the duck's local safety checks (falls, overheating, low voltage, link loss, keep-out zones, presence checks) are never relaxed because the peer is an old version.

**Every other change needs a version bump** (and version negotiation first): renaming, removing, changing a type or unit, changing the meaning of an existing value, making an optional field required, or turning an open location into a closed one.

**Every "additions only" change must**: add a section below (marked "no version bump" with the date), say what the old end does, add examples to `examples/valid.jsonl` / `invalid.jsonl` with tests, and be recorded in the [change log](#change-log).

## Named moves (2026-11-29, no version bump)

The user configures "what you say → which move" on the duck settings page ([proposal](../nous_adapter/docs/voice-move-mapping-proposal.en.md)). The protocol only gains one field that **older ends ignore**, and `protocol_version` stays `"0.1"`:

- **`hello.moves`** (duck only, optional): the enabled named moves, each carrying only `name`, `label` and `phrases` (what the user may say). **No angles or timing**; those stay on the duck (ADR-0001). It sits next to `gestures`, not inside `capabilities` (each `capabilities` entry means "can it be used", and putting it there would make an older validator reject the whole message).
- **When the mapping changes, the duck re-sends `hello`** (the whole new `moves` and `gestures`), with no reconnect and no new event. AIOS already updates its record from a re-sent `hello` (`server/duck/link.ts`).
- **Execution reuses `gesture`**: `name` can be a move-library name or a named move's `name` (one name space; named moves must also be listed in `gestures`).
- **Character rule for `label` and `phrases`** (2026-11-29): only letters (ASCII, Han, kana, Hangul), digits, the ASCII space and `，、。！？,.!?-`, 1–20 characters (`$defs/move_text`). This text ends up in the instructions Nous gives the model, so all three layers (settings page, schema, AIOS) share one rule and one sample set: [`examples/move-text.json`](examples/move-text.json); for the definition see [proposal §7.1](../nous_adapter/docs/voice-move-mapping-proposal.en.md).
- **Why no version bump**: today both ends refuse a version they do not know: AIOS closes the connection; duckd drops the message, and dropping `heartbeat` makes it stop when the lease expires. A version bump first needs version negotiation, which this change does not need.

The "planned contents" below are the original 2026-11-12 plan, kept as a record; v0 merges command / state / event / mission into one file.

## Changing settings and asking for expressions by voice (2026-12-04, no version bump)

On the duck settings page the user attaches "voice phrases" to settings and eye expressions; Nous hears them and changes the setting or shows the expression ([ADR-0021](../docs/adr/ADR-0021-voice-settings.md), Chinese). Like named moves, only things **older peers ignore** are added; `protocol_version` stays `"0.1"` and nothing goes into `capabilities`:

- **`hello.voice_settings`** (duck only, optional): settings that may be changed by voice, each with `key`, `label`, `type` (`bool`/`number`), `min`/`max`/`step`/`unit` for numbers, and the allowed directions with phrases `directions: [{direction: down|up|off|on, phrases}]`. **No current value.**
- **`hello.voice_expressions`** (duck only, optional): `[{name, label, phrases}]`, e.g. 眼睛給我愛心 → `love`; requested with the existing `express` command (suggested `duration_s: 5`).
- When phrases change the duck re-sends `hello`.
- New command **`settings_change`** `{key, direction, value?}`: no `value` = one `step`. There is no `source`: the duck decides it (`duck_link`). New command **`settings_get`** `{keys?}`: current value, `effective`, who changed it last.
- New ack `reason` **`not_allowed`**: the direction is not allowed (e.g. features that move servos can only be turned off by voice). Loosening privacy returns `privacy`; out of range returns `out_of_range` (never clamped).
- Read-back: an `accepted` ack only means the settings file was written; it is `confirmed` once `settings_get` shows the new value with `effective: true` (ADR-0021 §5).
- `label` and phrases use the same character rule (`$defs/move_text`).

## Speech emotion on the eyes (2026-12-04, no version bump)

While the duck speaks, its eyes follow the emotion of the sentence Nous is saying ([ADR-0023](../docs/adr/ADR-0023-speech-emotion-eyes.md), Chinese). Nous judges the emotion; the duck shows it:

- **`hello.speech_emotions`** (duck only, optional): expressions the duck shows for the emotion of what is being said (each is also in `expressions`). duckd sends `happy`, `joy`, `love`, `sad`, `sorry`, `surprised`, `curious`, `confused`, `proud`, `greeting`, `grumpy`.
- **`express` gains an optional `until: "speech_end"`**: the expression is the emotion of this stretch of speech. The duck keeps it when presence enters `speaking` and returns to the conversation-state expression when it leaves `speaking`; if presence goes anywhere other than `thinking`/`working` before any speech, it is cleared too. `duration_s` is how long the sentence is estimated to take; omitted or above 30 s, the duck uses 30 s.
- **Send `until` only to a duck whose hello lists `speech_emotions` including that expression**: older duckd rejects it (`express` params allow no extra fields).
- An expression that is not a speech emotion returns `unsupported` with `until`. Read-back is unchanged: `confirmed` once `state.expression` shows it.

## Wait time after wake (2026-12-04, no version bump)

The user sets "how long the duck waits for you to start speaking after it wakes" on the duck settings page (`audio.wake_silence_s`, 10–60 s, default 10). Nous does the timing (`no_voice` in the duck terminal page); the duck only passes the value on. As before, only a field **older peers ignore** is added and `protocol_version` stays `"0.1"`:

- **`hello.wake_silence_s`** (either side, optional, integer 10–60):
  - **From the duck**: the seconds the user set. When it changes on the settings page, duckd re-sends `hello` within about 1 s (the same way as when the move list changes); it is also sent on every reconnect. Absent from the duck: Nous uses its own default (10).
  - **From Nous**: the seconds it is **using now** (read-back). After a duck `hello` with a different value, Nous uses it from the **next wake** (a call in progress keeps its value) and re-sends its own `hello` with the new value. Absent from Nous: Nous does not support this setting.
- **When it counts as applied**: the settings page shows "applied" only when the value Nous reports equals the value the duck sent. When Nous is not connected, does not report the field (older version), or reports a different value, the page shows that reason instead.
- **Privacy cost**: the longer the wait, the longer microphone audio from a false wake is sent to Nous; the settings page description says so.

## Sending the duck somewhere at home by voice: ack reasons (2026-12-21, no version bump)

[ADR-0032](../docs/adr/ADR-0032-voice-go-to-attended.md): the user, next to the duck, says the wake word and tells it "go to <place>" or "go home". When `go_to` / `return_home` is rejected, the user needs to hear **why**, and the old `ack.reason` enum cannot tell the cases apart. Following the [version rule](#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21) above, 10 values are only **added** to `$defs/reason`; `protocol_version` stays `"0.1"`.

**Principle** (set by the integration line on 2026-12-21): reuse an existing value only when the meaning is truly the same; every case where the user should hear something different gets its own new value. The exact duckd / tapgo code goes in `ack.detail` (plain text for people reading logs; Nous **never picks its words from it**). No private `data.code` convention. The tables below are settled by lines A, B and C together (lines A and C both agreed on 2026-12-21).

New values:

| `reason` | When | What the user hears | Exact codes (in `detail`) |
|---|---|---|---|
| `not_present` | Presence check failed: not a conversation started by the duck's own wake word, no presence in it, or lease not OK. (Older duckd versions also included "more than 10 minutes since the wake"; removed 2026-12-28) | Call it with the wake word next to the duck and it will go | `not_present` |
| `voice_not_listening` | The stop phrase cannot be heard right now (duck-voice not listening). duckd does not check this at ack time today; it only appears after setting off, as `mission_failed`; the value stays available for acks | The duck cannot hear "stop" right now, so it will not set off | `voice_not_listening` |
| `no_path` | Cannot get there, or cannot stand there | It cannot get there from here | `no_path`, `unknown_area`, `not_standable`, `outside_map`, `blocked_goal` |
| `forbidden` | The destination is in or too close to a keep-out zone | That is a keep-out zone | `forbidden` |
| `too_far_distance` | The path is longer than the distance limit (10 m) | Too far, beyond the distance it can go | `too_far_distance` |
| `too_far_uncertain` | Odometry only; the position estimate would go bad on the way (σ limit 0.30 m) | Too far; it would lose track of where it is | `too_far_uncertain` |
| `dock_not_installed` | Docking is not switched on yet (duckd was started without `--dock-installed`; it is turned on only after docking is verified on the real duck): `return_home` is rejected outright and the duck does not go to the spot in front of the dock (the user's decision on 2026-12-21, ADR-0032 §2.4) | The dock isn't set up yet, so I can't go back and charge by myself | `dock_not_installed` |
| `no_dock` | No dock position has been set in the console | There is no dock on the map | `no_dock` |
| `already_there` | Already at the destination (except docking: being in front of the dock does not count, it still turns and backs in) | It is already there | `already_here` |
| `cancelled` | Nous sent `stop` while `tapgo check` was still running, so this one request was cancelled by the later stop (unlike `paused`, which is the duck's current state; voice missions ignore it, and the next request can go ahead) | You just said stop, so it won't set off this time | `cancelled` |

Existing values reused (same meaning):

| Existing `reason` | Exact codes (in `detail`) |
|---|---|
| `busy_mission` | `busy` |
| `controller_active` | `operator_driving` |
| `not_localized` | `pose_unknown`, `pose_stale`, `not_localized` |
| `unknown_name` | `unknown_place` |
| `unsupported` | `navigation_off` |
| `low_battery` | `low_voltage` |
| `hardware_fault` | `voltage_unknown`, `throttled`, `head_not_engaged` |
| `estop_latched` | `estop` |
| `internal` | `check_failed`, `check_timeout`, `lock_unreadable`, `duckd_unreachable`, `usage` (tapgo argument error) |

- **An old Nous receiving a new value**: fails schema validation and drops the whole ack; the command times out waiting for it and the tool result is `unknown`, never success. An old duckd never sends the new values.
- **Failures after setting off** (`mission_failed`) use `event.reason`, which is already an open name format and is not affected by this table. `reason` carries the navigation or duckd code directly: navigation (`FAIL_REASONS` in `duck_nav/navigator.py`) has `door_closed`, `lost`, `blocked`, `forbidden`, `timeout`, `fell`, `cancelled`, `dock_failed`, `undock_failed` (added 2026-12-24: driving off the dock hit its time limit, `data.detail: undock_timeout`, `data.moved_m`; deliberately not `dock_failed`); duckd (`duckd/voice_mission.py`) has `announce_timeout` (the announcement did not finish within 10 s, so it did not set off; a `data.announce_timeout: true` flag of the same name also appears on later end events), `nav_start_failed` (`tapgo run` could not be started), `mission_not_started`, `conversation_ended`, `voice_not_listening`, `nav_exited`, `nav_bad_output`. The list is illustrative: codes added later are still in name format; the finer cause is in `data.cause` or `data.detail` (for example the stop phrase: `cancelled` + `data.cause: local_voice`).
- **The two `cancelled` are different**: the ack's `reason: cancelled` = this one `go_to` / `return_home` was cancelled by `stop` during the route check, so it was **not accepted, has no `mission_id`, and the duck did not move**; the event `mission_failed` with `reason: cancelled` = a mission that was accepted and set off was cancelled (stop phrase, console, Nous's `cancel_mission`), with the finer cause in `data.cause`. Nous tells them apart by message type (ack or event), so they never mix.
- **Confirming the dock** (ADR-0033 §6, 2026-12-24): when the confirmation window opens after the duck has stopped, **one** `mission_progress` is sent with `data` carrying `phase: "dock_confirm"`, `attempt` and `window_s` (no `phase_change`); any other progress during the window, `mission_failed` and `mission_status` all have `phase: docking`, so each `dock_confirm` means one new window. Nous starts its extra reads only from this `mission_progress`. Once confirmed, `docked` carries `data.signal: "dock_plug"` and `mission_done` carries `data.docked: true` and `data.charging_signal: "dock_plug"`. `data.dock_confirm` is a per-attempt record for debugging only. Unit tests and mocks only, no hardware.
- A phase-change `mission_progress` carries `data.phase_change: true`, and `data.phase` is the public name (ADR-0032 §4.3).
- **The ack comes late**: duckd waits for `tapgo check` to finish before answering accepted / rejected, usually 1–3 s and at most about 20 s (the check timeout). Nous must wait longer than that for the `go_to` / `return_home` ack, and longer than `ttl_ms`. duckd checks `ttl_ms` when it receives the command, before handling it (`expired`); how long the check runs does not matter.
- Phases after acceptance: ack `accepted` + `mission_id`, then `mission_progress {phase: "announcing", place}`; `departing` comes only after Nous has spoken the announcement.

## Dock plug and power report (2026-12-24, no version bump, ADR-0033 proposed)

[ADR-0033](../docs/adr/ADR-0033-dock-plug-charging-and-power-report.md) (Traditional Chinese; **proposed, not adopted**): the dock's power adapter is plugged into a smart plug. Nous reads that plug's power from the home's smart-home hub, decides whether the dock is supplying power, and tells the duck; the duck also puts what it can measure about its power into `state`, so Nous can give a full report. The plug does meter power (confirmed by the user on 2026-12-24); whether the hub reads it over the LAN or through the cloud is still open, and both paths are supported. The duck side was implemented on 2026-12-24 (ADR-0033 batch 2, unit tests only, never connected to a real Nous or plug); the plug watcher on the Nous side is separate work. Per the [version rule](#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21) this is additive only, and `protocol_version` stays `"0.1"`:

- **`hello.dock_power: true`** (duck only, optional): the duck accepts `dock_power`. **Nous sends it only to a duck whose hello carries it.**
- **New command `dock_power`** (Nous → duck, about every 10 s and immediately on every change).
  - **Not a motion command**: the duck accepts it in every mode, including `paused`, `estop`, `controller_active`, head parked, the rest period and during a voice mission. It does not count as control, does not renew the lease, does not change `control_source`, and is never answered with `busy_mission` because a mission is running.
  - `ttl_ms` follows the usual command rule: if the duck starts handling it later than that, it answers `expired`. This is separate from how old the reading is (`reading_age_s`); Nous should send 5000.
  - The params are a closed object:
  - `state`: `drawing` (plug on, power at or above the charging threshold), `idle` (plug on, power below the idle threshold), `plug_off` (the plug's switch is off, so the dock has no power), `foreign_load` (above what a 5 V 3 A adapter can draw, so something else is on that plug), `unknown` (no usable reading).
  - `watts`, `plug_on`, `source` (`lan` / `cloud`). Send `source` whenever the path of the reading is known, including with `unknown`; without it the source counts as unknown (ADR-0033 §4.1).
  - `valid_s` (10–900): how many seconds, counted from when the hub received the reading, Nous considers it current. Required unless `state` is `unknown`. Nous sets it from the path: short for LAN polling (provisionally 90), longer for sparse cloud readings (provisionally 360; the hub reads the cloud in the background at most once every 300 s).
  - `evidence_age_s` (optional, added in the 2026-12-24 revision): the age of the **oldest** reading this classification rests on, computed like `reading_age_s`. For `drawing` and `idle` it is the older of the last two consecutive readings (two readings with different reading times; the same reading fetched twice does not count); for `plug_off` and `foreign_load` it is the latest reading. It moves forward as new readings arrive; it is **not** how long ago the state began, and it is never smaller than `reading_age_s`. Return-home uses it to accept only readings taken after the duck stopped (ADR-0033 §6); a report without it means unknown and cannot confirm docking; **do not treat it as 0**. JSON Schema cannot compare two fields: when a report arrives with `evidence_age_s` smaller than `reading_age_s`, the duck still accepts the report but treats this field as absent. Not allowed with `unknown`.
  - **No separate support flag**: from this revision on, `hello.dock_power` also means "understands `evidence_age_s`". A duckd that advertises it must use this version of the schema or later; a duckd with only the previous version must not advertise it. This revision therefore has to merge before the duckd implementation (ADR-0033 batch 2).
  - `reading_age_s`: seconds between the hub receiving this reading and Nous sending the command (on the hub's clock). The duck subtracts it from its own receive time; **no wall-clock comparison across machines**. Required unless `state` is `unknown`, and then it must be a number (not null); with `unknown` it may be null.
  - `why`: required when `state` is `unknown`, forbidden otherwise. Values: `not_configured`, `hub_unreachable`, `hub_error`, `plug_offline`, `stale`, `no_metering`, `no_reading`, `between_thresholds`.
  - There is **no** field for a device ID, a plug name or the hub address: those stay in Nous's local configuration.
  - Every threshold behind the classification is a Nous-side setting and is **provisional and unmeasured**.
- **New `state.battery` fields** (all optional): `reading_age_s`, `alert_level` (`ok` / `warn` / `critical` / null, the duck's local low-battery alert; deliberately not called `level`, because ADR-0012 §8's `level` is the L0–L4 return-home level that does not exist yet), `warn_v`, `refuse_v`, `charging_source` (`dock_plug`; `contacts` is reserved for a future on-duck measurement), `charging_age_s`, `charging_why` (why `charging` is null; see the next item), `dock_power` (the last report: `state`, `watts`, `plug_on`, `source`, `why`, plus `received_age_s`, the seconds since the duck received it; the report's `reading_age_s` is not echoed, the total age of the reading is `charging_age_s`).
  - **Readings at rest** (2027-01-02): `rest_voltage_v` and `rest_reading_age_s`. Sent only while the head is relaxed, the bus is not lent out, and the newest reading was taken at rest; `voltage_v` is absent then (`source` is `none`). They stop as soon as the head is powered.
    - The two fields are **sent together or not at all**. With no reading they are omitted, never null or 0.
    - `rest_reading_age_s` runs until this `state` is sent, like `reading_age_s`; Nous adds the time since it received it. A reading is normally taken about every 3 minutes.
    - An old reading is still sent with its real age and Nous decides: **over 10 minutes counts as unknown**.
  - `charging_why` is an open name string, not a closed enum (the same approach as `event.reason`): it is only explanatory, and one more reason must not make an old Nous drop the whole state. Values known today (examples; more may be added): `not_supported`, `no_report`, `expired`, `plug_unknown`, `foreign_load`, `away_from_dock` (more than 1 m from the dock), `in_mission` (a mission is running, not judged yet), `await_reading` (the duck has moved and is waiting for a reading taken after it stopped). A receiver must treat a value it does not recognise as "reason unknown" and **must not reject the message**.
  - `charging` keeps its meaning, still true / false / null, and **null means unknown, not "not charging"**. When the duck has had no `dock_power` for 30 s or has lost its link to Nous, it is null (`charging_why: expired`).
  - **Stale readings**: when the reading is older than the `valid_s` Nous itself gives, Nous sends `unknown` / `stale`. The duck checks too: even for a `drawing` report, once `charging_age_s` (time since receipt plus `reading_age_s`) exceeds `valid_s`, it treats charging as null (`plug_unknown`).
- **`state.pi_power`** (new, optional, closed object): the Pi 4's own supply flags `undervoltage_now`, `undervoltage_since_boot`, `throttled_now`, `throttled_since_boot`, `raw`, `source`, `age_s`, plus a person-set `supply` (`shared_servo_battery` / `separate_unmetered` / `unknown`). **There is deliberately no voltage field**: a Pi 4 cannot read its 5 V input voltage, only the firmware's under-voltage flags.
- **Events** `charging_started` / `charging_stopped`: `data.signal` gains the value `dock_plug` (`data` was already open; the navigation simulation uses `mock`, and a future on-duck measurement would use `electrical`). No `charging_stopped` is sent when `charging` becomes null.
  - duckd remembers which of the two events it produced last: it sends `charging_stopped` when `charging` becomes false and the last one was `charging_started` (also when it passed through null in between), and does not repeat `charging_started` when the last one already was.
  - **Each event is sent at most once**: it may be lost when the link drops and is not sent again. Whether the duck is charging now always comes from `state.battery.charging`; do not infer it from the events.
  - After a restart duckd counts nothing as sent: two `charging_started` in a row, or a start without a stop, are possible.
  - `charging_stopped` means "now known to have stopped", not the time it stopped. It may arrive tens of seconds after the duck left the dock, while it is driving, so do not describe it as an abnormal interruption.
- **Direction and use**: `dock_power` is Nous telling the duck a fact the plug reported. The duck may use it only as evidence for "charging", shown in `battery.charging`, and **never to relax any check** (ADR-0001: safety and state decisions are made on the duck).
- **Safety never reads these fields** (version rule, condition 3; ADR-0033 §5): low voltage, overheating, link loss and the other protections look only at what the duck measures locally. `warn_v`, `refuse_v` and `alert_level` are a report for Nous only; the duck's local low-voltage decision must not come to depend on the plug reading or on `dock_power` from Nous.

**What an old end does**:
- `hello`, `state` and `state.battery` have no `additionalProperties: false`, so they are positions an old end ignores; every new field is optional, so a message from an old duckd that sends none of them still passes the schema (this matters because AIOS's `server/duck/link.ts` drops messages that fail validation). `state.pi_power` is itself a closed object, but it sits in the open `state` position.
- `dock_power` falls under "the sending end checks that the peer supports it first" (like `express.until`, which is sent only after checking `hello.speech_emotions`): Nous sends it only to a duck whose `hello` carries `dock_power`.
- If an old duckd receives `dock_power` anyway, it fails schema validation (`action` is a closed enum) and answers `ack rejected`, `reason: invalid`. This follows duckd `core.py` `on_text` (v2 97bca39): a command with a `request_id` that fails validation is answered with an ack, not dropped; other messages such as heartbeat are the ones dropped silently.
- A duckd with the new schema but no implementation answers `unsupported`.
- Neither is a false success, and Nous sends the command only to a duck whose `hello` carries `dock_power` anyway.
- An old Nous ignores `hello.dock_power`, the new `state.battery` fields and `state.pi_power` (all of those positions are open).

## Short voice moves and relative head turns (2026-12-24, no version bump)

[ADR-0034](../docs/adr/ADR-0034-voice-control-head-and-tracks.md): the user tells the duck "go forward 10 cm", "turn right 90 degrees", "look a bit more to the right". Following the [version rule](#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21) this only adds; `protocol_version` stays `"0.1"`. Lines A and B agreed the interface on 2026-12-24 (A proposed `move`/`walk_done`, B set the fields); the caps are the user's 2026-12-24 decisions (relayed by the integration line).

- **Command `move`** (new action, closed params): **exactly one** of `distance_m` (straight, forward positive, backward negative) and `turn_deg` (turn in place, counter-clockwise = to the duck's own left positive), never 0; optional `speed_mps` (0–0.12; the duck may go slower, actual value in `applied`).
  - The duck chooses the speed, default `hello.move_limits.speed_mps` (the user chose slow; line A proposes 0.06 m/s, the same as navigation stage 1).
  - Turns are closed loop on the BNO055 heading; straight lines hold heading with the gyro and measure distance with sprocket odometry (slip and skipped teeth are not seen).
  - **Attended only**: the same presence check as voice go_to (`not_present`, see "Sending the duck somewhere at home by voice").
  - **Beyond the caps it is always rejected, never clamped**: `out_of_range` with the cap in `detail`. The schema's ±2 m and ±360° are format bounds only; the real caps are in `hello.move_limits`.
  - While a navigation mission (map tap or voice go_to) runs: `busy_mission` (the user decided on 2026-12-24 to reject; Nous asks "shall I stop first?"). A new `move` cancels a running `move`.
  - Other rejections reuse existing values: `voice_not_listening`, `low_battery`, `hardware_fault`, `controller_active`, `estop_latched`, `fallen`.
  - **Stopping**: the local stop phrase, Nous `stop`, the console, low voltage and the e-stop must all stop it at once.
  - **Result**: ack `accepted` means only "started" and carries **no** `mission_id` (it is not a mission). When done, stopped or failed the duck sends the existing `walk_done` event with the same `request_id`:
    - `data.kind: "move"`, `data.result` is `done`/`stopped`/`failed`;
    - `data.requested` (the asked distance or angle), `data.actual {distance_m, turn_deg}` (odometry and gyro readings), `data.duration_s`;
    - `event.reason` carries the cause (name format, confirmed by line A on 2026-12-24). `stopped`: `local_voice` (stop phrase), `voice_not_listening`, `stop` (Nous stop), `operator` (console), `superseded` (a new `move`). `failed`: `low_voltage`, `imu_lost`, `timeout`, `estop`, `fell`, `hardware_fault`, `tilt` (stopped because the body tilted), `tilt_unknown` (no tilt reading), `not_started` (the tracks could not start, e.g. no calibration file or IMU bias not ready).
    - `reason: low_voltage` comes with `data.cause`: `drive_servo` (the drive servos measured low voltage) or `pi_under_voltage` (the Pi reported under-voltage). Other reasons do not carry it.
    - `data.pi_unmonitored_s` (optional): for how many seconds of this run the Pi's power flags could not be read; absent when there were none. `mission_done` and `mission_failed` of voice missions may carry it too. When it is present, not having stopped does not mean there was no under-voltage.
    - `data.low_voltage_kind` (optional, only on `mission_failed` of `go_to` / `return_home`): when `data.cause` is `low_voltage`, says which kind, `drive_servo` or `pi_under_voltage`. A navigation low-voltage stop is `reason: cancelled` with `data.cause: low_voltage`, unlike `walk_done` (`reason: low_voltage`, with the kind in `data.cause`). Absent when the kind cannot be tied to this run.
    - Note: `data.cause` on mission events is the navigation failure or cancel cause, not the same set of values as this `walk_done` field.
    - Tilt (`tilt`, `tilt_unknown`) only appears from duckd's tilt stop (PR 345 in this repository) onwards. When it blocks a start, the ack is `fallen` (tilted) or `hardware_fault` (no tilt reading), with the exact code in `cause` for `move` or in `detail` for `go_to` and `return_home`. When the exact code is `tilt`, Nous should not say the duck has fallen.
    - A rejection before starting uses the ack `reason`; there is no `walk_done`.
- **`hello.move_limits`** (duck only, optional): `{forward_m, backward_m, turn_deg, speed_mps}`; the user chose 0.5, 0.2, 180, slow. **Listing it means the duck has this function and it is switched on** (whether it can move at this moment is `state.move`, below); Nous refuses beyond the caps itself, saying the cap.
  - A duck with `hello.look_relative: true` knows `move` (both were added in the same version). When such a duck does not list `move_limits`, Nous still sends the command, without checking caps, and lets the duck's ack decide: `unsupported` with `cause: move_disabled` means the switch on the settings page is not turned on yet; `cause: move_not_available` means the tracks or the stop-phrase channel are not running. That is how Nous can say the real cause.
  - To a duck that lists neither field, Nous sends nothing and says it is not supported yet.
- **`state.move`** (added 2026-12-28, optional) `{ready, reason}`: whether a `move` could start now, so that Nous can say in advance why not, e.g. "the direction sensor has no reading for the moment".
  - **It only lets Nous explain the cause; whether the duck moves is still decided by duckd when it receives the command**. `ready: true` does not promise a move. With `ready: false`, when the user asks for a move, Nous still sends `move` and goes by the `ack` (this `state` can be about 1 second old, and at the start of a conversation the head may just be engaging).
  - `ready` is required; `reason` is required when `ready` is `false` and is the first thing in the way; it is left out when `ready` is `true`. No `move` at all means unknown (an older duck), not unable to move.
  - `reason` is a name string, not an enum; for a value it does not know, Nous says "I can't move right now" and does not guess why. Current values:

    | `reason` | Meaning |
    |---|---|
    | `move_not_available`, `move_disabled` | The tracks or the stop-phrase channel are not running; the switch on the settings page is off |
    | `estop_latched`, `fallen` | The emergency stop has not been cleared; the duck has fallen |
    | `low_battery`, `overheat`, `hardware_fault` | Blocked by duckd's local protection (battery too low, too hot, hardware fault) |
    | `head_not_engaged`, `voltage_unknown` | The head has no torque or is being put down; no servo voltage reading |
    | `low_voltage`, `throttled` | Voltage below the start threshold, or the hold after a low-voltage stop while driving; the Pi is under-voltage or throttled, or its flags cannot be read |
    | `tilt`, `tilt_unknown` | The body is tilted; the direction sensor gives no tilt reading |
    | `imu_unavailable`, `imu_bias_not_ready`, `imu_calibration_invalid` | The direction sensor gives no heading; its zero offset has not been estimated yet (needs about 1 second at rest); the calibration file is broken |

  - Relation to `ack`: when `ack.cause` is present it is the same code; otherwise see `ack.reason`. The three `imu_*` codes are the exception: the `ack` has `cause` `not_started`, with the exact code in `detail`.
  - **Not covered**, because it is only known per command: beyond the caps, presence (`not_present`), busy (`busy_mission`, `controller_active`), and whether the stop phrase is being listened for.
- **`look.relative`** (optional): when `true` each joint value is an offset (radians) from the duck's current head target, not an absolute angle. Send only to a duck with `hello.look_relative: true`: older duckd rejects it (`look` params take no extra fields).
- **look `ack.applied`**: always absolute targets (also for `relative`), and optionally `hold_s` (seconds the head stays after arriving before the duck's own head choreography takes over; the user chose 10 s with no turning to the speaker meanwhile, which is a duckd setting, not protocol). With `clamped: true` Nous says plainly "this is as far as it goes".
- **`ack.cause`** (optional, rejected only): a cause finer than `reason`, name format, so Nous can say the real cause instead of "no such capability". E.g. `reason: unsupported` with `cause` `head_not_engaged` (head has no torque), `head_engaging` (auto engage in progress; very short, Nous waits briefly and resends; within 30 s after a failed engage the cause is `head_not_engaged`), `head_releasing` (being put down), `rest_period` (rest hours, not a local-wake conversation). Illustrative; ack is an open object, so older Nous ignores it.
- **Older peers**: older duckd answers `move` or `look.relative` with `rejected invalid` and does not move; Nous only sends them to ducks whose hello lists support anyway (`move_limits` or `look_relative` for `move`, `look_relative` for `relative`). Older Nous ignores the new hello fields, `ack.cause` and `applied.hold_s`; `walk_done` was already in the event list.
- **Safety never relies on the new fields**: presence, voltage, e-stop and the stop phrase are all decided on the duck; without a `move` from Nous nothing moves.

## Low battery event (2026-12-24, no version bump)

The event name `battery_low` already existed; this section defines its `data`. It lets Nous decide whether to say something. **It is not a safety decision**: the duck still handles low-voltage protection locally. The schema does not change (`data` was already an open object).

| Field | Content |
|---|---|
| `level` | `warn` (reached the warning line) or `critical` (a movement was already blocked for low voltage, or the voltage stayed below the safety line) |
| `threshold_v` | The line crossed this time: `state.battery.warn_v` for `warn`, `refuse_v` for `critical` |
| `voltage_v` | The voltage the decision was based on, left out when there is none. For `warn` it is the filtered value of the last 10 seconds. When the servo controller blocks a movement on the spot, `critical` carries the reading at that moment, which may already have risen above the line |
| `reading_age_s` | Age of the latest reading when the event was sent, left out when there is none |
| `source` | Always `servo_bus`: the servo battery only, not the Pi's supply, so it must not be described as the whole duck's charge |

- **Sent once, only when it gets worse**: normal→`warn`, normal→`critical`, `warn`→`critical`. Recovery is not sent; the event can fire again only after the voltage has risen more than 0.15 V above the line and then dropped.
- **Never sent late**: an event that happens while disconnected is not kept. If the voltage is already low when duckd restarts, nothing is sent either: **the first 10 seconds of voltage readings after startup count as the starting state**, so a movement blocked for low voltage in that time is not sent. On connecting, Nous reads `state.battery.alert_level`.
- While the head is relaxed (since 2027-01-02) the duck uses one reading every 3 minutes, and sends the event only when it is not charging and two readings in a row are below the line. `voltage_v` is then that reading, and recovery means rising more than 0.45 V above the line. While the bus is lent out the voltage cannot be read, so no new event fires.
- The `L0`–`L4` levels, margin and time to get home planned in ADR-0012 §8 are not implemented and are not part of this.

### Shutting down because the battery is too low (2027-01-02, no version bump)

When the duck is resting and its battery falls below the shutdown line, it sends `battery_low` once more before shutting down. `level` is `critical`, with two extra optional fields:

| Field | Content |
|---|---|
| `action` | Always `power_off`: the duck is about to shut down its own Pi. Without this field the event is an ordinary low battery notice |
| `action_in_s` | Roughly how many seconds until it does (60 for now). During a conversation it waits longer, at most 5 more minutes |

- `threshold_v` is the shutdown line; `voltage_v` is the latest reading taken at rest.
- It is **a notice, not a request**: the duck does not wait for a reply and shuts down even when disconnected. The connection then drops, and the duck comes back only after a person powers it on again.
- It can be cancelled (the head is powered again, charging starts, the user turns the feature off). **No event is sent for a cancellation**; if the connection is still up after that time, the shutdown did not happen. It is sent once per discharge.
- A duck without permission to shut down never sends an event with `action`.
- A `critical` event without `action` may arrive at the same moment.
- An older Nous does not know `action` and treats the event as an ordinary `critical`.
- During the rest period (23:00–06:00) the duck makes no sound by itself; Nous must not speak through the duck's speaker then either.

## Privacy mode report (2026-12-24, no version bump)

`state` gains an optional field `privacy_mode` so that Nous knows the duck's current privacy mode ([ADR-0006 §2.3](../docs/adr/ADR-0006-privacy-settings.md)). Its first use is whether a conversation next to the duck may use family memory ([ADR-0011 §3.2](../docs/adr/ADR-0011-duck-memory.md)). **The duck side is not implemented**, so the duck does not send this field today: `privacy.mode` on the settings page is still planned. The Nous side is merged into AIOS ([#178](https://github.com/pcpcchen-coder/AIOS/pull/178), [#183](https://github.com/pcpcchen-coder/AIOS/pull/183)) and has only passed unit tests.

**There will be no guest mode** (user decision, 2026-12-24, [ADR-0011 §11.1](../docs/adr/ADR-0011-duck-memory.md#111-2026-12-24-的補充決定) item 14). The field and the value `guest` both stay, with nothing removed and no version bump; the duck will not send `guest`.

| Value (loose to strict) | Memory in conversations next to the duck |
|---|---|
| `normal` | As usual |
| `guest`, `night`, `full` | Neither used nor written, and Nous says so |
| Any other value | Treated as the strictest, `full` |

- **`night` blocks memory.** The user agreed to this rule on 2026-12-24, and loosening it is the user's decision. The original reason was to keep a guest from opening memory by switching to `night` with one sentence; without guest mode it no longer applies.
- **Not an enum.** The format is `name` (lowercase letters, digits and underscores). When a mode is added later, an old Nous does not drop the whole `state` because it fails validation.
- **Field missing, no `state` received yet, or disconnected**: memory works as usual (user decision, 2026-12-24; it used to stay off). If the last value the duck reported was anything other than `normal`, a disconnect does not loosen it and that value still applies.
- **A conversation takes the strictest value it has seen**: once any value other than `normal` appears, memory stays off until the next wake. On the switch, Nous ends a call that already carries memory and starts it again; content already sent to the voice model cannot be taken back.
- **Duck to Nous only.** Nous cannot change the duck's mode with it. Loosening follows ADR-0006 §3.
- **Do not send a mode the duck does not really enforce.** For example, night mode in ADR-0006 also means not walking around on its own and making no sound; until these work, the duck must not report `night`.
- When the mode changes the duck sends an extra `state` at once; on a normal connection Nous knows within about 1 second. If the duck cannot read its own setting it sends `full` (ADR-0006 §3).

## Wake-up errands (2026-12-24, no version bump)

"Go to this room at this time and wake someone" is an errand stored on the duck. duckd watches the clock and decides by itself whether it may set off ([ADR-0035](../docs/adr/ADR-0035-wake-errand-unattended.md) §3, §9, §10, Chinese). The protocol only lets Nous read errands, cancel them, create one on the user's behalf, and report notifications. **There is no "start" command and no command to turn the main switch on.** duckd already stores errands and watches the clock (unit tests only), but neither side has wired up these commands and events yet.

**Check support first**: `hello.errands` (both sides, optional).

- The duck sends `{"max": 50}`: it accepts the commands below. `max` is how many errands that have not ended it keeps; the duck decides it, and 50 is only the current default. Nous sends these commands only to a duck that lists `errands`.
- Nous sends `{}`: it understands the events below. The duck sends these events only to a Nous that lists `errands`.
- Listing it only means the messages are understood, not that the duck can set off now.

**Commands** (none is a motion command; they are accepted while paused or in emergency stop):

| Command | `params` | `ack.data` on success |
|---|---|---|
| `errand_list` | none | `{errands: [errand…], unattended: {enabled, changed_at_ms}}` |
| `errand_create` | `kind` (only `wake` for now), `place` (place ID), `due_at_ms` | `{errand: errand}` |
| `errand_cancel` | `errand_id` | `{errand: errand}` |
| `errand_notice` | `errand_id` | none |
| `errand_unattended_off` | none | `{unattended: {enabled: false, changed_at_ms}}` |

- **`errand_create`** is only for planning by speaking next to the duck. duckd does the presence check (`not_present`). Nous must first say the place and time and hear a clear "yes" before sending it; duckd cannot check whether the user said so. `accepted` means **stored**, not that the duck will certainly set off.
- **`errand_cancel`** works from any terminal, and cancelling twice also counts as success.
  - **`accepted` does not mean cancelled; look at `data.errand.state`.** Only `cancelled` allows Nous to say "cancelled". For an errand already under way, the duck starts stopping only after it receives this, so the answer still says `running`: Nous may only say "I told it to stop", and gives the result once `errand_changed` carries an ended `state`. That result is not always `cancelled`; the duck may just have finished, or detected a tilt while stopping.
  - If no event arrives, say it is not known and check again with `errand_list`; never assume it has stopped.
- **`errand_notice`** means "macOS took the notification for this errand and returned no error". **It does not mean the notification was shown or that anyone saw it.** duckd writes it to its file before answering `accepted`, and answers `accepted` again for repeats. It is only shown on the settings page and **does not affect whether the errand may set off**. Nous sends it again if no answer arrives.
- **`errand_unattended_off`** can only turn the switch off. It also succeeds when the switch is already off. If the duck is on its way to wake someone, it stops where it is, and Nous must say so in its reply; the result of that errand also waits for `errand_changed`.

**Errand fields** (the `data` of `errand_changed` and each entry of `errand_list` are exactly the same):

| Field | Content |
|---|---|
| `errand_id` | Made by the duck. A change voids the old errand and creates a new one, so the ID changes |
| `kind`, `place`, `due_at_ms` | Kind, place ID, planned time (epoch milliseconds) |
| `state` | Not ended: `active`, `preparing`, `running`. Ended: `completed`, `reminded` (when the time came the duck only reminded and did not set off: the main switch was off, or trips to that room have not gone smoothly yet), `failed`, `missed`, `voided`, `cancelled` |
| `source` | `settings_page`, `voice` |
| `notice_accepted` | Optional. Whether the Mac took the notification; omitted for errands made by voice |
| `reason` | Optional. Why it did not end well |

- `kind`, `state`, `source` and `reason` are open names, not enums. **An unknown `state` must be treated as "not known", never as done.**
- **There is no field for a name, a form of address or a note.** Who to wake is stored only on the Nous machine and looked up by place ID.
- `errand_list` always lists every errand that has not ended, and only the most recent ended ones (one frame holds at most 64 KiB). An errand missing from the list is "not known", not done.

**Events**:

- **`errand_changed`**: sent when an errand is added, changes state, or its `notice_accepted` changes.
- **`errand_unattended_changed`**: sent when the main switch changes; `data` is `{enabled, changed_at_ms, reason?}`. The duck may also turn it off by itself, and then adds `reason`.
- Changes during a disconnection are not queued. Each time Nous connects it catches up with `errand_list`, then shows any notifications still due.
- When the main switch is turned on, Nous must show a Mac notification: if `enabled` is `true` and `changed_at_ms` is **different** from the one last notified about, notify once and record it (compare only for difference, not order, so a clock adjustment on the duck does not hide it). With no record, also notify once.

**Rejection causes**: `reason` reuses existing values and the finer cause goes in `cause`.

| `reason` | `cause` | Meaning | What Nous says |
|---|---|---|---|
| `not_allowed` | `errand_duplicate` | The same place already has an errand in the same minute that has not ended; `data.errand_id` names it | "That time is already set", not a failure |
| `not_allowed` | `errand_full` | Too many errands that have not ended | The list is full; cancel some first |
| `not_allowed` | `errand_clock_unsynced` | The duck's clock is not synchronised yet | The duck does not know the time yet; try again shortly |
| `out_of_range` | `errand_too_far` | Too far ahead (the current limit is 30 days) | That is too far ahead to plan |
| `out_of_range` | `errand_past` | The time has already passed | That time has already passed |
| `forbidden` | `room_not_allowed` | The room is set to keep the duck out. `forbidden` without a `cause` still means a keep-out zone on the map. **This room setting is still planned (ADR-0006) and does not exist on the duck, so it is not sent for now** | That room is set to keep me out |
| `unknown_name` | `errand_unknown` | No such errand | I cannot find that plan |
| `unknown_name` | `errand_closed` | The errand has already ended (cancelling a cancelled one again does not count) | That plan has already ended |
| `internal` | `store_write_failed` | The duck cannot write its file. What actually happened depends on the command; see the table below | See the table below; never just "it failed" |
| `internal` | `store_unreadable` | The duck cannot read its errand file. **Nothing was done**, and it will not set off | I cannot read the plans right now. For cancelling or switching off, never say "I told it to stop"; when `errand_list` is refused this way, never say "there are no plans" |
| `internal` | `map_unreadable` | The duck cannot read the map, so it does not know the places | I cannot read the map right now |
| `internal` | `places_loading` | The duck is still reading the place list. The errand was not stored; Nous waits a second or two and sends it again with a new `request_id` | Try again shortly |
| `unsupported` | `places_off`, `errands_off` | The place list, or errands themselves, are not turned on in the duck (the latter should not happen, because `hello` then has no `errands`) | I cannot take plans right now |

**`store_write_failed` means something different for each command**:

| Command | What actually happened on the duck | What Nous says |
|---|---|---|
| `errand_create` | Not stored; the errand does not exist | It was not set |
| `errand_cancel` (not yet under way) | The cancellation is not saved yet. The duck keeps retrying by itself and will not set off meanwhile; after a restart the errand may still be there | It is not cancelled properly yet; check again shortly |
| `errand_unattended_off` | **It is off now**, and an errand under way also stops; but that was not saved, so after a restart the old "on" may come back | It is off now, but that was not saved |
| `errand_notice` | Not recorded | Nothing to tell the user; send it again later |

Cancelling an errand under way writes no file, so it never gets this code.

- A place ID that does not exist is also `unknown_name`, with no `cause`.
- A malformed time is `invalid`, with no `cause`.
- For a `cause` it does not know, Nous goes by the `reason` and does not guess.
- If the same `request_id` is sent again, the duck returns the original `ack`. `errand_duplicate` appears only with a new `request_id` or after duckd restarted.
- When Nous gets `errand_unknown` or `errand_closed` for an `errand_notice`, it stops sending it.

**How duckd's stored file maps to the protocol** (line A follows this table when wiring it up; `robot/duckd/duckd/errands.py` is authoritative for duckd's file format):

| duckd's file | Protocol |
|---|---|
| `id` | `errand_id` |
| `state`: `active`, `preparing`, `running` | `state`, same name |
| `state: "ended"` plus `result` | The value of `result` goes straight into `state`. **The protocol has no `ended` and no `result`** |
| `reason: null` | **Leave the field out**; sending `null` fails validation |
| `reason` when `state` is `completed` | Left out |
| `kind`, `place`, `due_at_ms`, `source`, `notice_accepted` | Sent under the same name; `notice_accepted` is left out when the file has none |
| `created_at_ms`, `used`, `ended_at_ms`, and `waiting_for`, `stopping` and `switch.checking` from the local interface | Not sent |
| `switch`: `enabled`, `changed_at_ms`, `reason` | `unattended`, same names; `reason` appears only in `errand_unattended_changed`, never in the list or an `ack`, and is left out when `null` |
| Refusal code `unknown_place` | `reason: "unknown_name"`, no `cause` |
| The `errand_id` attached to a duplicate | `data.errand_id`, same name |

- `state` is an open name, so **the schema does not stop** a sender from sending `ended`, but Nous does not know it and treats it as "not known".
- The `reason` values errands use today are duckd's codes sent unchanged (examples, not an enum). Reminded: `unattended_off`, `room_not_ready`, `prerequisites_not_met`. Missed: `window_passed`, or what it was waiting for: `nous_disconnected`, `busy`, `switch_checking`, `clock_unsynced`. Failed: `duckd_restarted`, `store_write_failed`, `prepare_failed`, `departure_not_available` (setting off is not wired up yet). Voided: `tilt`, `tilt_unknown`, `replaced`. Cancelled: `cancelled`, `unattended_off`.
- The main switch's `reason`: `settings_page` when turned off on the settings page, `nous` when Nous turned it off with `errand_unattended_off`, and `stopped_…` (a stop on the way, such as `stopped_tilt`) or `prerequisite_…` (a prerequisite no longer held when rechecked, such as `prerequisite_tilt_stop`) when the duck turned it off itself.
- While the main switch has never been changed, `changed_at_ms` is 0.

**When a message does not match the schema**: Nous drops that message, logs it and keeps the connection (AIOS `server/duck/link.ts`; only a protocol version mismatch closes the connection). So an `errand_changed` with one wrong field is never seen by Nous. An `ack` is different: the schema cannot tell which command it answers and **does not check `ack.data`**, so Nous must check it separately against `$defs/errand_list_data`, `errand` or `errand_unattended` before reading it, and treat a mismatch as "not known".

**What the old end does**: an old Nous and an old duckd both ignore `hello.errands`, so the other side never sends the new commands and events. If an old duckd did receive one, it would answer `rejected invalid` and not move; an old Nous would fail validation on a new event and drop it. `ack.reason` has no new values, and `cause` was already an open name.

**Safety does not depend on these fields**: the checks before setting off, the presence check and stopping are all on the duck. Cancelling and turning the switch off can only make the duck stay still.

**Not in this batch**: stages and the "say it for the nth time" event while waking someone and result fields (see the 2026-12-25 proposal below), catching up on results from a disconnection, and daily repeats (ADR-0035 §3.6, §12). These need a separate agreement.

### Nous says the name when waking someone (2026-12-25, proposal, no version bump)

Once the duck has arrived, Nous says "〈name〉, time to get up". When Nous is not connected, the duck plays its own stored sentence, which has no name (ADR-0035 §5, ADR-0036 §3.4). **This section is a proposal; neither side has implemented it.** The protocol carries no name and no sentence: Nous looks the name up locally from the place ID.

**Check support first**: Nous lists `call_voice: true` in `hello.errands`. The duck sends `errand_call` only to a Nous that lists it. Nous sends `errand_call_voice` only after receiving an `errand_call`, so it never reaches a duck that does not know it.

**Order of one call** (once for each `n`):

| Step | Who | What |
|---|---|---|
| 1 | Duck → Nous | Event `errand_call`: `{errand_id, call_id, n, place, where, reply_within_ms, finish_within_ms}`. The duck makes `call_id`, a new one each time it asks. `where` is `inside` (in the room) or `at_door` |
| 2 | Nous | Opens a connection that only plays and never listens, with no microphone. No sound yet |
| 3 | Nous → duck | Command `errand_call_voice` with `phase: "ready"`: connected, may I speak. `errand_id`, `call_id` and `n` are copied from the event, here and in step 5 |
| 4 | Duck → Nous | `accepted` means Nous says this call and the duck does not play its own sentence. A refusal means Nous makes no sound and hangs up |
| 5 | Nous → duck | Afterwards, `errand_call_voice` again with one of the phases below |

| `phase` | Meaning | What the duck does next |
|---|---|---|
| `done` | The page played sound and it ended. It does not mean anyone heard it | Counts it as one finished call and starts listening for an answer |
| `not_spoken` | The sentence was certainly never sent | May play its own sentence for this call |
| `unknown` | It may have been heard, but it is not certain that it finished | Does not replay this call or count it as finished; still listens for an answer |

- **No reply means the duck plays its own**: without a `ready` within `reply_within_ms`, the duck plays its own sentence. A `ready` that arrives later is refused with `not_allowed`, `cause: "errand_call_over"`. The two never both say the same call.
- **A `call_id` that does not match is refused**, also with the cause `errand_call_over`. After a conversation interrupts it, the duck calls the same `n` again, so `errand_id` and `n` alone do not tell the attempts apart.
- **Deadline for finishing**: the duck sets `finish_within_ms`, counted from when Nous receives `accepted`. By then Nous must have stopped all sound and sent the result.
- **Accepted, then nothing** (timeout or disconnection): the duck waits 2 seconds beyond `finish_within_ms` before treating it as `unknown`. A result that arrives later is still answered with `accepted` but not counted.
- **This connection sends no `presence`**: not `speaking`, `listening` or any other. The duck would take it for a conversation, pause calling, and then make the same call again.
- The errand has ended or does not exist: `unknown_name`, with the existing causes `errand_closed` and `errand_unknown`.
- If one of the three result phases is sent more than once, the duck keeps the first and still answers `accepted`.
- If the user starts talking to the duck meanwhile, Nous stops at once and sends `unknown` or `not_spoken`; the duck follows its own rule for pausing during a conversation. The duck refuses a `ready` that arrives during a conversation, and asks again with a new `call_id` once it is over.
- From accepting until it gets the result, the duck treats the sound as its own and does not take it for an answer.
- After the page stops playing, Chromium may keep the sound card for about 5 more seconds (from reading its source, not measured on the Pi). When the duck plays its own sentence instead, it must retry opening the speaker for a few seconds rather than give up after one failure.

**The result of calling**: an errand gains an optional field `call`: `{result, calls, where}`, present only once calling has ended normally. **Its absence does not mean that the duck never called**: it is also missing when calling was stopped or timed out part-way.

- `result` is an open name: `answered`, `no_answer`, `not_listening`, `not_played`, `interrupted`, `unconfirmed` (the first five are the current `CALL_RESULTS` in duckd's `errand_launch.py`; `unconfirmed` has not been added there yet). A value that is not recognised is unknown.
- `answered` may only be described as "someone answered", never "they are awake". `not_listening` must not be described as "nobody answered".
- `unconfirmed`: the duck may have called, but it is not certain that any call finished playing, and nobody answered. The errand counts as failed.
- `calls` is how many calls certainly finished playing, whichever side said them. `unknown` calls are not included, so it can be 0 even with `answered`; **never describe that as "called 0 times"**.

**What the old end does**: an old duck ignores `call_voice` and plays its own sentence as before. An old Nous does not list `call_voice`, so it never receives `errand_call`, and it ignores an errand's `call`. The new `cause` is an open name, and `ack.reason` has no new values.

**Safety does not depend on these fields**: Nous cannot use them to make the duck set off, move or call more times. The duck decides how many calls, how far apart, and when to stop.

## One picture in a conversation (2026-12-26, no version bump)

When the user asks the duck to look at something in a conversation started by the wake word, it takes a **single** picture ([ADR-0039](../docs/adr/ADR-0039-look-and-tell-photo.md), Traditional Chinese only; for the reasoning and the interface inside the duck see the [proposal](proposals/d-photo.en.md)). Both ends are written, each behind a switch that is off by default: `--photo` in duckd ([notes](../robot/duckd/README.md#對話裡拍一張photoadr-0039), Traditional Chinese) and `NOUS_DUCK_SEE` in Nous ([AIOS #192](https://github.com/pcpcchen-coder/AIOS/pull/192)). Verification level: **the real processes of both ends were connected on a Mac; the camera picture, the body, the cyan ring and the vision backend were all mock** ([record of 2026-12-26](../docs/validation/photo-e2e-mac-2026-12-26.md), Traditional Chinese). Nothing has run on the Pi, the real camera has never been opened for this, only one synthetic picture has been sent to the real cloud model, it has not been tried by voice, and **it cannot be used yet**. On 2026-12-26 the user decided that, after it reaches Nous, the picture may be sent to the cloud model used for the conversation (scope in ADR-0039 §3).

- **`hello.photo`** (duck, optional): it knows the `photo` command and the feature switch is on. Temporary obstacles such as privacy being closed or the eyes not showing **do not clear it**, so the duck can say why; the duck re-sends `hello` when the switch changes. Nous sends the command **only to a duck with `photo: true`**.
- **Command `photo`** `{want}`: `open` only opens the camera, `photo` takes a new picture (opening the camera first if needed), `close` closes it. The `ack` only means accepted, not that a picture was taken.
- **Message `photo`** (duck → Nous): **at most one** per accepted `open` or `photo`. A picture with `ok: true` carries `jpeg_b64` (at most 44,000 bytes, so the whole message fits one 64 KiB frame), `width`, `height`, `age_s`, `luma` and `chroma`. `ok: true` for `want: open` means the camera is open and the cyan ring is lit. `ok: false` always carries a `reason`.

| `reason` | Meaning |
|---|---|
| `privacy` | The privacy settings do not allow it, or cannot be read |
| `busy` | A tool has borrowed the camera, or another program is using it |
| `mission` | A navigation mission needs the camera |
| `eyes_down` | The eye displays are not showing |
| `ring_not_shown` | The cyan ring was not drawn |
| `no_camera` | No camera found, or it dropped out |
| `timeout` | No result within the time limit |
| `too_large` | Too large even at the strongest compression |
| `cancelled` | The user said to close it or to stop, the conversation ended, or the photo feature was switched off mid-shot |
| `moving` | The duck started to move and gave up on this picture |
| `internal` | Program error |

`reason` is an open string: treat an unknown value as "no picture, reason unknown".

When the command is rejected: `not_present` if the conversation was not started by the wake word; otherwise `not_allowed` with a `cause`: `photo_pending` (the previous one has no result yet), `photo_limit` (the per-conversation limit was reached; it can be changed on the duck's settings page and defaults to 20). `conversation_too_long` (the conversation has lasted over 10 minutes) is **no longer sent by duckd as of 2026-12-28**; the code is kept for older versions.

Photos can be switched on and off on the duck's settings page without a restart. When the switch changes, duckd sends `hello` again; while it is off there is no `photo` in it and the command is answered with `unsupported`, `cause: photo_off`. **If it is switched off mid-shot, the `reason` may be `cancelled` (duckd noticed first) or `privacy` (the camera service noticed first)**, and Nous must handle both; each request still gets only one `photo`.

- **Time limits**: duckd always gives a result within 12 seconds (up to 3 for the head to settle, plus 8 for the picture). Nous waits 15 seconds, **counted from receiving the `ack`**; with nothing received the result is `unknown`, and **the model must not guess**. It then sends `close` and drops a picture that arrives late.
- **Tool result**: `ok: true` is `confirmed`; `timeout`, `too_large` and `internal` are `failed` (tried without success); every other reason is `refused`. With `mock: true` Nous says that it is a simulated picture.
- **Only for whoever asked**: Nous matches on `request_id`; a message that matches nothing, that nobody is waiting for or that has timed out is dropped and never handed to event listeners.
- **The duck must check the size before sending**: above 64 KiB the hub closes the whole connection, and other pending commands fail with it. If it does not fit, answer `too_large`.
- **The picture is not kept**: neither end writes it to a file, a log, a trace or an observation record; it is dropped on disconnect and not sent later. For places that are easy to miss and for what a program cannot guarantee, see [proposal §3](proposals/d-photo.en.md#3-why-not-in-ack-or-event).
- **A validation failure may record only the field name and the rule, never the value**, with a test on both ends. `jsonschema` prints the value in its error message; when `jpeg_b64` is too long, the first 160 characters are picture data.
- **`capabilities.camera`**: `unsupported` with a reason when the switch is off, the camera service is not running or privacy does not allow it; `mock` for a fake camera; `degraded` when usable, stating how far it has been verified on the real duck.
- **Old ends**: an old Nous ignores `hello.photo` and never sends the command, so it receives no `photo` message; an old duckd answers the command with `rejected`, `invalid`. No safety decision reads these fields.

## The duck's lamp (2026-12-27, no version bump)

One white LED on the duck, driven by a GPIO, **on and off only**. It only adds, per the [version rule](#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21); `protocol_version` stays `"0.1"`. Lines A and B and the integration line agreed on it on 2026-12-27. The duck side is written and off by default ([notes](../robot/duckd/README.md#鴨子燈--light預設關), Traditional Chinese only); the Nous side is not written yet. Verification level: **unit tests with a fake GPIO**; the part has not arrived and nothing has run on the Pi.

- **`hello.light`** (duck, optional) `{status, reason?}`: present means that the duck knows the `light` command and the feature is switched on; `status` means the same as in a `capabilities` item. Nous sends the command **only to a duck that lists it**. The duck re-sends `hello` when it changes. `unsupported` means that the GPIO cannot be opened or read now; the command may still be sent and the duck tries again.
- **Command `light`** `{on}`: a closed object with no brightness, duration or blinking. Sending the current state again is legal.
- **`ack`**: an `accepted` ack always carries `applied.on`, the **GPIO output read back** after writing, not a copy of the command.
- **`state.light`** (optional) `{on, mock}`, both required. `on` is read on the spot and is `null` when it cannot be read. After a switch made locally on the duck, the next `state` (within about 1 second) shows it.
- **The duck has no sensor that tells whether the lamp gives light**: with a loose wire, a broken module or no 5 V, the read-back is still "on". Saying "I switched the light on" is fine; saying "the light is on" is not.

When the command does not succeed, "did not change" and "not known" are different:

| `reason` | `cause` | Meaning | The lamp |
|---|---|---|---|
| `unsupported` | `light_disabled` | The feature is not switched on | Not changed |
| `unsupported` | `light_closed` | duckd is shutting down | Not changed (shutdown switches it off) |
| `hardware_fault` | `light_open_failed` | The GPIO cannot be opened | Not changed this time |
| `hardware_fault` | `light_write_failed` | Writing or reading back failed | **Not known**, it may have changed |
| `hardware_fault` | `light_readback_mismatch` | The read-back differs from the request | **Not known**, see later `state.light` |

- **Tool result**: `applied.on` equal to the request is `confirmed`; `accepted` without `applied.on` is `unconfirmed`; not changed is `refused`; the two "not known" causes are `failed`, saying that the state of the lamp is uncertain; no `ack` is `unknown`. If either `hello.light.status` or `state.light.mock` says simulated, Nous speaks of it as simulated.
- **Independent of everything else**: no wake word needed, no time of day; `stop`, emergency stop, low voltage and losing Nous leave the lamp as it is. After reconnecting, Nous reads `state.light` and does not reuse the value from before. The lamp is off when duckd starts and when it ends.
- **More fields may come**: `hello.light` and `state.light` are open objects, so unknown fields must be ignored. For example, whether the lamp overheats when it stays on is still being assessed; a time limit, if needed, would be added here.
- **Old ends**: an old Nous ignores the two new fields and never sends the command; an old duckd answers it with `rejected`, `invalid` and does nothing. It is not in `capabilities` because the item names there are closed: one more would make an old Nous drop the whole `hello` and `state`. No safety decision reads these fields.

## Projecting a picture on the floor (2026-12-30, no version bump)

A projector is plugged into the Pi's HDMI port and the duck shows a card, a picture or a test picture on the floor ([ADR-0040](../docs/adr/ADR-0040-floor-projector.md), Chinese). Additions only, per the [version rule](#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21); `protocol_version` stays `"0.1"`. For the tool interface for Nous, see [proposal §6](proposals/f-projector.en.md#6-tool-interface-for-line-b). Verification level: **schema and unit tests**. The duckd side is in place but **off by default** (it needs `--projector` plus the master switch on the settings page) and has not run on the duck; the Nous side is not done; no projector has been connected.

- **`hello.projector`** (duck, optional): present means that the duck knows `show` and `show_off` and the feature is switched on. Nous sends them **only to a duck that lists it**; the duck re-sends `hello` when it changes. `kinds`, `icons` and `card` give the usable kinds, icons and text limits; the duck's values are authoritative.
- **Command `show`**: `params` is a closed object, one of three by `kind`. A `show` during projection replaces the picture directly.

| `kind` | Other fields |
|---|---|
| `card` | At least one of `title` and `lines` (array of strings); `icon` is optional |
| `image` | `jpeg_b64`, at most 44,000 bytes (58,668 characters), the same as `photo` |
| `test` | None |

- **Command `show_off`**: no parameters.
- How long it stays, the rotation and the light or dark background are settings on the duck and are **not in the command**.
- **Text length**: the number of Unicode code points in the text as received, before any whitespace is tidied. Both ends must run the [shared samples](examples/show-text.json). JavaScript's `length` counts differently; use `[...text].length`.
- **Characters that cannot be drawn**: the duck refuses them; it does not drop them or draw boxes. For a symbol use `icon`, not emoji.

**`ack`**

- For `show`, `accepted` only means that the duck **has started**. It carries `applied.expect_s`: the result comes within this many seconds, warm-up included. The warm-up can be set to as much as 120 seconds, so this may be longer than Nous is willing to wait.
- `show_off`: if it was already off, the ack carries `applied.on: false`. If it was on, the ack **has no** `on`, and the duck sends a `state` as soon as it is off.
- While the duck is still switching off the previous picture, the `ack` may be a few seconds late; past `ttl_ms` it is `expired` and nothing was done.
- `detail` holds only fixed sentences and field names, **never the title, text or picture, nor which character it was**.
- Reasons for a rejection (`cause` is open; for an unknown one, say that projecting failed for an unknown reason):

| `reason` | `cause` | Meaning |
|---|---|---|
| `unsupported` | `projector_disabled` | the feature is switched off |
| `unsupported` | `projector_closed` | duckd is shutting down |
| `low_battery` | `low_battery` | the battery voltage is low; no projecting until it recovers |
| `unsupported` | `renderer_missing` | the drawing package is not installed on the duck |
| `unsupported` | `font_missing` | the duck has no usable Chinese font |
| `hardware_fault` | `hdmi_disconnected` | no device detected on HDMI |
| `hardware_fault` | `hdmi_unknown` | the HDMI status cannot be read |
| `hardware_fault` | `screen_unavailable` | the screen output cannot be opened |
| `invalid` | `too_long` | text, lines or picture over the limit; never cut off silently |
| `invalid` | `unsupported_char` | a character the duck's font cannot draw (emoji, for example) |
| `invalid` | `unknown_icon` | there is no such icon |
| `invalid` | `bad_image` | the picture cannot be decoded |
| `invalid` | `bad_content` | wrong kind or field, or an empty card |

**Events**: only for what Nous asked for; a test picture started on the duck sends none. Not re-sent after a disconnect.

- **`show_result`**: **exactly one** per `accepted` `show`, with the same `request_id`. `data.ok: true` means that the frame memory read back the same and HDMI still has a device; it **does not mean that light reached the floor**. `ok: false` always has a `reason`:

| `reason` | Meaning |
|---|---|
| `superseded` | replaced by a newer one before it was shown |
| `cancelled` | switched off before it was shown |
| `power_failed` | the power could not be switched on |
| `render_failed` | the picture could not be drawn |
| `screen_unavailable` | the screen output could not be opened |
| `screen_write_failed` | writing failed or the readback differed |
| `hdmi_disconnected` | no device on HDMI |
| `low_battery` | the battery voltage got low before it was shown |
| `timeout` | drawing took too long, or the longest on-time was reached |

- **`show_ended`**: one when a picture that was shown goes off; `request_id` is **the last one that was shown successfully**. If the power could not be switched off, it carries `data.power_off_failed: true`.

| `reason` | Meaning |
|---|---|
| `hold` | the display time is over |
| `requested` | Nous asked for it |
| `local` | switched off on the duck |
| `max_on` | the longest on-time was reached |
| `hdmi_disconnected` | HDMI was unplugged |
| `disabled` | the feature was switched off |
| `low_battery` | the battery voltage is low; the duck switched it off by itself |
| `screen_failed` | replacing the picture failed, so everything went off |
| `shutdown` | duckd is shutting down |

**Two cases that are easy to get wrong**

- **Switched off during warm-up**: only that `show`'s `show_result` (`cancelled`). Nothing was shown, so there is no `show_ended`; confirm with `state` that it is off.
- **Replacing the picture fails**: everything goes off and the old picture does not stay. The new one gets a failed `show_result`, the old one gets `show_ended` (`screen_failed`).

**`state.projector`** (optional; only when `hello` lists `projector`)

- `ready`: whether it could project now. `false` always has a `reason`, with the same values as `cause` above. For explaining only; the `ack` decides.
- `on`: the duck is projecting or getting ready to, warm-up included.
- `kind`, `request_id`: what is **showing now**. `null` when nothing has been shown yet or it is off; during a replacement they change only when the new one is on. After a reconnect, `request_id` tells whether the last picture was shown. It is `null` for one started on the duck.
- `power`: `unknown` means that the duck does not control the power or cannot read it.
- `power_off_failed`: the picture is off but the projector could not be switched off. Clears after the next power operation that works.

**Other**

- **Do not leak the content**: neither end writes `title`, `lines` or `jpeg_b64` to a file, log or trace. A failed format check may record only field names and rules, never values.
- `stop`, emergency stop, moving and a lost link to Nous do not touch the projection, and safety decisions do not read these fields.
- **A low battery switches it off** (decided by the user on 2026-12-30): while `state.battery.alert_level` is `warn` or `critical`, a running projection goes off and a new one gets `low_battery`, until the level is `ok` again. The level does not change while the servo voltage cannot be read.
- **Old ends**: an old Nous ignores `hello.projector` and `state.projector`, sends no command and so never gets the two new events. An old duckd answers both commands with `rejected`, `invalid`. Not listed in `capabilities`, for the same reason as the lamp.

## Memory switches (2027-01-01, no version bump)

The user switches memory on and off on the duck settings page (`memory.use`, `memory.write`, both on by default, [ADR-0011](../docs/adr/ADR-0011-duck-memory.md)). Memory lives in Nous and Nous enforces the switches; the duck only passes them on and **no memory content is ever sent**. It works the same way as `wake_silence_s`, and `protocol_version` stays `"0.1"`. Both sides are written and merged; the Nous side went live on the evening of 2027-01-01 (AIOS #210). **The duck side has not been installed on the duck yet**, so this field has only unit tests and local wiring tests between the two ends, no real-robot test (updated 2027-01-02). Memory itself worked on the real duck that evening ([record, in Chinese](../docs/validation/duck-memory-live-2027-01-01.md)).

- **`hello.memory`** (either side, optional):

| Field | Sent by | Meaning |
|---|---|---|
| `use` | both, required | Conversations next to the duck may use memory. `false` also stops new memories |
| `write` | both, required | The user may add and correct memories by speaking. With `false`, saying "forget…" still works |
| `status` | Nous only | Whether memory itself works, apart from these two switches |

- **From the duck**: the values the user set. When they change on the settings page, duckd re-sends `hello` within about 1 s; they are also sent on every reconnect. Absent from the duck: both count as on.
- **From Nous**: the values it is using now (read-back) and `status`. Switching off must apply **at once**, also to a call in progress; switching on applies from the **next wake**. Nous then re-sends its own `hello`. Absent from Nous: it does not support this setting.
- Known values of **`status`**: `ready`, `no_layer` (this Nous has no memory), `route_off` (switched off by `NOUS_DUCK_MEMORY=off`), `not_setup`, `disabled`, `no_account` (not signed in to the voice account), `no_consent`, `route_disabled` (the voice route in use does not allow memory), `unavailable` (the memory file or the key cannot be opened). The list is open; treat an unknown value as not usable.
- **When it counts as applied**: the settings page shows "applied" only when the values Nous reports equal the values the duck sent and, for a switch that is on, `status` is `ready`. Otherwise it shows the reason.
- **Why this is not part of `privacy_mode`**: that field says which mode is active now and is switched by a person; this is the user's standing preference. The two are checked separately, and memory is not used if either says no.

## Change log

Changes since v0 (none bumped the version; see the [version rule](#version-rule-when-a-change-may-skip-the-version-bump-written-down-2026-12-21)):

| Date | Change | Old end |
|---|---|---|
| 2026-11-29 | `hello.moves` (named moves) | Ignores it |
| 2026-12-04 | `hello.voice_settings`, `hello.voice_expressions`, commands `settings_get`, `settings_change`, ack reason `not_allowed` | Ignores the new fields; drops new commands and the new reason as schema-invalid |
| 2026-12-04 | `hello.speech_emotions`, `express.until` | Ignores them; `until` is sent only to a duck whose hello lists `speech_emotions` |
| 2026-12-04 | `hello.wake_silence_s` | Ignores it |
| 2026-12-21 | New ack reasons `not_present`, `voice_not_listening`, `no_path`, `forbidden`, `too_far_distance`, `too_far_uncertain`, `dock_not_installed`, `no_dock`, `already_there`, `cancelled` (ADR-0032) | An old Nous drops that ack; the tool result is `unknown` |
| 2026-12-24 | `hello.dock_power`, command `dock_power`, new `state.battery` fields, `state.pi_power`, `data.signal: dock_plug` on `charging_*` (ADR-0033 proposed; implemented on the duck side on 2026-12-24, unit tests only) | An old duckd answers `rejected invalid` to `dock_power` (Nous sends it only to a duck whose hello carries `dock_power`); an old Nous ignores the new fields |
| 2026-12-24 (revision) | One more optional field, `evidence_age_s`, in the `dock_power` params and in `state.battery.dock_power`; one more known value, `in_mission`, for `state.battery.charging_why`, which also changes from a closed enum to an open name string (ADR-0033 §6, §10) | The params object is closed, so a duck that only knows the schema of the previous row answers `rejected invalid`. When the field was added no duck advertised `hello.dock_power`; the first duckd that does (batch 2) knows the field, so Nous never sends it to an end that does not. On the `state.battery` side a Nous from before #326 ignores these fields. **Loosening `charging_why` is an exception to the "additions only" version rule**, justified because #326 added the field that same day and no end has implemented or sent it, so loosening it makes no existing message invalid. The exception covers this one field only and is not a precedent for other closed enums; a Nous that only knows the schema of the previous row would drop the whole state carrying `in_mission`, so AIOS syncs this version directly and does not ship the previous row's version first |
| 2026-12-24 | command `move`, `look.relative`, `hello.move_limits`, `hello.look_relative`, `ack.cause`, look `applied.hold_s` (ADR-0034) | ignores the new fields; the new command and `relative` fail validation and get `rejected invalid`; sent only to ducks whose hello lists support |
| 2026-12-24 (revised) | when to send `move`: from "only to a duck that lists `move_limits`" to "a duck that lists `move_limits` or `look_relative`", and the causes `move_disabled` and `move_not_available` are written down. Wording only; schema validation is unchanged | a duck that lists neither still gets no `move`; a new duck without `move_limits` answers `rejected unsupported` and does not move |
| 2026-12-24 | `data` fields of the `battery_low` event (duck side: unit tests only) | schema unchanged; a Nous that does not know them ignores them |
| 2026-12-24 (revision 2) | One more known value, `await_reading`, for `state.battery.charging_why` (ADR-0033 §4.2) | The schema does not change: the field is an open name string, and a Nous that does not recognise the value treats it as reason unknown |
| 2026-12-24 | `state.privacy_mode` (not implemented on the duck; no guest mode, the field stays) | an old Nous ignores the field and memory works as before; an old duck does not send it and a new Nous uses memory as usual |
| 2026-12-24 | `hello.errands`, commands `errand_list`, `errand_create`, `errand_cancel`, `errand_notice`, `errand_unattended_off`, events `errand_changed`, `errand_unattended_changed` (ADR-0035; neither side has implemented it yet) | Ignores `hello.errands`; the new commands and events are sent only to an end that lists it |
| 2026-12-24 (revised) | Errand notes: how duckd's stored file maps to the protocol, refusal codes for the file and the place list, never saying "cancelled" for an errand still under way, and example reasons replaced with duckd's real codes | Schema unchanged; neither side has implemented it yet |
| 2026-12-25 (proposal) | `hello.errands.call_voice`, event `errand_call`, command `errand_call_voice`, `call` on an errand, cause `errand_call_over` (neither side has implemented it yet) | Ignores `call_voice` and `call`; the event is sent only to a Nous that lists `call_voice`, and the command is only used to answer that event |
| 2026-12-26 | `hello.photo`, command `photo`, message type `photo`, causes `photo_pending`, `photo_limit`, `conversation_too_long` (ADR-0039; both sides written, off by default; the real processes of both ends were connected on a Mac; the camera picture, the body, the cyan ring and the vision backend were all mock) | Ignores `hello.photo`; the command goes only to a duck that lists it, and an old duckd answers `rejected invalid`; the `photo` message goes only to a Nous that sent the command |
| 2026-12-27 | `hello.light`, command `light`, `state.light`, causes `light_disabled`, `light_closed`, `light_open_failed`, `light_write_failed`, `light_readback_mismatch` (duck side written, off by default, unit tests only; Nous side not written yet) | Ignores the two new fields; the command goes only to a duck that lists `hello.light`, and an old duckd answers `rejected invalid` |
| 2026-12-28 (revised) | `go_to`, `return_home`, `move` and "go and wake them now" are no longer limited to 10 minutes after the wake (user decision, ADR-0032 §1.4); exceeding it used to return `not_present`, not `conversation_too_long` (duck side has unit tests only) | Schema unchanged; `not_present` is otherwise the same |
| 2026-12-28 (revised) | Photos are switched on and off, and their number set, on the duck's settings page; when switched off mid-shot the `reason` is `cancelled` or `privacy`; duckd no longer sends `conversation_too_long` (duck side has unit tests only) | Schema unchanged; `cancelled` and `privacy` already existed |
| 2026-12-28 | `state.move` `{ready, reason}`: whether a short move could start now, for explaining the cause only; the description of `hello.move_limits` is also clarified (the function exists and is switched on, not a guarantee for this moment; when the duck sends it is unchanged) (duck side unit tests only; Nous side not written yet) | Ignores the new field (`state` is open); an older duck does not send it, and a newer Nous treats that as unknown, still sends `move` and goes by the `ack` |
| 2026-12-30 (revised) | `low_battery` for projecting: `reason` and `cause` of `show`, `reason` of `show_result` and `show_ended`, `state.projector.reason` (unit tests) | `reason` is an existing value; `cause` and the event `reason` are open, an unknown one is reported as an unknown cause |
| 2026-12-30 | `hello.projector`, commands `show` and `show_off`, events `show_result` and `show_ended`, `state.projector` and the related `cause` values (ADR-0040; unit tests only; the duckd side is off by default, the Nous side is not done) | Ignores the two new fields; the commands go only to a duck whose `hello` has `projector`, and an old duckd answers `rejected invalid`; the events come only after a `show` |
| 2027-01-01 | `hello.memory` `{use, write, status?}` (ADR-0011; updated 2027-01-02: both sides merged, Nous side live, duck side not installed on the duck yet; no real-robot test of this field) | Ignores it; when Nous does not send it, the duck settings page says Nous is an older version and the switches have no effect |
| 2027-01-02 | `data.action` (`power_off`) and `data.action_in_s` of the `battery_low` event; `battery_low` is now also sent at rest (duck side: unit tests only) | schema unchanged; a Nous that does not know them treats the event as an ordinary `critical` |
| 2027-01-02 | `rest_voltage_v` and `rest_reading_age_s` in `state.battery` (sent together or not at all; duck side: unit tests only) | both optional; a Nous that does not know them ignores them, and a duck without them has no reading at rest to offer |

## Responsibility

duck-link is the **only** interface between the duck (Pi Zero 2 W) and Nous (Mac mini). The two sides share no code. They share only the versioned JSON Schemas here. The Mac side (TypeScript) and the duck side (Python) validate every message they send and receive against the same schemas.

## Planned contents

| Path | Contents | Status |
|---|---|---|
| `schemas/command.schema.json` | Nous → duck: intent commands (walk, stop, look, gesture, antennas, express), with `request_id` and `ttl_ms` | Planned |
| `schemas/state.schema.json` | Duck → Nous: state snapshot (mode, battery voltage, posture, temperature summary, available capabilities, timestamp) | Planned |
| `schemas/event.schema.json` | Duck → Nous: events (fell, picked_up, battery_low, overheat, motor_error, link_lost / link_restored, estop) and command acks | Planned |
| `schemas/mission.schema.json` | Long-running missions: start (go_to, find_person, return_home, follow), cancel, progress, done, failed (reason codes) ([ADR-0001 §7.2](../docs/adr/ADR-0001-duck-role-in-nous.md#72-長時間任務mission), Traditional Chinese only) | Planned |
| `schemas/wake_config.schema.json` | Wake-word settings (the duck's name and thresholds; versioned), synced from Nous to the duck; they take effect only after the duck reads back the version ([ADR-0003 §3.1](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md#31-喚醒詞設定預設hey-鴨子可以改2026-11-26-使用者決定), Traditional Chinese only) | Planned |
| `schemas/privacy_policy.schema.json` | Privacy settings document (global, rooms, family members, modes, time windows; IDs only, versioned), synced from Nous to the duck ([ADR-0006](../docs/adr/ADR-0006-privacy-settings.md), Traditional Chinese only) | Planned |
| `examples/` | Valid and invalid examples for each schema, shared by the tests on both sides | Planned |

After R-001 (2026-11-12), `state` must also carry: current room / place, pose and localization uncertainty, map version, charging status and battery estimate. `event` adds `mission_*`, `lost`, `door_closed`, `docked` / `undocked`, and `wake_detected` (with sound direction). [ADR-0018](../docs/adr/ADR-0018-docked-interaction.md) (2026-11-26, draft; Traditional Chinese only) adds: `docked` sub-states in `state` (`docked_idle` / `docked_engaged` / `docked_quiet`) with charging details (charging, full, unstable contact); the `dock_contact_unstable` event and reason codes for `undocked` (for example `contact_lost`); and `clamped` in the ack (a head target clamped to the docked range).

After R-002 (2026-11-19, "follow me / wait here"), the draft also adds: mission type `follow` (progress carries a `phase`), the `wait_here` command, and the events `follow_target_acquired`, `follow_reacquired`, `follow_falling_behind`, `follow_target_lost`, `follow_blocked`, `wait_started`, and `wait_timeout`. None of these messages carry images or appearance features ([ADR-0007 §9.3](../docs/adr/ADR-0007-follow-me-and-wait-here.md#93-duck-link-新增草案正式定義放-protocol先改-schema-再改兩端), Traditional Chinese only).

**Audio and video do not travel as duck-link JSON messages.** (The only exception is the [single picture in a conversation](#one-picture-in-a-conversation-2026-12-26-no-version-bump), not enabled yet.) The audio stream uses a separate media channel (the AIOS terminal's realtime voice path, or a method decided later; see [ADR-0003 §2.1](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md#21-終端軟體兩條路線先做可行性-spike), Traditional Chinese only). Apart from this exception, raw images never leave the duck; only face features are sent ([ADR-0003 §6](../docs/adr/ADR-0003-mobile-terminal-wake-and-find.md#6-隱私), Traditional Chinese only).

## Design principles

1. **Versioned**: every message carries `protocol_version` (semver). Incompatible changes bump the major version. Either side rejects and reports an unsupported major version instead of guessing.
2. **Intents only**: commands are velocity plus duration, target poses, and gesture names, not streams of joint angles.
3. **Time-limited**: every command that causes motion must carry `ttl_ms`. The duck stops by itself when it expires (deadman).
4. **Acknowledged**: every command has a `request_id`. The duck replies with an ack (accepted / rejected plus a reason code, and the actual values after clamping). The Mac side maps the ack and state to the AIOS `ToolResult` statuses `confirmed` / `refused` / `unknown`.
5. **Reason codes are a fixed enumeration**, never free text or user content.
6. **The duck decides safety**: the range a schema allows is not the range the duck will execute. The duck's safety layer may clamp or reject further.

## Inputs and outputs

- Inputs: the architecture decision ([ADR-0001](../docs/adr/ADR-0001-duck-role-in-nous.md), Traditional Chinese only) and the command vector of the upstream runtime ([`architecture.md` §4](../docs/architecture.md#4-與上游-runtime-的接點), Traditional Chinese only).
- Outputs: schemas and examples used by `robot/nous_link/` (Python) and `nous_adapter/` (TypeScript).

## Dependencies (planned)

- JSON Schema draft 2020-12.
- Validators: one each for Python and TypeScript (to be chosen, with pinned versions).

## Open questions

- Transport (WebSocket or other). See [`architecture.md` §6](../docs/architecture.md#6-傳輸待決). The transport does not change the schemas.
- Field limits and heartbeat interval (need simulation and hardware data).
