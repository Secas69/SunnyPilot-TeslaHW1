# Agent rules follow-up: protect other plans, no personal data in plans

Date: 2026-12-16
Branches: dev and master

## Goal

Extend the agent rules: plans must never contain personal data or paths outside the repository, and plans
written by someone else (another agent, another task or a human) must never be edited or deleted - each
task writes its own plan file.

## Scope

- `plans/2026-12-16-agents-rules-followup.md` (this plan)
- `AGENTS.md` (rule 1 lists plans as covered by the privacy rule; rule 2: no personal data in plans,
  never touch plans of others)
- `plans/README.md` (ownership and privacy note)
- Out of scope: code, submodules, `README.md`

## Steps

- [ ] Create this plan and commit it first (`plan: ...`).
- [ ] Update `AGENTS.md`: include plan files in the no-personal-data rule and add "never edit or delete a
      plan written by someone else; each task writes its own plan file".
- [ ] Update `plans/README.md`: ownership and privacy rule.
- [ ] Independent subagent review (privacy, wording, consistency), fix findings, re-review.
- [ ] Check the diff against this plan, mark the checklist, commit (`docs: ...`).
- [ ] Apply both commits to `master`, push `dev` and `master`.

## Verification

- [ ] `git diff` touches only the files listed in Scope.
- [ ] Privacy scan of changed files: no personal data, local paths, names, emails, tokens, IDs.
- [ ] Wording consistent with the existing Hard rules.
- [ ] Tests/lint: not applicable (documentation only).
- [ ] Plan-match check: pending
- [ ] Independent subagent review: pending

## Status

- [ ] in progress
- [ ] done
