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

## Other Documentation
- [commaai/openpilot wiki - Tesla](https://github.com/commaai/openpilot/wiki/Tesla) — Official commaai documentation on Tesla hardware compatibility, flashing, and general openpilot/Tesla usage. Useful reference for HW1/HW2 support setup and troubleshooting.
- [CARS.md](https://github.com/commaai/openpilot/blob/master/docs/CARS.md) — Official list of supported vehicles and their feature coverage in openpilot.
