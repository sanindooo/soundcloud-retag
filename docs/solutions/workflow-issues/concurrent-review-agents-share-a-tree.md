---
module: development-workflow
date: 2026-08-28
problem_type: workflow_issue
component: tooling
severity: high
applies_when:
  - "Running several review or analysis agents in parallel over one working tree"
  - "Any agent in the set can run shell commands, regardless of how it was briefed"
  - "A review involves proving a test fails, or otherwise mutating code to observe behaviour"
symptoms:
  - "A reviewer reports a severe finding quoting code that is not in the tree"
  - "A quoted line includes text no author would have written"
  - "Two agents report contradictory states for the same file in the same run"
tags:
  - multi-agent
  - code-review
  - mutation-testing
  - race-condition
  - agent-orchestration
  - false-positives
---

# Concurrent review agents share a working tree, and will read each other's experiments

## Context

Five reviewer agents were dispatched in parallel over a single working tree — security, testing,
architecture, and others — each briefed as read-only. Two of them collided.

The **testing reviewer** was checking whether a safety guard was genuinely covered by tests. Reading
assertions cannot answer that, so it did the right thing: it mutated the production source to make
the guard always pass, ran the suite, watched every test still go green, and reverted. That is
textbook mutation testing, and it proved a real P1 coverage gap that no amount of reading would have
surfaced. It reverted cleanly and truthfully reported the tree as clean.

One caveat on "clean", learned later in this repo: a source revert does not imply clean
*derived* state. A line-move mutation preserves a file's byte count, and CPython validates a
`.pyc` against source mtime at one-second granularity plus size — so a mutate-and-restore cycle
completed inside one second can leave stale bytecode that still looks valid, and the next test
run executes the mutation after the source is restored. `git status` and `diff` both report
clean while the interpreter disagrees. See
`docs/solutions/conventions/name-the-proposition-then-watch-the-test-fail.md`.

The **security reviewer** was reading the same file during the seconds the mutation was live. It
found a disabled safety guard and reported it as a **P0**, quoting the literal source line —
including the comment `# DELIBERATELY BROKEN FOR REVIEW EXPERIMENT`.

Neither agent misbehaved. The testing agent ran a valid experiment and cleaned up after itself. The
security agent reported exactly what it read, with a correct quote and a correct severity for what
was on disk at the moment it looked. The P0 was still entirely fabricated: an artifact of the
schedule, not of the code.

It was caught because the orchestrator verified the claim against the tree before acting on it. The
file was intact; `git status` was clean. Had it trusted the report — confident, well-evidenced,
correctly quoted, from a specialist — it would have "fixed" code that was already correct, chasing a
line that no longer existed.

A second symptom from the same run points the same way: a different reviewer noticed files changing
underneath it mid-review and re-verified its findings against the current tree before reporting.
That is the correct behaviour, and it happened only because that agent happened to think of it.

## Guidance

Treat a shared working tree as mutable during any parallel review, and design for it.

- **Isolate the mutator.** Give any agent that needs to change files its own workspace — a git
  worktree or a copy of the tree — so its experiments are invisible to its peers. This is the fix
  that removes the class entirely.
- **Or serialise.** If isolation is impractical, run the mutating reviewer before or after the
  read-only ones rather than alongside them.
- **Verify severe findings against the tree before acting.** One `git status` and one read of the
  cited file. Cheap, and it catches this outright even with no other mitigation in place.
- **Read a quote of text that no longer exists as evidence of a race, not of a fix already applied.**
  The instinct to think "someone must have fixed it" is the wrong one; the finding never described
  the real code.
- **Ask mutating agents to report their mutation window.** A start and end timestamp lets you
  discount overlapping reports instead of investigating them.
- **Do not ban mutation testing.** The technique found the one defect in that run that nothing else
  would have. The problem is coordination, not the technique.

## Why This Matters

"Read-only" is a description of intent, not a property the harness enforces. Any agent that can run
a shell can write to the tree, and a briefing sentence does not change that. Once agents share a
filesystem, every read is a read of whatever the last writer left behind.

The failure mode is expensive because it does not look like a failure. A fabricated finding arrives
with a verbatim quote, a file path, a line number, and a severity — every signal you normally use to
decide a report is trustworthy. Acting on it means editing correct code, or worse, reporting a
non-existent vulnerability onward. And the one agent in this run that self-corrected did so by
initiative, not by instruction, so the safety margin was luck.

## When to Apply

All of these together make this reachable:

- More than one agent running concurrently, and
- one shared working tree or checkout between them, and
- at least one agent empowered to run shell commands or edit files, and
- any review task that involves *proving a test fails* — mutation testing, deleting a guard to
  confirm coverage, breaking a fixture, temporarily reverting a fix to reproduce a bug.

Drop any one of those and the class disappears. It is most likely in parallel code review, security
audits, and coverage assessments over a live branch — precisely the runs where a false P0 is most
likely to be believed.

## Examples

**The collision.** Testing reviewer mutates a guard to always-pass, runs the suite, reverts.
Security reviewer reads the file mid-window, reports P0 quoting
`# DELIBERATELY BROKEN FOR REVIEW EXPERIMENT`. Both reports are honest; one is fiction.

**The check that caught it.** Before acting on the P0, the orchestrator ran `git status` and read
the cited line. Tree clean, guard intact, quoted comment absent from the file. The finding was
discarded and the run's real P1 — the coverage gap the mutation test had proven — was kept.

**The self-correction.** A third reviewer observed the tree changing underneath it, re-read the
files it had already analysed, and reported against current state. Correct outcome, unreliable
mechanism: it depended on the agent choosing to look.

**The fix, next run.** Dispatch the mutating reviewer into its own git worktree; keep the read-only
reviewers on the shared tree. The mutation test still runs, still finds the coverage gap, and no
peer can observe it. Failing that, run it in its own phase and have it report the window it held.
