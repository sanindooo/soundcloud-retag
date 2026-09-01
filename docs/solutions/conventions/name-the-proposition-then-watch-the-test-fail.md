---
module: soundcloud_retag
date: 2026-08-31
problem_type: convention
component: testing_framework
severity: high
applies_when:
  - "Writing a test whose subject is easy to confuse with a neighbouring one (argv built vs option declared)"
  - "Adding a CLI flag that must survive both the bash wrapper and the Typer command"
  - "An assertion is load-bearing on ordering — a branch must return before some other collaborator runs"
  - "Repairing a test that stayed green through a shipped regression"
  - "Trusting a green suite as evidence that a behaviour is protected"
symptoms:
  - "`retag apply --dry` dies on a usage error while the routing test for it stays green"
  - "A repair test checks the flag string appears in help output and is read as proving the command declares it"
  - "A doc claims a `--help` check confirms the flag reaches the command through the wrapper"
  - "After restoring a mutated file from backup the test still fails and `diff -q` reports the files identical"
resolution_type: test_fix
root_cause: missing_workflow_step
related_components:
  - "development_workflow"
  - "tooling"
tags:
  - "mutation-testing"
  - "test-verification"
  - "false-green"
  - "cli-flags"
  - "bash-wrapper"
  - "typer"
  - "pytest"
  - "stale-bytecode"
---

# A green test proves only the proposition it asserts — so name it, then make it fail

## Context

`retag apply --dry` shipped broken in this repo while a test named
`"apply --dry previews apply"` passed every single run.

The bash wrapper at `retag` extracts `--dry` out of argv (`retag:48-56`), routes the first
positional to a subcommand (`retag:58-67`), and appends `--dry` back on for the subcommands that
take it (`retag:77-83`). Routing tests drive it through a test-only seam: `RETAG_DRY_ECHO=1` makes
the wrapper print its resolved argv and exit instead of exec'ing the real binary
(`retag:85-89`). The `check()` helper in `tests/test_wrapper.sh:12-24` captures that echoed string
and compares it to an expected one, so `tests/test_wrapper.sh:32` reads:

```bash
check "apply --dry previews apply"       "apply --dry"        apply --dry
```

Read the proposition that assertion actually states: *the wrapper builds the argv
`apply --dry`.* That is all. It says nothing about whether the `apply` command **declares** a
`--dry` option. Routing was correct. `apply` had no `--dry` option. The wrapper handed a
well-formed argv to a Typer command that rejected it, and the user got a usage error. The repo
now records the regression in a comment right where it happened,
`tests/test_wrapper.sh:42-44`:

> Routing assertions above only prove which argv the wrapper BUILDS. They said nothing about
> whether the command accepts it, so `retag apply --dry` shipped routing correctly to a command
> with no --dry option and died on a usage error.

The repair at the time was an `accepts()` helper (`tests/test_wrapper.sh:47-55`) that greps
`./retag <subcommand> --help` for the flag, called for the three flag/subcommand pairs at
`tests/test_wrapper.sh:56-58`. That closed the specific hole. The interesting part is what
happened next.

**The repair was also insufficient, and it took an adversarial reader to see it.** In a draft of
this very document I wrote that `./retag split --help` "confirms the flag reaches the command
through the bash wrapper rather than merely existing in argv." That claim is false, and it is
false for exactly the reason the original test was false. The wrapper short-circuits `--help`
before any of its own logic runs (`retag:41-46`):

```bash
# Let --help through untouched so it shows the top-level help.
for arg in "$@"; do
  if [ "$arg" = "--help" ] || [ "$arg" = "-h" ]; then
    exec "$VENV_DIR/bin/retag" "$@"
  fi
done
```

Every `accepts()` call exits the wrapper at line 44. The `--dry` extraction loop below it never
runs; the subcommand routing never runs. `accepts()` cannot prove the flag survives the
wrapper — the precise complement of what `check()` proves, and the precise thing I claimed it
demonstrated. An adversarial reader caught it by opening `retag` and reading lines 41-46; the
claim was retracted before the doc went anywhere.

**Then it happened a third time, in the draft of this document.** Having corrected the above, I
wrote that `accepts()` "proves the command declares the flag". Name that proposition properly and
it is not what the code asserts either. `tests/test_wrapper.sh:49` is an unanchored substring
grep over flattened help text:

```bash
if ./retag "$subcommand" --help 2>/dev/null | tr -d '\n' | tr -s ' ' | grep -q -- "$flag"; then
```

So its true proposition is *"the string `$flag` occurs somewhere in `retag <sub> --help`
output"* — which a **prefix** of the real flag satisfies just as well:

```
accepts split --playlists  => PASSES
accepts split --pl         => PASSES     # not an option; a prefix of one
accepts split --dr         => PASSES     # not an option; a prefix of --dry
accepts split --nonsense   => fails
```

A flag mentioned only inside another option's help *description* would pass too. Anchoring it
(`grep -qE -- "(^| )$flag( |$)"`) moves it closer to the claimed proposition. Three rounds of the
same error, the third inside the document warning about it, is the honest measure of how strong
the pull is: the sentence you want to write is always the strong one.

Two rounds, same shape: a proposition I believed was being asserted, and a different, weaker
proposition the code actually asserted. The trap is that in both cases the test was green, the
name was accurate-sounding, and nothing about running the suite could tell the two apart.

## Guidance

**Name the proposition the test asserts, in one sentence, before you trust it.** Not what the
test is *for* — what it *states*. "The wrapper builds the argv `apply --dry`" and "`apply`
accepts `--dry`" are different sentences, and the gap between them is where a regression ships.
Writing the sentence out is most of the work; the gap is usually obvious once the sentence exists.

**Then verify by mutation.** Naming is not proof, because you name it from the same mental model
that produced the code. Break the one line the assertion depends on, run the suite, and check
that the expected test — and only that test — fails, with the message you meant. Restore. This is
a manual, one-off edit of a single line, not a tool to adopt; the value is in watching the red,
and there is nothing to install.

The procedure, concretely:

1. Back up the file (`cp src/... /tmp/x.bak`) so the restore is mechanical.
2. Invert exactly the property the assertion names — move one line, flip one condition, delete
   one guard. Not a bigger change; a bigger change fails for reasons you did not intend.
3. Run the suite. Confirm the count and the identity: *which* tests failed, and with what
   message.
4. Restore, re-run, confirm green. Clear `__pycache__` if the restore looks not to have taken.

**Both outcomes are informative, and the quiet one matters more.** If exactly the expected test
goes red, the assertion is real. If *nothing* goes red, you have not found a flaw in your
procedure — you have found that the behaviour is uncovered, which is the more valuable result
and the easier one to misread as "the mutation didn't work". That is precisely what happened
the last time this technique ran in this repo: a reviewer made a safety guard always-pass,
every test stayed green, and the green was the finding — a real coverage gap that reading
assertions had missed
(`docs/solutions/workflow-issues/concurrent-review-agents-share-a-tree.md`). Decide which
outcome you expect *before* you run it, so you cannot rationalise either one afterwards.

**For "never called" and ordering claims, patch the collaborator to raise.** An ordering claim —
"the `--playlists` branch returns before the iCloud dataless scan" — has no return value to
assert on. Patching the thing that must not run turns the ordering into an exception with a
sentence in it (`tests/test_cli_split_playlists.py:118-121`):

```python
def _boom(path):
    raise AssertionError("is_dataless must not run in --playlists mode")

monkeypatch.setattr(cli, "is_dataless", _boom)
```

The message is the point. When the mutation makes it fire, the failure output names the
proposition back to you, which is how you know the test failed for the intended reason rather
than an unrelated one.

**For a CLI wrapper, one assertion is never enough — the rule is two, per flag per subcommand:**

- `RETAG_DRY_ECHO=1 ./retag split --playlists --dry` → `split --playlists --dry`
  (`tests/test_wrapper.sh:39-40`) proves the wrapper **forwards** the flag: it exercises the
  extraction loop and the routing case.
- `./retag split --help`, grepped for the flag over flattened output
  (`tests/test_wrapper.sh:47-58`), proves the flag **string appears in** the command's help —
  the closest cheap proxy for "the command declares it", and weaker than that in the ways
  shown above.

Neither half suffices alone, and each fails in the direction the other covers. The first passes
against a command that has no such option — that is instance one, and it shipped. The second
passes against a wrapper that swallows the flag entirely, because `--help` exits at `retag:44`
before the wrapper's own logic — that is instance two, and it was believed to be the fix.

## Why This Matters

A green test that asserts the wrong proposition is worse than no test, because it transfers
confidence without transferring coverage. With no test, the wrapper's `--dry` handling is
visibly unverified and someone eventually runs the command by hand. With `check "apply --dry
previews apply"` sitting in the file, the whole area reads as covered — named after the exact
behaviour that was broken — and nobody looks again. The routing regression shipped past a suite
that ran clean on every invocation.

It compounds because the second-order version is just as easy to fall into. The `accepts()`
repair was written by someone who had *just* been burned by this and was actively trying not to
repeat it, and it still asserted the complement of what its author believed. Then that belief
was written into a documentation draft as a factual claim about the wrapper, where it would have
taught the wrong lesson to the next reader. The only thing that caught it was someone reading
`retag` line by line with the intent of disproving the claim.

Note also that reading harder is not the fix. Both errors survived careful reading — by the
author, twice. Mutation is the fix because it removes the author's model from the loop: you do
not reason about whether the test would catch the break, you break it and watch.

## When to Apply

- **Any seam-based test.** Argv builders, routers, dispatchers, adapters, serializers, test-only
  echo hooks like `RETAG_DRY_ECHO`. A seam gives you something cheap and deterministic to assert
  on, which is exactly why it is tempting to assert on it and stop. The seam is upstream of the
  thing that actually breaks.
- **Any test whose control path differs from the production path.** `--help` short-circuits at
  `retag:41-46`; `RETAG_DRY_ECHO` short-circuits at `retag:85-89`. Every early exit you add for
  testability is a stretch of real code the test no longer covers. Enumerate what the exit skips.
- **Any ordering or "never called" assertion.** These pass trivially — the collaborator not
  running is also what happens when the whole branch is dead, when a stub silently absorbs the
  call, or when the test never reaches the code at all. A negative assertion should always be
  mutation-checked; it is the cheapest place for a test to be green for free.
- **Any test written from the same mental model as the code**, which is most tests, most of the
  time. Highest risk when you wrote the implementation minutes earlier.
- **Any test offered as evidence a past regression cannot recur.** The claim "this is covered
  now" is a claim about a failure mode, and the only proof is re-creating the failure and
  watching it go red.

`docs/solutions/best-practices/audio-losslessness-verification-pitfalls.md` states the
input-side form of this rule — construct an input the gate must reject, and watch it reject it —
along with the rule that a tool's report describes its own contract, not your invariant. This
document is the implementation-side dual: leave the input alone and **break the implementation**,
then check the test notices. The two are different mechanisms and neither substitutes for the
other. A gate can be correct about every input you thought to construct and still be watched by
a test that would pass if you deleted the gate.

Verification here is local — this repo has no CI, so the mutation loop is `pytest` in a terminal
and nothing else.

## Examples

**The mutation that proved the ordering test.** In `src/soundcloud_retag/cli.py` the
`playlists_only` branch runs at lines 579-588 and returns at 588, ahead of the iCloud dataless
scan at 590 and `run_split` at 599. The dataless scan line was temporarily moved above the
branch, and the tests re-run:

```
$ .venv/bin/python -m pytest -q tests/test_cli_split_playlists.py
FAILED tests/test_cli_split_playlists.py::test_playlists_flag_never_touches_the_dataless_scan
AssertionError('is_dataless must not run in --playlists mode')
1 failed, 4 passed

$ .venv/bin/python -m pytest -q          # the whole suite, under the same mutation
1 failed, 93 passed
```

Both scopes matter. The file-scoped run is the fast loop; the suite-wide run is the one that
proves *no other test* was silently depending on the old ordering — a mutation that turns three
unrelated tests red has told you something different from one that turns exactly one red.

Exactly one test failed, and it failed with the sentence written at
`tests/test_cli_split_playlists.py:119` — not with a `TypeError`, not with a fixture error, not
with three unrelated tests going red. Then restored. That transcript is the evidence the first
two instances never had, and it took under a minute to produce.

**The two-assertion pair for a new flag.** When `--playlists` was added, both halves went in
together:

```bash
check "split keeps --playlists"          "split --playlists"  split --playlists          # :39
check "split --playlists --dry"          "split --playlists --dry" split --playlists --dry  # :40
...
accepts split --playlists                                                                  # :58
```

Lines 39-40 run the real extraction and routing path. Line 58 runs `./retag split --help`, which
exits at `retag:44` and asks Typer directly. Two propositions, two assertions, and the failure of
either is diagnostic on its own.

**The stale-bytecode trap that made the restore look broken.** After moving the dataless scan
back, the test *still* failed. `diff -q /tmp/cli.py.bak src/soundcloud_retag/cli.py` reported the
files identical — so the source was genuinely restored, and the failure was coming from
somewhere else. The cause was stale `__pycache__` bytecode written during the mutated run.

That should be impossible, which is why it costs so much time: CPython invalidates a `.pyc` when
the source's mtime or size changes. Both survive here. **Moving a line preserves the file's byte
count exactly, and the recorded mtime has one-second granularity — so a mutate-and-restore cycle
completed inside the same second leaves a source file the `.pyc` header still considers a
match.** Expect this for line-move and same-size edits in a fast loop, and not for most other
edits, which is precisely why it ambushes you during a mutation experiment and never otherwise.

```
find . -name __pycache__ -type d -exec rm -rf {} +
```

All 5 passed. This is worth knowing before you need it, because during a mutation experiment the
natural reading of "I restored the file and the test still fails" is either "my restore failed"
or "the mutation was not what I thought it was" — and both of those send you rewriting a test
that was correct all along. Run `diff -q` against the backup first: it separates "the file is
wrong" from "something downstream of the file is stale" in one command, and only the second
sends you to `__pycache__`.

## Related

- `docs/solutions/best-practices/audio-losslessness-verification-pitfalls.md` — the input-side
  dual: construct an input the gate must reject. Also the source of "ask what the tool actually
  compared, not what it reported", which is this document's rule stated about tools rather than
  about tests.
- `docs/solutions/workflow-issues/concurrent-review-agents-share-a-tree.md` — the prior
  application of this technique in this repo, and evidence that it works: a reviewer mutated a
  safety guard to always-pass, watched every test still go green, and thereby proved a real
  coverage gap that reading assertions could not have found. It also carries the cost side —
  a live mutation window is visible to anything else reading the tree — and now carries the
  derived-state caveat this document supplied.
- `docs/solutions/design-patterns/reference-over-copy-for-path-keyed-libraries.md` — the change
  whose ordering claim the mutation described here was written to pin.
