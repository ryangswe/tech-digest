---
name: checkpoint
description: Verify a completed step before calling it done — typecheck, tests, build and the workflow check, then a live check of anything observable. Use after integrating a step, at a milestone boundary, and before asking for review or a merge.
---

# Checkpoint

Run every stage; do not skip one because the change "looks safe". Take the commands from the
**Commands** section of the instructions file (`AGENTS.md`, or `CLAUDE.md` in Claude Code). If a
stage has no command there, say so and skip it.

First, confirm the checkout holds no work from an unattended agent (`agent/` or `copilot/` branch,
which is read as a diff only under the `unattended-agent-prs.md` rule in `.claude/rules/` or
`.agents/rules/`):

```sh
python3 .agent-workflow/check.py --trust-checkout
```

If it exits non-zero, or you know the work came from an unattended pull request (the script only
sees branches that still exist), stop without running any stage and report why: that work's builds
and tests run in its CI (`gh pr checks <n>`). If an agent branch was started from your own work, go
on only when you can match every commit in `D..HEAD` by hash to one you or your lead made
(`git reflog` lists your own `commit:` entries), never by author name, and say so.

1. **Typecheck / lint**, if the project has one.
2. **Tests**: the full suite.
3. **Build**, if the project has a build step.
4. **Workflow check**: `python3 .agent-workflow/check.py` (instructions budget, skills, rules,
   decisions, plans).

If any stage fails, stop and report it with its check record (below). Do not move to the next
stage, and do not describe the step as done.

5. **Live check**, only if the step changed something observable in a running surface (a page, a
   server, a CLI's output). Start it the way the instructions file describes, exercise the change,
   and check logs and the console for errors. For changes nothing can render yet, skip this and say
   why.

## Report

For a stage skipped because the instructions file names no command for it, write one line saying so.
Report each stage that ran as a check record: the command, its exit status and its last lines, up to
five for a pass and up to twenty for a failure.

```text
$ python3 -m unittest
exit 0
Ran 212 tests in 4.031s

OK
```

For a live check, the record is what you ran or opened and what you saw, in a line or two. Before
copying output, cut any line that shows a token, a key or an environment value, and shorten
home-folder paths to `~`. Pull request descriptions in public repositories are public.

Put the records together in one block, then end with one line: is the step verified? If it is, say
this is a good point to commit. Paste that block, unchanged, at the end of the pull request
description, and in a full-level plan into the completion summary's `Checks:` field. A claim that
work is done carries its records; "tests pass" on its own is not evidence.
