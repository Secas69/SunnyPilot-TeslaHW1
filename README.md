> **Fork notice:** This repository is a fork of [sunnypilot/sunnypilot](https://github.com/sunnypilot/sunnypilot), which is a fork of [commaai/openpilot](https://github.com/commaai/openpilot). Built for the purpose of adding **Tesla Hardware 1** support to sunnypilot. The HW1/AP1 work is based on [xnor](https://github.com/xnor-tech/openpilot), is the successor of [Tinkla (Unity)](https://github.com/BogGyver/openpilot).
## Background
This project was initially meant to support StarPilot, but due to the time it took to swap between OS even with the new [`op fork`](tools/op.sh) tool, sunnypilot with its recent update [v2026.001.000](https://github.com/sunnypilot/sunnypilot/releases/tag/v2026.001.000) (2026-05-06) adding support for both comma 3X & 4 became an easy target for porting.
## Installation
### Prerequisites
- **Device:** comma 3X or comma 4
- **Harness:** [xnor harness](https://xnor.shop) 
- **Vehicle:** Tesla HW1/AP1 (Model S 2015, Model X 2016 tested). HW2 may work, untested. Pre-AP unsupported until AP1/AP2 reach feature parity with other cars.

### Install
#### comma UI
When requested for a custom install URL, use:
```
Secas69/master
```

#### SSH
Generate an SSH key (`ssh-keygen -t ed25519`), add it to GitHub, then on the device go to **Settings > Developer > SSH Keys** and enter your GitHub username.

SSH into the device (`ssh comma@<device-ip>`) and run:
```bash
cd /data && rm -rf openpilot
git clone --depth 1 --shallow-submodules --recurse-submodules -b master https://github.com/Secas69/SunnyPilot-TeslaHW1.git openpilot
cd openpilot
op setup
op build -j2 2>&1 | tee /data/build.log
sudo reboot
```
If AGNOS versions differ, `op fork <N>` updates the OS automatically before reboot. No `fork` after swap? Run `/data/forks/Secas69_SunnyPilot-TeslaHW1/tools/op.sh fork list`.


## Branches

This fork has exactly two branches:

| Branch | Content |
|--------|---------|
| `master` | sunnypilot `master` + the Tesla HW1 changes. Dosnt work right now. |
| `dev` | should work but idk  |

Both are buildable source branches (`op build` on the device). There are no `*-prebuilt` branches:
sunnypilot's own `dev`/`staging` branches are generated snapshots with vendored submodules and
prebuilt binaries, which cannot be used as a base for source changes.

The Tesla HW1 vehicle support itself lives in the `opendbc` submodule, which points at
[`Secas69/opendbc`](https://github.com/Secas69/opendbc) branch `hw1`
(`sunnypilot/opendbc` master + the HW1 patch set).

## Updating from sunnypilot

sunnypilot rewrites its own `master` history via CI, so do **not** try to rebase the old fork
commits - merge a fresh sunnypilot checkout in instead:

```bash
# in a clone of this fork
git remote add sp https://github.com/sunnypilot/sunnypilot.git   # or fetch into a local clone
git fetch sp master
git checkout dev
git merge sp/master
# resolve conflicts in favour of the Tesla HW1 side where they collide,
# take upstream where it fixed the same thing
git push origin dev
git checkout master && git merge dev && git push origin master
```

After a sunnypilot update, re-check the `opendbc` side as well: if `sunnypilot/opendbc` master moved,
the `hw1` branch has to be rebased onto it (`git -C opendbc_repo pull --rebase spopendbc master`)
and the submodule pin in this repository bumped.

## Upstream Updates
| Upstream | Branch | Last Commit |
|----------|--------|-------------|
| [sunnypilot/sunnypilot](https://github.com/sunnypilot/sunnypilot) | `master` | `6732fcc52` (2026-11-25) |
| [sunnypilot/opendbc](https://github.com/sunnypilot/opendbc) | `master` | `b928e4a2c` (2026-11-25) |
| [xnor-tech/openpilot](https://github.com/xnor-tech/openpilot) | `xnor-dev` | `eae878da2` (2026-04-25) |
| [xnor-tech/opendbc](https://github.com/xnor-tech/opendbc) | `master-xnor` | `78039539` (2026-04-25) |
| [xnor-tech/panda](https://github.com/xnor-tech/panda) | `master-xnor` | `56920ec6` (2026-04-11) |

## Tesla Documentation
| File | Purpose |
|------|---------|
| [`imports_to_maintain.md`](https://github.com/Secas69/opendbc/blob/hw1/opendbc/car/tesla/imports_to_maintain.md) | Tracks all HW1 changes from xnor-tech/StarPilot that must be preserved across upstream merges, with diff commands and merge checklist |
| [`todo_HW1.md`](https://github.com/Secas69/opendbc/blob/hw1/opendbc/car/tesla/todo_HW1.md) | Comprehensive improvement TODO list for Tesla HW1 (AP1) (Model S/X 2014-16) covering missing signals, safety, longitudinal/lateral control, UI, and more |

## Features
- **Support for Tesla Legacy:** Yes
- **`op fork`:** Yes
- **Bridge Toggle:** Yes
- **Planned by P6g9YHK6 (i will not do it) :**
  - [ ] Feature parity with other openpilot-supported cars
  - [ ] HW2/AP2 support
  - [ ] Pre-AP support
  - [ ] Local web UI independent from SunnyLink
  - [ ] Prototype replacement of Tesla app

<h3>GitHub Sponsor</h3>

## Speed Limit Controller

The speed limit controller is ported from [FrogPilot](https://github.com/FrogAi/FrogPilot) (MIT licensed),
see the
[FrogPilot Speed Limit Controller section](https://github.com/FrogAi/FrogPilot#-speed-limit-controller-slc)
for the upstream description. Menu names differ slightly from theirs.

It is off by default and lives behind **Settings -> Cruise -> Enable FrogPilot Speed Limit Controller
Logic**. While enabled it adds a **Speed Limit Control** panel next to Cruise; the switch is mirrored at
the top of that panel. All of its settings are persistent parameters and survive switching the master
switch off and on again.

What it does, per cycle:

- **Sources**: the car's own dashboard limit (brand dependent), the OpenStreetMap data from mapd
  (including the upcoming limit for lookahead), the camera sign reader (`speed_limit_reader`) and the
  navigation route. Which one wins is configurable: a fixed priority order, always the highest or
  always the lowest reported limit.
- **Camera sign reader**: SignNet finds the signs in the top band of the road camera frame and a
  classifier reads their number, both from
  [sunnypilot.smartspeed](https://github.com/cristianku/sunnypilot.smartspeed) (MIT code, weights
  CC BY-NC-SA 4.0 - non-commercial, see `openpilot/sunnypilot/speed_limit_reader/assets/models/NOTICE.md`).
  It runs on the CPU with two threads at batch priority, kept off the camera's isolated core, samples
  about once a second and publishes a number once it has seen it in two consecutive samples. A single
  reading is taken at once only when it is very sure (95 %) and within 20 km/h of a fresh map or
  dashboard limit (25 km/h while driving above 100 km/h, where a sign stays in view longer) - without
  such a reference every reading has to be seen twice. The number then stays
  until another one is confirmed, or for two minutes without one. It knows the European and US sign sets; `SLCSignUnit` picks km/h (default) or mph,
  independently of the unit shown on screen.
- **Offsets** per speed band (km/h bands in metric, mph bands in imperial), a **fallback** when no
  source knows a limit (keep the last limit, keep the set speed, or ask for experimental mode), an
  optional **confirmation** for limit changes (always in the low speed band, otherwise per direction;
  gas accepts, brake or 30 s denies), **match on engage** and an **override** that keeps the speed you
  held after pressing the gas.
- **Test Info**: a second cyan sign in the HUD shows the speed the controller would set right now. It
  changes nothing - the only visible difference is the sign, and Speed Limit Assist keeps working
  exactly as before. Without Test Info the controller owns the set speed and Speed Limit Assist is
  blocked, so only one of them ever changes the speed.
- **Mapbox fallback** (optional): with your own public Mapbox token, a limit is looked up online when
  none of the sources knows one. Each lookup sends the last few hundred metres to Mapbox as a two point
  trace (the previous and the current position), so only use it if that is fine for you. Lookups are
  rate limited, share the free monthly allowance and a failed or rejected lookup never changes the
  speed; the token is never written to the logs.

The compact (mici) UI has the same panel, but no Mapbox settings and no Test Info: there is no room
for the second sign.

Not implemented yet: FrogPilot's **Speed Limit Filler**, which learns limits from the camera per road.
This fork's mapd does not publish way ids, so it needs a different key (position based) - open decision.

## Angle Steering Engagement

This fork's angle-steering engagement safety work is split into phases. Panda safety C code is
unchanged; safety remains the authority and the limits below are not loosened.

### Phase 1: one-frame measured-angle anchor

`apply_std_steer_angle_limits` and `apply_steer_angle_limits_vm` in `opendbc/car/lateral.py` now take
`lat_active_prev`. On the rising edge of `latActive` the first active frame holds the measured steering
angle as a one-frame anchor, then ramps normally. This is wired into the Tesla modern and Legacy
HW1/HW2/HW3, BYD, Nissan, PSA and Toyota LTA/angle controllers. Ford uses the curvature path and is
intentionally not affected.

### Phase 2: engagement gate and blocked-steering resync

- **LateralEngagementGate** in `openpilot/sunnypilot/selfdrive/controls/lib/angle_engagement.py`
  defers the `latActive` rising edge until every non-silent/non-noOutput panda reports controls allowed
  (`controlsAllowed`; with MADS available `controlsAllowed` or `controlsAllowedLateral`). Release is
  latched for the engagement, and the gate fails open when `pandaStates` is missing or empty
  (replay/sim). It logs `lateral_engage_gate` and `lateral_engage_gate_stuck`.
- **SteeringBlockMonitor** watches `safetyTxBlocked` deltas from the 10 Hz `pandaStates` with per-brand
  thresholds scaled to steering TX rate: Tesla/BYD/Toyota 50 Hz 4/8, hold 3 cycles; Nissan 100 Hz
  8/15, hold 2; PSA 20 Hz 2/4, hold 6. A block is confirmed over 2 samples (or immediately at the
  higher threshold). A short resync drops `CC.latActive` while LaC keeps running and re-anchors via the
  Phase 1 measured-angle anchor. Cooldown is 100 cycles, max 3 resyncs per engagement, a 5 s clean
  window re-arms the budget, and stale `pandaStates` (>1 s) clears `block_detected`. `block_detected`
  forces `steer_limited_by_safety` for the existing saturation alert. Brand list `ANGLE_STEER_TX_HZ`:
  tesla, byd, toyota, nissan, psa.

### Safety limits per brand

| Brand / car | Safety model | Vehicle model / constants | Max angle | TX rate | Notes |
|-------------|--------------|---------------------------|-----------|---------|-------|
| Tesla modern (Model Y) | `tesla` | VM Model Y: steer_ratio 12.0, wheelbase 2.89, slip -0.0005803744 | 360 deg | 50 Hz | Lateral accel/jerk limits 3.5886 m/s2 / m/s3 |
| Tesla Legacy (Model S HW3) | `teslaLegacy` | VM Model S HW3: steer_ratio 15.0, wheelbase 2.96, slip -0.0005666493 | 360 deg | 50 Hz | HW1/HW2 EPAS RX 25 Hz |
| BYD Atto 3 | `byd` | VM: wheelbase 2.72, steer_ratio 14.8, slip -0.0006166479 | 390 deg | 50 Hz | `MAX_ANGLE_RATE` 5 deg/20ms; `dashcamOnly` |
| Nissan | `nissan` | - | 600 deg | 100 Hz | Rate up [5, 0.8, 0.15] / down [5, 3.5, 0.4] at 0/5/15 m/s; LKAS torque reduction when `steeringPressed` |
| PSA | `psa` | - | 390 deg | 20 Hz | Rate up [2.5, 1.5, 0.2] / down [5, 2, 0.3] at 0/5/25 m/s; EPS status 2->3->4; `dashcamOnly` |
| Toyota angle RAV4 TSS2 2023 LTA | `toyota` | - | 94.9461 deg | 50 Hz | Rate up [0.3, 0.15] / down [0.36, 0.26] at 5/25 m/s; `MAX_USER_TORQUE` 500 |

### Tesla Legacy EPAS EAC_INHIBITED latch and Phase 2.3 diagnostics

- In `opendbc/car/tesla/carstate.py`, EPAS `eacStatus` `EAC_INHIBITED` maps to `steerFaultTemporary`.
  The controller gates `lat_active` with `hands_on_level < 3`; safety disengages on
  `hands_on_level >= 3` or `EAC_INHIBITED` with error code 9.
- Hardware latches the inhibit until a power cycle: the route `0000000f` incident persisted for more
  than 20 min and into the next route, with only `type=0` inactive frames sent afterwards. In-band
  recovery retry (`type=1` `ANGLE_CONTROL` at measured angle) is **not implemented** because it is not
  bench-tested; the logs show evidence neither for nor against it.
- Phase 2.3 diagnostics are Tesla-only cloudlog events `tesla_steer_fault_temporary_onset`,
  `tesla_steer_fault_temporary_persistent` (>=5 s, `error=True`), `tesla_steer_fault_temporary_clear`
  and `tesla_steer_fault_permanent_onset` in `openpilot/selfdrive/car/car_events.py`. No alert or
  control behavior changed.
- Bench procedure (not yet bench-tested): on a bench/off-road Tesla Legacy, capture 0x370 EPAS status
  and 0x488 type/angle. First test inactive `type=0` at measured angle (baseline, does not recover),
  then controlled `type=1` `ANGLE_CONTROL` at measured angle. Pass means `EAC_INHIBITED` returns to
  `EAC_ACTIVE`/`EAC_AVAILABLE`; fail means it stays inhibited. Also test a transient hands-on inhibit
  against a latched inhibit. If there is no in-band recovery, a full vehicle power cycle is required.

### Phase 3: upstream status

[commaai/opendbc#4098](https://github.com/commaai/opendbc/pull/4098) (angle steering steps from last
inactive angle) was closed unmerged on 2026-11-23. This fork fixes the issue on the openpilot side and
leaves panda safety unchanged. An upstream safety change remains separate and upstream-first, and
requires a firmware build plus bench testing.

### Testing and CI

- Phase 1/2 regression tests: `opendbc/car/tests/test_angle_steering_engage.py` covers the 14->0
  incident vector and controller tests; `openpilot/sunnypilot/selfdrive/controls/lib/tests/test_angle_engagement.py`
  covers the gate, monitor and `ControlsExt.update_lateral_active` integration;
  `openpilot/selfdrive/car/tests/test_car_events.py` covers the Tesla steering-fault diagnostics
  including the 5 s persistence boundary; `opendbc/car/tests/test_angle_safety_params.py` checks
  cross-brand vehicle-model/safety-constant consistency; `opendbc/car/tests/test_angle_steering_scenarios.py`
  runs the per-brand scenario matrix: engage-in-curve, hands-on/override where the brand has a
  controller path (Tesla `hands_on_level`, Toyota torque, Nissan/PSA override, BYD via `latActive`
  disengage from the override state), standstill/stop&go, and gas/MADS controller-invariance checks.
- Local replay validation (not part of this repo): route `0000000f` segments 64-66 had 14 blocked active
  frames before and 0 after the Phase 1 anchor fix.
- Safety tests run on device (`test_tesla`, `test_byd`, `test_nissan`, `test_psa`).

## Other Documentation
- [commaai/openpilot wiki - Tesla](https://github.com/commaai/openpilot/wiki/Tesla) — Official commaai documentation on Tesla hardware compatibility, flashing, and general openpilot/Tesla usage. Useful reference for HW1/HW2 support setup and troubleshooting.
- [CARS.md](https://github.com/commaai/openpilot/blob/master/docs/CARS.md) — Official list of supported vehicles and their feature coverage in openpilot.
