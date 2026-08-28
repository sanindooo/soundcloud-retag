---
module: soundcloud_retag
date: 2026-08-28
problem_type: logic_error
component: tooling
severity: critical
symptoms:
  - "A source file whose extension differs only in case is overwritten by its own conversion output"
  - "The run reports success while the directory is left empty"
  - "Verification passes because the file is compared against itself"
root_cause: logic_error
resolution_type: code_fix
related_components:
  - documentation
tags:
  - case-insensitive-filesystem
  - apfs
  - macos
  - path-identity
  - data-loss
  - destructive-operations
---


## Problem

`resolve_collision` in `src/soundcloud_retag/tagger.py` exists to never clobber: if the
target name is taken, it appends ` (2)`, ` (3)` and so on. It takes a `source` argument
naming the one file that is *allowed* to already occupy the destination, because renaming a
file onto itself is not a collision.

The original defect was cosmetic. On macOS's case-insensitive APFS, renaming `one.wav` to
`One.wav` makes `destination.exists()` return True (it is the same file) while
`destination.resolve() == source.resolve()` returns False (the strings differ). Comparing
`resolve()` alone read that as a collision and produced `One (2).wav`. A track whose Spotify
title differed from its filename only in capitalisation gained a duplicate marker it never
earned. Harmless: a spurious suffix on a file that was otherwise fine.

The fix was to compare inode identity instead — `Path.samefile()`, now in `_is_same_file`
(`src/soundcloud_retag/tagger.py:96-107`). Confirmed on this volume, in a temp directory:
for `one.wav` versus `One.wav`, `exists()` is True, `resolve()` equality is False, and
`samefile()` is True. The fix is correct, and it made the predicate strictly *more* right.

**The fix is what created the data-loss path.** `_convert_one` in
`src/soundcloud_retag/cli.py` computed its AIFF output as
`resolve_collision(source.with_suffix(".aiff"), source)` — passing the source as the
same-file exemption. That exemption is correct for a RENAME and catastrophic for a
CONVERSION: it means "it is fine if the destination is already this file", and the very next
thing a conversion does is *write* to that destination. For a source named `Vibe.AIFF` on
this filesystem:

1. The already-AIFF guard read `if suffix in AIFF_SUFFIXES and source.with_suffix(".aiff") == source`.
   That second clause is a string comparison, so `Vibe.aiff != Vibe.AIFF` and the file was
   **not** skipped.
2. `resolve_collision` — now using `samefile` — correctly concluded that `Vibe.aiff` and
   `Vibe.AIFF` are one file, so it granted the exemption and returned `Vibe.aiff`: the
   source's own inode, as the conversion output path.
3. ffmpeg wrote its output over the input.
4. `verify_lossless` (`src/soundcloud_retag/convert.py:198`) compared the file against
   itself and passed trivially — identical PCM hash, identical stream format, because it was
   the same bytes.
5. `--delete-source` unlinked the only remaining copy.

A code reviewer reproduced this end to end in a temp directory: the directory was left
**empty** and `_convert_one` returned a path that no longer existed. This is the repo's
worst possible failure — the library has no backup, and the guiding rule (`_convert_one`'s
own docstring, `src/soundcloud_retag/cli.py:354-359`) is that a mistake must cost disk, not
music.

The reviewer also established the part that makes this a learning rather than a bug report:
**the old buggy code was safe here.** With the `resolve()` comparison, `Vibe.aiff` versus
`Vibe.AIFF` compared unequal, no exemption was granted, and the output became a harmless
`Vibe (2).aiff` alongside an untouched source. The caller had been relying on the
imprecision.

## Symptoms

- A `--to-aiff --delete-source` run over a folder containing any file whose extension is a
  case variant of `.aiff` or `.aif` (`Vibe.AIFF`, `Track.Aif`) reports success and leaves
  the folder empty.
- `_convert_one` returns a path that does not exist, and `.retag-paths.tsv` records a
  source-to-output mapping where both sides are the same file.
- `verify_lossless` passes with no warning, because the "source" and "output" it compares
  are one inode.
- Nothing is written to `retag-failures.log`; the run's own accounting says every file was
  converted.
- The failure is invisible on a case-sensitive filesystem: on Linux CI, `Vibe.aiff` and
  `Vibe.AIFF` are two distinct paths and the conversion writes a second file harmlessly.

## What Didn't Work

- **Fixing the collision predicate on its own.** Swapping `resolve()` for `samefile()` was
  the right change to `resolve_collision` and, shipped alone, was the whole problem. Making
  a predicate more accurate is not a locally safe edit when a caller's safety depended on it
  being wrong.
- **The string-comparison already-AIFF guard.** `source.with_suffix(".aiff") == source`
  looks like a same-file test and is a name test. It answers "does this path spell the same
  as that path", which on a case-insensitive filesystem is a different question from "is
  this the same file", and neither is the question the guard needed to ask.
- **Relying on `verify_lossless` as a backstop.** It is a strong check against a bad
  transcode and completely blind to this failure: comparing a file with itself passes every
  clause it has. A verification step that takes both operands from the same corrupted input
  cannot detect the corruption.
- **Relying on the test suite.** Every test passed. The suite had no fixture with a
  mixed-case extension, and on a case-sensitive CI filesystem such a fixture would not have
  failed anyway.

## Solution

Three changes, all of them necessary — each one alone leaves a hole.

**1. Skip on the suffix alone** (`src/soundcloud_retag/cli.py:366-371`). The string
comparison is gone; any case variant of `.aiff` or `.aif` is now skipped, because `suffix`
is already `source.suffix.lower()` (`src/soundcloud_retag/cli.py:360`) and `AIFF_SUFFIXES`
is `{".aiff", ".aif"}` (`src/soundcloud_retag/cli.py:40`).

**2. Make the exemption opt-in.** `resolve_collision` now takes `source: Path | None`
(`src/soundcloud_retag/tagger.py:110-127`); `None` means "there is no file allowed to
already be here". The conversion call site passes `None`
(`src/soundcloud_retag/cli.py:377`). The two genuine rename call sites still pass a path —
the post-conversion rename passes `output` (`src/soundcloud_retag/cli.py:403`) and the
in-place tag-and-rename path passes `source` (`src/soundcloud_retag/cli.py:515`) — because
those really are renames onto themselves.

**3. Guard the write itself** (`src/soundcloud_retag/cli.py:378-380`). Immediately before
conversion: if the resolved output exists and is `samefile` as the source, fail the file and
return. This is the belt to the braces — it catches any future call site that reaches this
line with an output path pointing at its own input, whatever the reason.

The docstrings on both sides now carry the *why*, not just the *what*: `resolve_collision`
states that passing the exemption when resolving a new output path "would hand back the
source's own path and authorise overwriting the input", and the call site states that the
exemption "is true for a rename and catastrophic for a conversion".

**Regression coverage.** `test_case_variant_aiff_source_is_never_overwritten`
(`tests/test_cli_apply.py:304-322`) creates a real `Vibe.AIFF`, runs `--to-aiff
--delete-source`, and asserts both that the source survives and that the directory contains
exactly `{"Vibe.AIFF"}`. The two `resolve_collision` behaviours it must not break are pinned
separately: `test_case_only_rename_is_not_treated_as_a_collision`
(`tests/test_tagger.py:151`) holds the original cosmetic fix, and
`test_a_genuine_collision_still_gets_a_suffix` (`tests/test_tagger.py:164`) holds the
clobber protection. All three use pytest's `tmp_path` — no real library is touched.

## Why This Works

The three parts close the hole at three different distances from the failure, which is why
none of them is redundant.

The suffix skip removes the *reason* an already-AIFF file ever reached the conversion path.
It works because the question "is this file already in the target format" is genuinely a
question about the extension, and the extension has already been lowercased. The old code
asked it by constructing a path and comparing strings, which smuggled in a filesystem
question that did not belong there.

Making the exemption `Path | None` removes the *possibility* of the mistake at the type
level. The old signature had no way to say "no exemption" other than not having one — and
the only value in scope at the conversion call site was `source`, so passing it was the path
of least resistance. Now the safe answer is a literal `None`, and any future call site that
wants the exemption has to type a path and, one hopes, ask itself whether it is renaming or
writing.

The `samefile` guard before conversion works because it asks the one question that actually
matters at a write: *am I about to write onto my own input?* Inode identity is the correct
predicate there, and it is correct on case-sensitive and case-insensitive filesystems alike,
under hard links, and through symlinks. It is the same predicate that caused the problem in
`resolve_collision`, used at the site where it is the right question rather than the wrong
one.

The regression test works because it uses a real mixed-case extension on the developer's
real filesystem, which is where the bug lives. It is worth noting what it does *not*
guarantee: on a case-sensitive filesystem this test passes for the wrong reason — the source
survives because the output is a genuinely different file. The suffix skip is what makes it
pass everywhere; the guard is what makes it pass for the right reason on macOS.

## Prevention

**A fix that makes a predicate more correct can widen the blast radius of a caller that was
relying on the imprecision.** Before tightening a predicate, enumerate its callers and ask,
for each one, what it does with a `True` answer it did not previously receive. Here the
answer at one call site was "overwrite the user's only copy of a file". The review question
is not "is the new predicate right?" — it was — but "which caller was being protected by the
old answer?" A predicate used by more than one caller is an interface, and making it more
accurate is a behaviour change to every caller, not a local bug fix.

**"Same file" is not one question — it is three, and the right one depends on the verb.**
Inode identity (`samefile`), path equality (`resolve() ==`), and name equality (`str ==`) are
different predicates that disagree on case-insensitive filesystems, hard links and symlinks:

| Predicate | Right question for | Wrong for |
|---|---|---|
| `samefile()` | Am I about to OVERWRITE my own input? Is this rename a no-op? | Anything about names or formats |
| `resolve() ==` | Are these two path expressions the same location, textually normalised? | Deciding whether a write is safe |
| name / suffix `==` | Is this file already in the target format? Does this name match a pattern? | Deciding whether two paths are one file |

Pick the predicate from the verb: READ tolerates the loosest answer, RENAME wants inode
identity so a no-op rename is not mistaken for a clash, OVERWRITE wants inode identity and
must fail closed. This bug was two of these three used for the wrong verb in the same
function.

**An exemption parameter meaning "this is allowed to already exist" is dangerous to pass at
a call site that is about to write.** Design the no-exemption case to be explicit and cheap
to express — `Path | None` here — so that "no exemption" is a value you can pass rather than
an absence you have to arrange. When the only in-scope candidate is the very file you must
not touch, an optional-looking parameter becomes a trap. Where a single function serves both
a rename and a write, consider whether the two callers should share it at all.

**Case-insensitive filesystems make string comparison of paths unsafe in a way that is
invisible on Linux CI.** Developers on macOS (APFS, case-insensitive by default) and Windows
hit this; a Linux CI runner cannot reproduce it, and a test that would catch it passes there
for the wrong reason. Consequences for this repo: never compare path strings to decide
whether two paths are one file; test any path-identity logic with a mixed-case fixture and
be aware CI is not verifying it; and treat `exists()` returning True as "something is there",
never as "a *different* file is there".

**Any destructive step must derive its evidence from something other than the file it is
about to destroy.** `verify_lossless` passed trivially because both of its operands were the
same inode, and `--delete-source` acted on that. A verification that can be satisfied by
comparing a thing with itself is not a safety net. The `output.samefile(source)` guard is
the cheap general form of that rule: before an irreversible step, assert that the "before"
and "after" are genuinely two things.

**Reproduce a data-loss claim in a temp directory, never in the library.** The reviewer's
end-to-end reproduction that left the directory empty ran against fixtures under pytest's
`tmp_path`, as does the regression test. The music library has no backup; `--delete-source`
is documented as off by default precisely so a mistake costs disk rather than music, and any
investigation of this class of bug must honour the same rule.
