# Plans

Agent work on this repository starts with a plan that is committed **before** any code or documentation
change. The binding rules are in [`AGENTS.md`](../AGENTS.md).

## Naming

`plans/YYYY-MM-DD-<short-topic>.md`

One plan per task. Keep the file after the work is done and update its status instead of deleting it.

- Plans belong to their task: never edit or delete a plan written by another task, agent or human - create
a new plan file instead.
- Plans follow the repository privacy rule: no personal data and no paths outside the repository (see
[`AGENTS.md`](../AGENTS.md), hard rule 1).

## What a plan contains

1. **Goal** - what should be different when the task is done.
2. **Scope** - files, directories and submodules that are touched, and what is explicitly out of scope.
3. **Steps** - the planned changes in order, as a checklist.
4. **Verification** - tests, lint, device checks, plan-match check and the independent subagent review.
5. **Status** - updated as the task progresses; the reviewer verdict is recorded before the first code
   commit.

## Template

```markdown
# <Topic>

Date: YYYY-MM-DD
Branches: dev (and master if the change goes there)

## Goal
...

## Scope
- Files/directories:
- Submodules:
- Out of scope:

## Steps
- [ ] ...

## Verification
- [ ] Tests/lint:
- [ ] Plan-match check:
- [ ] Independent subagent review (reviewer, verdict):

## Status
- [ ] in progress
- [ ] done
```
