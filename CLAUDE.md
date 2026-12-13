# CLAUDE.md

Read [AGENTS.md](AGENTS.md) first. It is the source of truth; this is the short version.

- Build: `./build.sh`. Fast tests: `uv run pytest -m "not slow" -n auto`. Targeted: `uv run pytest tests/test_<area>.py -n auto`.
- After any engine or kernel change, run `uv run pytest tests/test_bit_exact.py -n auto`.
- Do not run `bench/phase_bench.py` or slow tests unless asked.
- Invariants: immutable Base ROM (`build-out/`), bit-exact engine parity, the 64-byte TMK2 header (`tmk/layers.py`), the `post` self-validation gate with watchdog rollback, and user state only in `--state-dir` (never in the repo; never overwrite `user-fs.tmk` after a failed mount).
- Epic [#13](https://github.com/bmaltais/transformer-microkernel/issues/13). Current milestone: M3 [#10](https://github.com/bmaltais/transformer-microkernel/issues/10). Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
