# transformer-microkernel

A tiny Unix-like microkernel (**tmk-os**) compiled straight into the weights of an
analytical transformer. No training: the weights are computed. The kernel binary is
baked into the FFN weights (First Futamura Projection), so the prompt holds only your
shell commands. Every output byte comes from argmax over transformer logits, and the
full token trace matches a reference WASM execution **bit for bit**.

Built on Percepta's [transformer-vm](https://github.com/Percepta-Core/transformer-vm)
(Apache-2.0, vendored in `vendor/transformer-vm`). Inspired by Rick Blalock's
[weightbox](https://www.rickblalock.dev/scratch-notes/a-computer-inside-transformer-weights/).
See [NOTICE](NOTICE).

```
$ uv run python run.py "uname; mkdir /tmp/lab; echo hello from weights > /tmp/lab/hi; cat /tmp/lab/hi | wc"
$ uname
tmk-os 0.1 wasm32-transformer
$ mkdir /tmp/lab
$ echo hello from weights > /tmp/lab/hi
$ cat /tmp/lab/hi | wc
1 3 19
```

## What the kernel has

`kernel/microkernel.c` is freestanding C (no libc), about 5.7k lowered WASM instructions:

- **ramfs**: inode table with directories and files, path resolution (`/`, `.`, `..`, relative to cwd)
- **syscall layer** with switch dispatch: `read write open close mkdir unlink stat readdir pipe chdir getpid uname`
- **processes**: process table, per-process fd tables, each pipeline stage spawned as its own PID (`ps`)
- **shell**: `help uname ls mkdir cd pwd echo cat wc rm grep head tr touch stat ps wait`,
  `;` and newline separators, `|` pipelines (up to 4 stages), `>` `>>` `<` redirection, `"quoted args"`, `#` comments, `cmd &` jobs

The kernel avoids function pointers, jump tables and (mostly) MUL/DIV/bit ops so that
lowering stays cheap and exact. Pipeline stages run one after another; a pipe buffers the
whole stream (1 KiB). Files hold up to 512 bytes, 32 inodes in total.

## How it works

1. `clang --target=wasm32 -nostdlib -Oz -fno-jump-tables` compiles the kernel; transformer-vm
   lowers hard ops and turns it into a 35-opcode program.
2. `tmk/bake.py` bakes the program into the weights. Upstream schedules every graph node
   with a MILP, which can't handle thousands of instructions. We solve the MILP once on an
   8-instruction **template** and expand the schedule by graph creation order, putting all
   2·(N−1) per-instruction step neurons in the same FFN layer. It takes about 9 s.
3. `engine/tmk_engine.cpp` runs inference: O(log n) convex-hull hard attention (upstream
   `hull2d_cht.h`), every matrix stored sparse, dead neurons dropped.
4. `run.py` turns the script into prompt tokens (`start` + bytes + NUL), runs the engine and
   decodes the `out(..)` tokens. `--verify` compares the **whole token trace** with upstream's reference
   interpreter and compares stdout with **wasmtime** running the original `.wasm`.

**Upstream fix (precision bug):** in the specialized model, the "immediate" lookup sums
`diff·ReLU(cursor−i)` terms in float64. With 5.7k instructions, a huge jump such as a
`0xFFFFFFA6` branch offset made those terms about 1e13, and rounding corrupted local indices,
causing stale local reads (the first divergence was at token 10,887). Upstream's own dense
engine reproduced the same failure. Since only local/load/store/input_base read the
immediate, we now repeat the previous value for every other opcode. See NOTICE.

## Quick start

Prerequisites: Linux, `clang`, `lld`, `g++`, and [uv](https://docs.astral.sh/uv/) (CPU PyTorch is pulled automatically).

```bash
sudo apt-get install -y clang lld g++
./build.sh                       # kernel -> wasm -> baked weights (88.6 MB, gitignored) + C++ engine
uv run pytest                    # bit-exact suite (reference interpreter + wasmtime + transformer)
uv run python run.py --demo --verify
uv run python run.py --file examples/parallel.sh --parallel --jobs 8 --verify
uv run python scripts/bench.py   # writes bench_results.json
```

`run.py` options: `--threads N` (threads per session), `--parallel --jobs N` (fork-style job
dispatch), `--stream` (print kernel output live), `--verify`, `--json`.

## Parallel shell scripts (`cmd &` … `wait`)

With `--parallel`, each `cmd &` line runs as its own kernel session on its own worker
thread. All sessions share the same read-only baked weights in memory. A job session replays
the parent's foreground history up to its launch point, which gives the job a snapshot of the
whole machine, ramfs included, like `fork()`. Its changes never reach the parent or its
siblings, so in the test suite a job's `echo job-local > /tmp/p/g` is invisible to the parent's
later `ls`. Foreground lines, including everything after `wait`, run in the parent session.
Output comes back in script order. The kernel prints a 0x1e record separator after each line,
which is how the host splits records exactly. Without `--parallel`, the kernel runs `&` lines in
the foreground, one after another, in a single session. Every session's trace is checked
bit-exact.

## Measured numbers (this box: 8 vCPU, no GPU)

Baked model (`build-out/bake_stats.json`):

| | |
|---|---|
| lowered WASM instructions baked | 5,701 |
| layers / d_model / heads | 8 / 40 / 20 |
| d_ffn (widest layer, the "ROM") | 11,406 |
| parameters (dense) / nonzero | 11,071,440 / 99,263 |
| sparsity | 99.103 % |
| weights file | 88,579,499 bytes |
| vocab | 881 tokens |
| bake time (template MILP 8.5 s) | 9.3 s |
| full `./build.sh` from clean | 12.3 s |

Demo session (`run.py --demo --verify`, 7 commands, single core):

| | |
|---|---|
| prompt tokens | 143 (commands only; no kernel code) |
| generated tokens | 296,716 |
| WASM instructions executed | 62,197 |
| wall time | 18.5 s, **16,009 tok/s** |
| bit-exact vs reference trace / stdout vs reference / stdout vs wasmtime | ✅ / ✅ / ✅ |

Upstream's dense C++ engine runs this same model at about 226 tok/s (11.2k tokens in 49.6 s).
The sparse engine is about 70× faster.

### Multi-core: one session, `--threads` (demo, 296,716 tokens)

| threads | seconds | tok/s | speedup | bit-exact |
|---|---|---|---|---|
| 1 | 17.97 | 16,507 | 1.00× | ✅ |
| 2 | 11.93 | 24,863 | 1.51× | ✅ |
| 4 | 9.29 | 31,946 | 1.94× | ✅ |
| 8 | 8.90 | 33,354 | 2.02× | ✅ |

Only the wide FFN layers (≥1024 live neurons) get split. Attention, the hull cache and the small
layers stay serial, and each token needs a spin barrier, so scaling levels off at about 2×.

### Multi-core: many sessions, `--jobs` (`examples/parallel.sh`: setup + 8 background jobs = 9 sessions)

| workers | wall s | aggregate tok/s | speedup | bit-exact |
|---|---|---|---|---|
| 1 | 155.59 | 17,359 | 1.00× | ✅ all 9 |
| 2 | 80.94 | 33,368 | 1.92× | ✅ |
| 4 | 50.15 | 53,849 | 3.10× | ✅ |
| 8 | 34.12 | 79,158 | 4.56× | ✅ |

The same script as **one** sequential session (`&` ignored) generates 886,894 tokens in 52.24 s
on 1 vCPU. Parallel dispatch on 8 vCPUs finishes in 34.12 s, **1.53× faster wall-clock**. It
generates 3× more tokens in total, because every job replays the setup. Scaling stops short of
8× because there are 9 sessions for 8 workers and the threads share memory bandwidth. Wider
scripts and cheaper setup phases benefit more.

## Layout

```
kernel/microkernel.c     the kernel (ramfs, syscalls, procs, pipes, shell)
tmk/kernel.py            compile kernel, reference trace, wasmtime run, prompt tokens
tmk/bake.py              template-MILP Futamura baking (O(N))
tmk/runner.py            engine driver, '&' job planner, bit-exact verification
engine/tmk_engine.cpp    sparse C++ engine with --threads / --jobs
run.py                   CLI
tests/test_bit_exact.py  pytest suite
scripts/bench.py         benchmarks -> bench_results.json
examples/parallel.sh     parallel job demo
vendor/transformer-vm/   Percepta transformer-vm (Apache-2.0) + documented fix
```

## Limits / next steps

- Batch only: the whole script goes in the prompt. A live REPL would need a `wait_input` token
  (as in weightbox) or re-running the prompt with the history.
- The kernel is small on purpose (512-byte files, 32 inodes, 1 KiB pipes). Each instruction adds
  2 FFN neurons, and every data byte becomes 3 baked instructions.
- Jobs replay their setup. Snapshotting the KV cache or hull state after setup would remove that
  cost.

License: Apache-2.0 (see LICENSE, NOTICE).
