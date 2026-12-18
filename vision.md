# vision.md: bmaltais/transformer-microkernel (tmk-os)

Approved by AstroPepe on 2026-12-17. Written 2026-12-17 from the repo's README, AGENTS.md, ROADMAP.md,
open issues, the last 40 merged PRs, CI and labels. Lines marked **[guess]** are inferred, not stated in the repo.

## Purpose

tmk-os is a Unix-like microkernel written in C, compiled into the analytical weights of a transformer (zero training,
bit-exact against the reference). A sparse C++ engine runs the weights, and a Python host around them adds the
cockpit, the gate, persistence and the front ends. A **brain** (an LLM: Claude, a local server, Gemini, Grok or
Copilot through agent CLIs) is asked only when the weights cannot do something. Apps are declarative descriptions
(spec folders), not programs.

## Principles (from the repo)

1. **The OS changes itself** (AGENTS.md). It may change its weights, tools, layers and new layers to do what it is
   asked. The answer to "it could break itself" is undo, not a rule that forbids it. Do not add rules that stop
   self-change unless one of the five fixed limits needs it. Epic #82 replaces the older, stricter rules step by step.
2. **Five limits stay fixed in the host**, because undo does not help there:
   - web text never gives orders;
   - secrets stay out of traces, logs, stored files and exports;
   - spending has a limit the user sets;
   - nothing outside its own folder changes without the user;
   - every self-change can be undone, and the original system always starts.
   A layer must not be able to loosen them.
3. **Layers first, minimal host.** Behaviour goes into the OS (kernel, grown tools, layers, files). The host is a
   fixed list of services kept small, light and fast, with language-neutral seams so it can later become a single
   binary. Before adding host code, ask whether a layer or grown tool can do it; if not, add the smallest general
   primitive and leave the judgement to the layer.
4. **Develop tmk from inside tmk.** Features are built by acting as a person using tmk. Fix outside (host Python,
   kernel C, page build) only for a blocker. Every friction is noted and fixed. A limit that protects nothing is raised.
5. **First principles.** Start from what the goal needs and what is known to be true (code, measurements, primary
   sources), not from analogy or habit.
6. **Rules that must hold** (AGENTS.md 1–20), including: bit-exact engine; immutable base ROM; new code passes every
   gate and can be rolled back; a brain has no reach outside the action list; secrets stay in the environment; the
   TMK2 header contract; state-dir isolation; offload is opt-in; everything to and from a brain passes `tmk/gate.py`;
   a policy may only narrow; the user's own act is never second-guessed.
7. **Git** (AGENTS.md): branch off `main`, open a PR, never commit build output, and say in the PR what was run and
   what was not.

### Standing decisions from the owner (from earlier project history, not all written in the repo)

- Stay **Python-only** for now; Rust later.
- Apps are **declarative spec folders**.
- **HTML as the app format was rejected**; html blocks get an "open out" window.
- **Repair** is policy in a layer, with the mechanism in the host, and it **never widens permissions**.
- The **brain is an OS service for apps**.
- **Pasted text counts as typed.**
- App UI comes from host primitives plus a widgets.tmk layer (#63).

## In scope

- Kernel (C), engine (C++), host (`tmk/` Python), layers, packs, skills, apps and front ends (terminal, browser page).
- Self-change with undo (#82, #85 done, #86 sleep layer pilot).
- Brains as an OS service, brain packs, roles, pick.
- Desk/desktop work (#101, #130, #131), app UI primitives (#63), spec export and schema (#48, #49), repair (#45).
- Tests, test reliability, docs that match behaviour.
- Portability: the `portable` CI checks the same hashes on Linux, Windows and macOS.

## Out of scope / rejected directions

- Rust (for now), HTML as the app format, and anything that loosens one of the five fixed limits or lets a layer
  loosen them.
- New rules that forbid self-change without a five-limit reason.
- Adding host code where a layer or grown tool would do.
- Security rules that second-guess the user's own act.

## What triage found (facts that shape the rules)

- **No outside contributors yet.** All 172 PRs and all issues are by bmaltais (owner and agents).
- The only CI workflow is `portable`. It runs on a PR only when `engine/`, `tmk/`, `kernel/`, `build.sh`,
  `vendor/`, `scripts/portable_check.py` or the workflow itself change. PRs that touch only tests, docs, layers or
  packs get **no CI at all** (for example #227 had no checks).
- PR runs are often **cancelled** by `cancel-in-progress` when a newer push or merge lands (#225, #226, #228).
- `main` itself is not always green: the `portable` push after #226 (Dec 16, 10:14 PM ET) and after #224
  (9:11 PM ET) failed.
- `main` is **not protected**, so nothing on GitHub stops a merge.
- The test suite is run locally (`uv run pytest -m "not slow" -n auto`); CI does not run pytest.
- Labels: the GitHub defaults plus `in-progress`.

## Safe to auto-merge

A PR may be merged by triage without asking only when **every** condition below holds:

1. It is not a draft, and its title and body do not say WIP, DO NOT MERGE, hold or similar.
2. It is not labelled `in-progress`, and it does not touch work that the owner or an agent is in the middle of.
   **[guess]**
3. Its head is up to date with `main` (mergeable, no conflicts).
4. **CI:** if `portable` ran on the head commit, all three jobs (linux, windows, macos) are `success`. A cancelled,
   skipped or failed job is not green. If `portable` did not run because no watched path changed, that is acceptable
   only for the docs-only and tests-only cases below.
5. **Tests:** the PR body says which tests were run, and the fast suite passes on the PR head. Triage does not run
   the suite on the 3090 or other user machines unless the owner allows it; without that evidence, escalate. **[guess]**
6. The diff is small: at most about 150 changed lines and 10 files, excluding generated or lock files. **[guess]**
7. The change is one of:
   - **Docs or typo fixes** in `*.md`, comments or docstrings, with no behaviour change.
   - **Tests only:** adding or fixing tests, or test infrastructure that does not weaken a test (no deleted
     assertions, no raised timeouts, no new skips).
   - **A small bug fix** that restores behaviour the docs or a test already promise, changes no default that a user
     sees, and adds a regression test.
   - **Dependency patch bumps** of a pinned Python dependency in `uv.lock`/`pyproject.toml`, with the same licence. **[guess]**
   - **Broken-link or wording fixes**, and corrections of stale file paths in docs.
8. It does not match anything in "Always escalate".

After merging, post a short, polite thank-you signed `— AstroPepe's first mate`.

## Always escalate to the maintainer

- Any **new feature**, new command, new layer, new app, new brain or new front-end behaviour.
- **Architecture or format changes:** TMK2 header or layer types, app spec format, pack format, host/OS boundary,
  moving behaviour between host and layers, engine or circuit changes, anything that affects bit-exactness.
- **Security, trust, permission, gate, policy, net access, secrets or budget changes**, even when they tighten.
- **CI, build or release changes:** `.github/`, `build.sh`, `engine/build.sh`, packaging.
- **License or NOTICE** changes, and new vendored code.
- Anything touching a **rejected or standing direction**: Rust, HTML as app format, repair widening permissions,
  pasted text not counting as typed.
- Anything that **adds a rule against self-change**, or removes an older rule before its #82 step lands.
- **Large diffs**, refactors, renames, deletions of code, tests or docs.
- **Failing, cancelled or missing CI** where CI should have run; missing test evidence; merge conflicts.
- **Drafts, WIP PRs**, and PRs from the owner's own working branches. **[guess: the owner merges their own PRs]**
- Any change whose fit with the vision is unclear. When in doubt, escalate.

## Issues

- Triage may comment (asking for a reproduction, pointing to docs, saying it is tracked) and add labels
  (`bug`, `enhancement`, `documentation`, `question`, `duplicate`).
- Triage **never closes an issue**. Closing, marking duplicate or wontfix, and deciding what to build next are
  escalated as a queued decision.
