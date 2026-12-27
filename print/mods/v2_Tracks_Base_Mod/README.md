# Tracks Base Mod (v2)

A tracked base that replaces the legs of the Open Duck Mini v2. The trunk, neck and head stay as they are. Two of the leg servos you remove drive the tracks, so no extra servos are needed.

![Open Duck Mini v2 on the tracked base (CAD render)](./images/duck_on_tracks.png)

- Author: pcpcchen-coder
- Project: Open Duck Mini v2 tracked base
- License: same as this repository (Apache-2.0)

**This is not a walking mod.** The walking policy and the leg code of the runtime do not apply to it. See [Software](#software).

The images on this page are CAD renders and drawings, not photos. The two 3D renders were made just before some small changes to the servo pods, servo caps and idlers. The STL files are the reference.

## What changes on the duck

| | Parts |
|---|---|
| Removed, both sides | Everything from `left_roll_to_pitch` / `right_roll_to_pitch` down: hip pitch, knee and ankle servos, leg sheets, feet, foot switches |
| Reused from the legs | 2 × STS3215 (the ankle servos, IDs 14 and 24), their output horns, and the horn screws |
| Stays on the duck | Trunk, neck, head, and the hip yaw and hip roll servos (IDs 10, 11, 20, 21) with their horns |

The brackets bolt onto the hip roll horns with the hole pattern of `*_roll_to_pitch`, so no original part is cut or drilled. It should be possible to go back to legs, but that has not been tried.

Size: 268 mm long, 269 mm wide, 234 mm between track centres. The body sits at the same height as in the standing pose.

![Tracked base without the duck (CAD render)](./images/tracked_base.png)

![Top view with part names](./images/top_view.png)

## Printed parts

The files are in [`print/`](./print), already in the suggested print orientation. None of them should need supports. They were designed for a 256 × 256 mm bed; the largest part is 232 × 194 mm.

| File | Qty | Material | Notes |
|---|---|---|---|
| `chassis.stl` | 1 | PLA | Has a 22 mm bridge above the idler slots |
| `saddle_legless.stl` | 1 | PLA | Carries the body. It has 10 sealed cavities: keep supports off, and do **not** split it into parts or objects in the slicer |
| `hip_bracket.stl` | 2 | PLA | Same part left and right (rotate 180°) |
| `servo_pod_left.stl`, `servo_pod_right.stl` | 1 each | PLA | |
| `servo_cap.stl` | 2 | PLA | Printed standing up, add a brim |
| `drive_sprocket.stl` | 2 | PLA | 18 teeth |
| `idler_sprocket.stl` | 2 | PLA | |
| `idler_spacer.stl`, `idler_mid_spacer.stl` | 2 each | PLA | Add a brim to the mid spacer |
| `idler_slot_filler.stl` | 4 | PLA | Small, add a brim. Fits the middle tension position |
| `idler_slot_fillers_set.stl` | 1 | PLA | Optional: fillers for the other tension positions (14 pieces), add a brim |
| `track_belt.stl` | 2 | TPU 95A | Printed flat as a ring |

Suggested settings. The author confirmed on 2026-12-27 that the base was printed following this list:

- Brackets, sprockets and servo pods: 4 walls, 40 % infill.
- Saddle: 3 walls, 15 % infill. Three walls make its 3 mm ribs solid.
- Other PLA parts: 3 walls, 15 % infill.
- Belts: 100 % infill, slow. The suggested limit is 3 mm³/s with a generic TPU profile.

Estimated material: about 0.8 kg of PLA and 0.15 kg of TPU (calculated from the models, not weighed).

PLA softens at roughly 55–60 °C and the servo pods sit directly around the servos. PETG should be a safer choice for the pods, drive sprockets and hip brackets, but it has not been tried.

## Hardware

| Item | Qty | Used for |
|---|---|---|
| Feetech STS3215 (7.4 V) | 2 | Track drive, taken from the ankles |
| Horn screws | 24 | Taken from the legs: 16 for the hip brackets, 8 for the drive sprockets |
| 624ZZ bearing (4 × 13 × 5 mm) | 4 | Two per idler |
| M4 × 45 bolt + M4 lock nut | 2 each | Idler axles |
| M3 heat-set insert (Ø4 mm hole) | 14 | 4 in the servo pods, 6 in the bottom and 4 in the top of the saddle |
| M3 × 20 | 4 | Servo cap + chassis to servo pod |
| M3 × 16 | 6 | Chassis to saddle, from below |
| M3 × 12 | 4 | Hip brackets to saddle, from above |
| Foam tape, 2–4 mm | about 145 × 72 mm | Between the saddle and the belly |
| Switch that cuts servo power | 1 | **Required**, see below |

You also need a thin screwdriver (handle radius 6 mm or less) or an L-shaped key: there is only about 31 mm between the hip bracket screws and the belly.

## Safety: fit a servo power switch

In wheel mode an STS3215 keeps turning at its last commanded speed when the controller disappears. We tested this with the tracks off the ground by unplugging the USB cable: the tracks kept running until servo power was cut. Software cannot stop them in that case. Fit a switch that cuts servo power and that you can reach while the robot is moving.

## Assembly

1. **Power off** and remove the battery. Support the head, because it drops when the servos lose power. Take photos and label every cable before you unplug it.
2. **Check how the head is wired.** If the head servos are daisy-chained through a leg, removing that leg disconnects the head. Free that cable first and plug it into the spare connector of the hip roll servo on that side.
3. **Remove the legs** by taking out the 8 horn screws that hold each `*_roll_to_pitch` to its hip roll servo. Leave the hip roll horns on.
4. **Prepare the drive servos.** Take out the two ankle servos. Remove the horn on the passive side, and the output horn too. Set the IDs (left 40, right 41) and wheel mode before you fit the sprockets.
5. **Servo pods.** Press the inserts into the pods. Lower each servo in from the top with its cable plugged in, output shaft facing out. Then fit the output horn from outside through the large hole. According to the CAD, the servo does not fit in with the horn already on.
6. **Chassis and caps.** Rest the rear beam of the chassis on the shelves of both pods. Hold the cap with its inner side raised about 8°, slide its outer tongue into the groove of the pod, then lower the inner side onto the beam. Fix each side with 2 M3 × 20. If the cap only closes by force, sand the small rib underneath it.
7. **Drive sprockets.** Screw each one to its horn with 4 horn screws, from the hollow outer side.
8. **Idlers.** Assemble in the order shown below: inner bearing, mid spacer, outer bearing. Pass the M4 bolt from the inside through the chassis slot, the spacer and the idler, then fit the lock nut. Tighten only until snug, because the PLA gives way before the bolt does.
9. **Belts.** Put the belts on and push the idlers forward until the belts are tight. Fill the slot in front of and behind each bolt with `idler_slot_filler`. For another position use a pair from the set.
10. **Saddle.** Press in the 10 inserts, put the saddle on the chassis and fix it from below with 6 M3 × 16. Stick the foam tape on top.
11. **Hip brackets.** Set the hip yaw and hip roll joints to their zero position by hand, with torque off. Screw one bracket to each hip roll servo with the 8 original screws.
12. **Mount the duck.** Lower it onto the saddle and fix the brackets with 4 M3 × 12 from above.
13. **Wiring.** Connect the two drive servos to the servo bus. The straight-line distance from hip to drive servo is about 200 mm.

![Idler cross-section and bearing order](./images/idler_section.png)

> **Never enable torque on servos 10, 11, 20 and 21 while the base is attached.** The brackets lock both hips to the same saddle, so the servos would fight each other.

## Software

The walking policy cannot be used. The tools used for this base are in the author's fork (the documentation there is in Chinese):

- [`nous_duck/robot/tracks`](https://github.com/pcpcchen-coder/Open_Duck_Mini/tree/v2/nous_duck/robot/tracks): command line tool to scan, set IDs, switch to wheel mode, check directions and drive. Run `python -m duck_tracks --help`. Every command also accepts `--sim` to try it without hardware.

Raise the tracks off the ground for the first test and check the direction of each side. On this base the signs are left −1, right +1.

Use a gyro for turning. Turning in place slips a lot, so wheel odometry alone gives the wrong angle (see below). This base uses the BNO055 that is already in the duck.

## Status: what has been verified

One base has been built, and mounted on one duck. By the author's own report it was printed and fitted by 2026-12-19.

**Which revision was printed.** The `chassis.stl` here is the same file as the printed one. For the parts that changed late, the author confirmed on 2026-12-27 that the base uses the revision in this folder: servo pods and caps (changed 2026-12-16), idlers and idler spacers (changed 2026-12-17), and slot fillers (added 2026-12-17). This is the author's statement; the parts were not measured again. The saddle, hip brackets, drive sprockets and belts are the current revision of the design, but it has not been confirmed part by part that the printed ones match.

**Measured on the real robot**

| Test | Result | Date |
|---|---|---|
| Direct drive, tracks off the ground | Measured wheel speed matched the command within 1 % | 2026-12-19 |
| USB unplugged, tracks off the ground | Tracks kept running until servo power was cut | 2026-12-19 |
| Forward, back, left, right on a wooden floor at 0.03, 0.06, 0.09 and 0.11 m/s | All directions correct. Load on the outer servo: about 52 % at 0.06, 80 % at 0.09 and 95 % at 0.11 m/s | 2026-12-19 |
| Turning in place on a wooden floor, 0.5 rad/s | The body turned only about 61 % of the angle calculated from the sprockets | 2026-12-19 |
| 720° in place with gyro feedback, once each way | Stopped at 719.8° (left) and 719.6° (right) by the gyro, after a one-time gyro scale correction of 0.972. By eye it was back at its starting direction | 2026-12-19 |
| Straight line on a wooden floor, 0.06 m/s, 3 runs | Tape measure: 2.88, 2.89 and 2.88 m. Wheel odometry read about 0.9 % less. Sideways offset 0 to 5 cm | 2026-12-20 |

Records (in Chinese): [bench tests](https://github.com/pcpcchen-coder/Open_Duck_Mini/blob/v2/nous_duck/hardware/tracks/bench-test.md), [first drive and turning](https://github.com/pcpcchen-coder/Open_Duck_Mini/blob/v2/nous_duck/docs/adr/ADR-0027-tracks-heading-feedback.md), [straight runs](https://github.com/pcpcchen-coder/Open_Duck_Mini/blob/v2/nous_duck/docs/validation/nav-firstrun-line-2026-12-20.md).

**Only calculated or checked in CAD**

- Part fit, clearances and bolt lengths, checked against the servo model in this repository.
- Static tipping angle: about 30° forwards and backwards, 32° sideways. This is an estimate, because the duck's real centre of mass has not been measured.
- Loads on the idler bolt and slot (hand calculation).

**Not tested**

- Carpet, door sills, slopes.
- Long runs, servo and PLA temperature under load, belt stretch and wear.
- Going back to legs.

**Known limits**

- It is slow. The top speed used is 0.11 m/s, and the drive servos are nearly at their limit there.
- The idler mount is the weakest point. An overtightened bolt dents the PLA. Check the nut again after the first hours of use.
- The base is about 27 cm wide, wider than the duck's body.

## Source

There is no STEP file. The parts are generated by Python scripts as meshes. The source is in the author's fork: [`nous_duck/hardware/tracks/cad`](https://github.com/pcpcchen-coder/Open_Duck_Mini/tree/v2/nous_duck/hardware/tracks/cad). Dimensions are in `tracks_cad/params.py`.
