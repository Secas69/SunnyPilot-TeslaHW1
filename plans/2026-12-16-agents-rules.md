# Agent rules: AGENTS.md, plans folder and pointer file

Date: 2026-12-16
Branches: dev and master

## Goal

Give AI agents working in this repository binding rules: never commit personal data or paths outside the
repository, always write and commit a plan first, check the work against the plan before every commit, and
have every code change reviewed by an independent subagent until no bugs remain before any commit or pull
request. Create the `plans/` folder and the agent entry files.

## Scope

- New: `plans/README.md`, this plan, `AGENTS.md`
- New pointer file: `.github/copilot-instructions.md` (GitHub Copilot -> `AGENTS.md`). `CLAUDE.md` is
  excluded by the repository `.gitignore` (upstream agents section) and is not committed.
- Fix: the F4 sentence in `README.md` (wrong during review: the panda submodule has no stm32f4 board, but
  deprecated F4 hardware is refused/skipped, not a no-op, and the Rivian long flasher is still present).
- Out of scope: code, submodules.

## Steps

- [x] Create `plans/README.md` (naming scheme and plan template).
- [x] Create this plan and commit it first (`plan: ...`).
- [x] Write `AGENTS.md` with the hard rules (privacy, plan first, plan-match check, subagent review) and
      the repository guidance (branches and submodule model, update flow, tests and lint, AI policy,
      licensing, safety, commit style, README conventions).
- [x] Add pointer file for tools that expect their own filename (`.github/copilot-instructions.md`
      referring to `AGENTS.md`; `CLAUDE.md` is gitignored upstream and stays uncommitted).
- [x] Independent subagent review of the new files (privacy, factual accuracy, consistency with the repo).
- [x] Fix findings (F4 handling in `AGENTS.md` and `README.md`, safety tests are host-side opendbc suites,
      `ports-test` branch note, NOTICE path, `op build` args, README bold lead-ins) and re-review until no
      findings remain.
- [x] Check the diff against this plan, mark the checklist, commit (`docs: ...`).
- [x] Apply both commits to `master` and push `dev` and `master`.

## Verification

- [x] `git diff` touches only the files listed in Scope.
- [x] Privacy scan of the new files: no local paths, real names, private emails, tokens, serials or route
      IDs.
- [x] Every claim (commands, paths, submodule names, limits) checked against the repository.
- [x] Tests/lint: not applicable (documentation only); privacy scan run instead.
- [x] Plan-match check: diff matches scope (AGENTS.md, .github/copilot-instructions.md, plans/, README F4 fix)
- [x] Independent subagent review: round 1 (deepseek-v4.1-flash) privacy APPROVED, factual findings fixed;
      round 2 APPROVED (no remaining findings)

## Status

- [x] in progress
- [x] done
