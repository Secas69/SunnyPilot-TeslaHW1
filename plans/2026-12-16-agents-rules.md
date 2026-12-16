# Agent rules: AGENTS.md, plans folder and pointer files

Date: 2026-12-16
Branches: dev and master

## Goal

Give AI agents working in this repository binding rules: never commit personal data or paths outside the
repository, always write and commit a plan first, check the work against the plan before every commit, and
have every code change reviewed by an independent subagent until no bugs remain before any commit or pull
request. Create the `plans/` folder and the agent entry files.

## Scope

- New: `plans/README.md`, this plan, `AGENTS.md`
- New pointer files: `CLAUDE.md`, `.github/copilot-instructions.md`
- Out of scope: code, submodules, `README.md`

## Steps

- [ ] Create `plans/README.md` (naming scheme and plan template).
- [ ] Create this plan and commit it first (`plan: ...`).
- [ ] Write `AGENTS.md` with the hard rules (privacy, plan first, plan-match check, subagent review) and
      the repository guidance (branches and submodule model, update flow, tests and lint, AI policy,
      licensing, safety, commit style, README conventions).
- [ ] Add pointer files for tools that expect their own filename (`CLAUDE.md`,
      `.github/copilot-instructions.md`) that refer to `AGENTS.md`.
- [ ] Independent subagent review of the new files (privacy, factual accuracy, consistency with the repo).
- [ ] Fix findings, re-review until no findings remain.
- [ ] Check the diff against this plan, mark the checklist, commit (`docs: ...`).
- [ ] Apply both commits to `master` and push `dev` and `master`.

## Verification

- [ ] `git diff` touches only the files listed in Scope.
- [ ] Privacy scan of the new files: no local paths, real names, private emails, tokens, serials or route
      IDs.
- [ ] Every claim (commands, paths, submodule names, limits) checked against the repository.
- [ ] Tests/lint: not applicable (documentation only).
- [ ] Plan-match check: pending
- [ ] Independent subagent review: pending

## Status

- [ ] in progress
- [ ] done
