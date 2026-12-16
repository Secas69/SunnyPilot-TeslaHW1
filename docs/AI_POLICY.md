# AI policy

## TL;DR

AI is fine. This fork is vibecoded myself - use whatever tools you want, however you want. No essay about
how you wrote it, no quiz on every line, no mandatory test logs. Just send it (see
[CONTRIBUTING.md](CONTRIBUTING.md)).

If you are an AI agent working in this repo, also follow [`AGENTS.md`](../AGENTS.md): plan first, no
personal data, and an independent subagent review before every commit or PR.

## What that means

- **Use AI for everything:** code, issues, PRs, comments, docs, commit messages. Nobody will close your PR
  because you cannot explain your diff or because a model wrote it.
- **Disclosure is optional.** An `Assisted-by:` trailer or a line in the PR is welcome and helps reviewers
  know where to look, but it is not required.
- **No hard standard for tests or evidence.** Tests, logs or "works on my comma" are nice to have; if you
  don't have them, open the issue or PR anyway.
- **No AI-generated media in issues or PRs.** No AI images, diagrams or videos. If you need a picture,
  scribble it in Paint (or whatever you actually drew it with) and post that.
- **Review:**
  - AI agents: an independent subagent reviews the change before any commit or PR, as described in
    [`AGENTS.md`](../AGENTS.md) (rule 4). No commit or PR while the review still reports bugs.
  - Everyone else: review is best effort. The maintainer looks at issues and PRs when there is time and
    interest; nothing is guaranteed to be reviewed, merged or answered. If you need something, fork it.
- **Common sense stays:**
  - Don't post personal data, credentials, tokens or API keys in issues or PRs; redact what you don't want
    public (including logs and routes).
  - This is an experimental, vibecoded driving-assistance fork. AI gets things wrong, nothing here is
    tested to upstream standards - use it at your own risk as a hobby project. The LICENSE still applies.

## Upstream

This policy is only for this fork. PRs to [sunnypilot](https://github.com/sunnypilot/sunnypilot) or
[openpilot](https://github.com/commaai/openpilot) follow their rules, and those are much stricter (e.g.
sunnypilot requires understanding and testing what you submit, disclosure and no AI-generated media).
Don't be surprised if upstream rejects a vibecoded PR.
