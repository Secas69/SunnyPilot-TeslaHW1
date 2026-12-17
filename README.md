This repository is a fork of [sunnypilot/sunnypilot](https://github.com/sunnypilot/sunnypilot), which is a fork of [commaai/openpilot](https://github.com/commaai/openpilot). Built for the purpose of adding **Tesla Hardware 1** support to sunnypilot. The HW1/AP1 work is based on [xnor](https://github.com/xnor-tech/openpilot), is the successor of [Tinkla (Unity)](https://github.com/BogGyver/openpilot).
### Prerequisites
- **Device:** comma 3X or comma 4 or clone
- **Harness:** Some harness for your car duh. Tesla harness from here -> [xnor harness](https://xnor.shop)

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
| `master` | mostly stable |
| `dev` | should work but idk  |



this will be the openpilot i use vibecoded and copied with all the features from all the forks

lets see how much tech dept i can accumulate before i will get bored of this 

TeslaHW1 focused but with support for all the cars ever (if i can copy paste solutions from somewhere im not gona do it myself)
Just open an issue or pull request if you want something


Ai summary of everything below 
--------------------------------------------------------------------


**What this fork is.** This repository is a fork of
[sunnypilot/sunnypilot](https://github.com/sunnypilot/sunnypilot) (itself a fork of
[commaai/openpilot](https://github.com/commaai/openpilot)) that adds **Tesla Hardware 1 (AP1)** support. The
HW1/AP1 work is based on [xnor](https://github.com/xnor-tech/openpilot), the successor of
[Tinkla (Unity)](https://github.com/BogGyver/openpilot). The project started out aimed at StarPilot and moved
to sunnypilot after release
[v2026.001.000](https://github.com/sunnypilot/sunnypilot/releases/tag/v2026.001.000) (2026-05-06) added
support for both comma 3X and comma 4. The focus is Tesla HW1/AP1 (Model S 2015 and Model X 2016 tested);
HW2 may work but is untested, and Pre-AP stays unsupported until AP1/AP2 reach feature parity with other cars.
The fork is maintained on two buildable source branches, `master` and `dev`; there are no `*-prebuilt`
branches (sunnypilot's generated `dev`/`staging` snapshots vendor submodules and prebuilt binaries and cannot
be a source base).

**Where everything comes from.**
- **Base:** sunnypilot `master`. Because sunnypilot rewrites its own `master` history via CI, the fork merges a
  fresh sunnypilot checkout instead of rebasing old fork commits.
- **Tesla HW1/AP1 vehicle support:** the xnor-tech openpilot/opendbc/panda work, imported as the complete
  state of [P6g9YHK6/SunnyPilot-TeslaHW1](https://github.com/P6g9YHK6/SunnyPilot-TeslaHW1). It lives in the
  submodules: `opendbc` points at [`Secas69/opendbc`](https://github.com/Secas69/opendbc) branch `hw1`
  (sunnypilot/opendbc master plus the HW1 patch set), `panda` at
  [`Secas69/panda`](https://github.com/Secas69/panda) branch `f4` (sunnyhaibin/panda plus the deprecated F4
  device constants).
- **Multi-panda / USB-panda stack:** ported from xnor-tech/openpilot `xnor-dev`.
- **PitStop local web UI:** comes with the P6g9YHK6/SunnyPilot-TeslaHW1 import (`openpilot/pitstop`, toggle in
  the Developer settings).
- **Speed Limit Controller (`dev`):** ported from [FrogPilot](https://github.com/FrogAi/FrogPilot) (MIT).
- **Camera sign reader (`dev`):** SignNet and the 65-class classifier from
  [cristianku/sunnypilot.smartspeed](https://github.com/cristianku/sunnypilot.smartspeed) (code MIT, weights
  CC BY-NC-SA 4.0 non-commercial, see
  `openpilot/sunnypilot/speed_limit_reader/assets/models/NOTICE.md`).
- **Models (`dev`):** the sign-reader ONNX files and the driver monitoring model are vendored as plain blobs
  (this repo's LFS download endpoint is a read-only mirror); the stock runner's static driving model is
  provisioned from the public defaults manifest for the checkout's tinygrad pin whenever it is missing or
  incompatible.
- **Upstream pins:** sunnypilot `master` is synced at `6732fcc52` and sunnypilot/opendbc `master` at
  `b928e4a2c` (both 2026-11-25); the tracked xnor-tech pins (openpilot `xnor-dev`, opendbc and panda
  `master-xnor`) and the HW1 commits to keep are listed in `imports_to_maintain.md`.
- **Tesla documentation:** [`imports_to_maintain.md`](https://github.com/Secas69/opendbc/blob/hw1/opendbc/car/tesla/imports_to_maintain.md)
  tracks all changes from xnor-tech plus StarPilot-specific fixes that must survive upstream merges (with diff
  commands and merge checklist); [`todo_HW1.md`](https://github.com/Secas69/opendbc/blob/hw1/opendbc/car/tesla/todo_HW1.md)
  is the improvement TODO list for AP1 (Model S/X 2014-16).

**What I did.**
- Imported the complete Tesla HW1 fork state and made it build in this fork: two-branch model, opendbc `hw1`
  and panda `f4` submodules, `op.sh` fixes, CI cleanup (only workflows that can run in a fork), lint and
  dependency fixes, opendbc bumps.
- **Multi-panda / USB-panda:** ported xnor's stack (one pandad instance per connected panda, USB transport
  for external pandas).
- **Fixes:** updater candidate venv provisioning and swap fixes, update connectivity start-gate opt-out,
  driver monitoring model restore and refresh after the 1.0 tinygrad bump, stock driving model provisioning
  for the Default runner (including Blendful with Default), Sunnylink UI restart after a settings restore,
  metric toggle on by default, realtime survives an offline AGNOS core, chestnut model load hardening.
- **Speed Limit Controller (`dev`):** ported FrogPilot's speed limit controller behind **Settings -> Cruise ->
  Enable FrogPilot Speed Limit Controller Logic** (off by default, own **Speed Limit Control** panel next to
  Cruise, persistent parameters). Not implemented: FrogPilot's Speed Limit Filler.
- **Angle Steering Engagement (`dev`):** safety work for angle-steering cars in phases 1-4: measured-angle
  anchor, engagement gate plus blocked-steering resync, Tesla Legacy EPAS `EAC_INHIBITED` handling and
  diagnostics, per-brand safety-limit/TX-rate tables, regression and scenario-matrix tests, safety-param CI
  check and docs. Panda safety C code is unchanged.
- **Dashcam auto upload (`dev`):** a **Dashcam** panel and daemon that uploads the complete camera and log
  files of finished segments to the configured openpilot backend under the user's own limits.
- **Sentry Mode (`dev`):** parked continuous recording, event segment marking and cloud upload.
- **More `dev` work:** the camera sign reader models and the driver monitoring model vendored as plain blobs,
  CI checks (static analysis, unit tests, opendbc angle steering and Tesla safety tests, cereal schema
  against upstream), and 14 car ports (HKG, Honda/Acura, GM/Ford) plus a firmware fingerprint batch in
  opendbc `hw1`.

**How it works.**
- **Install (`master`):** comma UI custom URL `Secas69/master`, or SSH shallow clone of `master`, `op setup`,
  `op build -j2`, reboot; `op fork <N>` updates AGNOS when versions differ.
- **Update from sunnypilot:** merge a fresh sunnypilot `master` into `dev` (Tesla HW1 side wins collisions,
  upstream where it fixed the same thing), push, `git checkout master && git merge dev`; afterwards rebase the
  opendbc `hw1` branch onto sunnypilot/opendbc master and bump the submodule pin.
- **PitStop:** local web UI on the device (aiohttp server, port 80 redirected to 8080), enabled with the
  PitStop toggle in the Developer settings (`PitStopEnabled`); it serves settings, backups, logs, diagnostics,
  sentry and model bundle pages.
- **Speed Limit Controller (`dev`):** each cycle it resolves the current limit from the car's dashboard
  limit (brand dependent), mapd's OpenStreetMap data (including the upcoming limit for lookahead), the camera
  sign reader and the navigation route - configurable as fixed priority, always highest or always lowest. It
  applies offsets per speed band (km/h bands in metric, mph in imperial), a fallback when no source knows a
  limit (keep last limit, keep set speed, ask for experimental mode), optional confirmation for limit changes
  (always in the low speed band, otherwise per direction; gas accepts, brake or 30 s denies), match on engage
  and an override that keeps the speed you held after pressing the gas. The camera reader runs on the CPU (two
  threads, batch priority, off the camera's isolated core), samples about once a second and publishes a number
  only after two consecutive samples (a single reading at once only when >= 95 % sure and within 20 km/h of a
  fresh map or dashboard limit, 25 km/h while own speed is above 100 km/h); the number stays until another is
  confirmed or for two minutes without one. It knows the European and US sign sets; `SLCSignUnit` picks km/h
  or mph for signs independently of the displayed unit. **Test Info** shows the speed the controller would set
  right now as a second cyan sign and changes nothing (Speed Limit Assist keeps working); without Test Info
  the controller owns the set speed and blocks Speed Limit Assist. The optional Mapbox fallback looks up
  unknown limits with your own public token; each lookup sends the last few hundred metres as a two point
  trace, is rate limited and the token is never logged. The compact mici UI has the same panel without Mapbox
  settings and Test Info.
- **Angle Steering Engagement (`dev`):** panda safety stays the authority. Phase 1 holds the measured steering
  angle as a one-frame anchor on the `latActive` rising edge (`opendbc/car/lateral.py`; Tesla modern and
  Legacy HW1/HW2/HW3, BYD, Nissan, PSA, Toyota LTA/angle; Ford's curvature path is unaffected). Phase 2 adds
  `LateralEngagementGate` (defers the `latActive` rising edge until every non-silent/non-`noOutput` panda
  reports controls allowed, fails open without panda states) and `SteeringBlockMonitor` (watches
  `safetyTxBlocked` deltas with per-brand thresholds, confirms over 2 samples and resyncs by dropping and
  re-anchoring `latActive`; cooldown 100 cycles, max 3 resyncs per engagement). Phase 2.3 maps Tesla Legacy
  EPAS `EAC_INHIBITED` to `steerFaultTemporary`, gates lateral engagement with `hands_on_level < 3`; safety
  disengages with error code 9 and the hardware latches until a power cycle; diagnostics are Tesla-only
  cloudlog events. Upstream panda safety changes remain separate and upstream-first
  ([commaai/opendbc#4098](https://github.com/commaai/opendbc/pull/4098) closed unmerged).
- **Dashcam auto upload (`dev`):** the daemon starts only while the master switch is on, detects what the
  configured backend supports (comma connect or Konik), uploads the files of finished segments newest route
  first via batch upload URLs, with daily GB budget (0 = no limit), wifi-only rule, throttling and
  retry/backoff; uploaded files are marked with an extended attribute.
- **Sentry Mode (`dev`):** parked continuous recording (loggerd, encoderd, camerad, sensord, micd), a
  `SentryParked` route boundary, motion arming/warning/alarm policy, event segment marking and retention
  cleanup, qlog patching for cloud timelines, upload with budget/retry, UI panel, status heartbeat and
  pitstop endpoints.
- **Multi-panda / USB-panda:** pandad runs one instance per panda (internal SPI plus libusb for external USB
  pandas); each panda gets `bus_offset = index * 4`, its own `safetyConfigs[i]` (falling back to SILENT), DFU
  recovery/flashing, and `num_pandas` limits the firmware query and fingerprinting to existing buses. The
  panda submodule has no stm32f4 board; deprecated F4 (white/black) pandas are not in
  `Panda.SUPPORTED_DEVICES`, so `pandad.flash_panda` skips them with a warning and `Panda.flash()` refuses
  them.
- **Roadmap:** Tesla Legacy support, `op fork` and the PitStop local web UI are available. Planned by
  P6g9YHK6 (not done here): feature parity with other openpilot-supported cars, HW2/AP2 support, Pre-AP
  support and a prototype replacement for the Tesla app.
- **More docs:** [commaai/openpilot wiki - Tesla](https://github.com/commaai/openpilot/wiki/Tesla),
  [CARS.md](https://github.com/commaai/openpilot/blob/master/docs/CARS.md).
