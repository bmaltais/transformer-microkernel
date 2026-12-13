# transformer-microkernel — Phase 3 design spec
## Self-hosting transformer computer: direct neuron splicing, in-weights assembler, weight-native filesystem

Status: design spec for @Coder. Written 2026-12-12 against the working tree of
`/workspace/transformer-microkernel` (read-only inspection; nothing in that tree was modified).
Analysis scripts and raw measurements live in `/workspace/tmk-phase3-analysis/`
(`analyze.py`, `precision.py`, `fsstats.py` and their JSON outputs). Re-run them with
`PYTHONDONTWRITEBYTECODE=1 .venv/bin/python <script>` from that folder after any rebuild.

Every number below is tagged:
- **[M]** measured from `build-out/microkernel.bin` / `microkernel.txt` (build with 5,726 instructions, `bake_stats.json`: d_ffn 11,454, nnz 99,750, 88,948,139 bytes);
- **[C]** read directly from code;
- **[D]** derived by formula in this spec (not yet measured; each one has an acceptance test in §6).

Note: the README tables describe an older 5,701-instruction build. The current build in `build-out/` has 5,726
instructions. Use the [M] numbers here, not the README's.

---

## 0. TL;DR (decisions)

1. **The program is not in the MILP.** Only layer 2's FFN depends on the program. It holds 2·(N−1) "knot" (step) neurons
   that read `cursor` (slot 6) and `one` (slot 3) and write 10 lookup slots. Everything else, including the vocabulary, the head,
   attention and the other 7 layers, is the same for every program. Appending instruction *i* means appending two neurons with
   gate `cursor − i + 1` / `cursor − i`, value `one`, and output = first differences of the 10 lookup tables. This is O(1) per
   instruction and takes microseconds. No MILP and no Python graph build.
2. **Append-only splicing is bit-exact for all old code**, if the program ends in a never-executed **guard `halt`**. Any
   executed cursor c ≤ N_old−2 gives the new neurons' gates ≤ −1+ε < 0, so `tmk_engine.cpp` takes `if (a <= 0) continue;`. Their
   contribution is exactly zero and old `fo` sums stay bit-identical. A live KV/hull session then **survives a splice
   without replay**, unlike today's clang hot-swap. Today the program ends in an executed `return` at PC 5725, so the guard has to be added.
3. **Dispatch to new code** goes through a relocated `ext_dispatch` stub at the program tail. A splice appends a new chain link and
   **mutates one tail instruction** (`i32.const -1` → `br`). That rewrites 4 neurons' output weights. It is safe because cursors
   below the mutation point are bit-unaffected.
4. **Halve layer 2:** `r_neg[i]` and `r_pos[i+1]` have *identical* gate and value rows. Merging them, with output = second difference,
   takes 11,198 → 5,719 live neurons and 90,455 → 54,009 nnz [M]. This is a pure weight transform.
5. **Engine fast path ("knot blocks"):** evaluate monotone single-input knot blocks by prefix sums in exact int64 plus one
   float multiply. That is O(log N) per token instead of O(N). Per-token cost then no longer grows with program or ROM size, and
   integer lookups become exact (errors drop from ~2e-8 to ≤1 rounding).
6. **In-weights assembler `tas`:** a 2-pass, label-resolving assembler for the 32 author-usable ops the graph implements, plus
   `if/else/end`, `loop/end` sugar. It reads source from ramfs, emits hex **instruction frames** (not floats) on stdout, and the host
   verifier is the only thing allowed to derive and splice neuron rows. Bootstrap: stage-0 in C, then stage-1 in `tas`
   itself, then a triple test.
7. **Weight-native FS (WNFS):** put `itab`/`fdata` at a fixed ROM-backed address window. Reads go through a new **address-keyed knot
   ROM** in the FFN, overlaid by the existing memory attention, so read-your-writes comes from the KV cache. Cost is one neuron
   per byte where content *changes* (zero runs are free), 4 nnz per neuron, and 0 boot tokens. Flush = host rewrites the knots for the
   changed bytes. Needs one template-MILP re-solve, once. Tier A (no graph change, available now) stores data as
   word-store materializer functions: 4× fewer instructions than today's 3 instructions/byte.

---

## 1. Ground truth: what is in the weights today

### 1.1 Program representation [C]
- `kernel/microkernel.c` → clang wasm32 `-Oz -fno-jump-tables` → `transformer_vm.compilation.compile_wasm.build_program`, which produces the
  lowered program: a list of `(opcode, [b0,b1,b2,b3])`, serialized as `microkernel.txt` between `{ … }`, 5 tokens per instruction.
- Branch/call immediates are **relative**: `offset = target − i − 1` (two's complement, 32-bit).
  Return immediates are `~(j − func_start)` (`compile_wasm.py` Part 4). At runtime `ret_offset = imm − call_imm` (reference.py).
- The data segment is baked as **triples** `i32.const addr; i32.const byte; i32.store8 0` for every non-zero byte
  (compile_wasm Part 2). Current program: prologue 1,392 instructions, of which **460 triples = 1,380 instructions** are
  data init [M]. That is 24% of the whole program for ~460 bytes of strings and globals.
- `OPCODES` has 36 entries [M], each mapped to a point on the circle x²+y² = 32045 (`pointsR2`). `op_dot(op) = px·ox + py·oy − 32045 + 1`
  is 1 on a match and ≤ −7 otherwise (closest pair (179,2)·(179,−2) = 32037).
- Opcode histogram [M]: i32.const 1888, local.get 1052, i32.store8 490, local.set 458, i32.add 436, br_if 248, local.tee 214,
  call 145, i32.load 141, i32.store 122, br 102, … halt 2 (PCs 1502, 1557), input_base 1. No `global.get/set` occur
  (they have no result path in `interpreter.build`).

### 1.2 Graph → weights [C]
`interpreter.build(program)` (specialized branch):

```python
r_pos[i-1] = ReGLUDimension(one_expr, cursor_expr - i + 1, name=f"step_pos_{i}")   # i = 1..N-1
r_neg[i-1] = ReGLUDimension(one_expr, cursor_expr - i,     name=f"step_neg_{i}")
def _cursor_lookup(values):          # persist(values[0]*one + Σ diff_i (r_pos[i-1] - r_neg[i-1]))
```
Ten lookups use it: `fetched_opcode_x, fetched_opcode_y, fetched_stack_delta, fetched_store_to_stack, fetched_is_write, immediate,
const_byte_0..3`. `ReGLUDimension(a, b)` means **relu(b)·a**.

`weights.build_model` writes neuron j as `fi[j] = b_expr` (the ReLU argument, the "gate") and `fi[d_ffn+j] = a_expr` (the linear "value").
Persist coefficients go into `fo[slot(pd), j]`. Constant terms (`one`·values[0]) and slot erasures go into extra passthrough neurons
(gate `one`, value `x[src]`).

### 1.3 Binary format of `microkernel.bin` (TMK1 = `save_weights`) [C][M]
```
int32 V,D,L,H,F,stop                     = 881, 40, 8, 20, 11454, 600("halt")
V × (uint32 len, bytes name)             6,935 bytes          → off_emb = 6,959
f64 emb[V][D]                            281,920 bytes
per layer l (dense, row-major f64), base(l) = 288,879 + l·11,047,040:
   in_proj  [3D][D]   out_proj [D][D]   ff_in [2F][D]   ff_out [D][F]
f64 head[V][D]                           at 88,665,199
int32 has_erase (+lists) ; int32 has_tb (+L×H ints)
```
Layer 2: `ff_in` at byte **22,434,159**, `ff_out` at **29,764,719** [M].
Gate row j is at `ff_in + 8·D·j`, value row at `ff_in + 8·D·(F+j)`, output weight (r, j) at `ff_out + 8·(r·F + j)`.

**F is shared by all 8 layers.** Every layer stores 3·F·D doubles even though only layer 2 uses F, so
**+1 instruction = +2 neurons = +8·(2·2·40 + 40·2)·8 = 15,360 bytes** of file, 99.1% zeros [D, consistent with 88.9 MB / 5,726].
Live nnz is only 98,994 (engine count) [M].

### 1.4 Layer-2 neuron map (current build) [M]
| j | gate (`fi[j]`) | value (`fi[F+j]`) | out | meaning |
|---|---|---|---|---|
| 2(i−1), i=1..5725 | `x6 + (1−i)·x3` (i=1: `x6` only) | `x3` | Δ_i on cols below | `r_pos[i-1]` |
| 2(i−1)+1 | `x6 − i·x3` | `x3` | −Δ_i | `r_neg[i-1]` |
| 11450, 11451 | `±x5` | `x5` | `±1→x19` | `stack_depth²` (k² for the stack key, persist_11520) |
| 11452 | `x3` | `x3` | base: x8 −163, x9 −74, x18 28768, x20 96, x21 112 | values[0] constants |
| 11453 | `x3` | `x6` | `−1→x6` | **erase cursor slot** (cursor dies in L2) |

Slots (from `build-out/allocation.yaml` and confirmed structurally from the weights): **inputs** `one`=3, `cursor`=6; **outputs**
8 opcode_x, 9 opcode_y, 11 stack_delta, 13 store_to_stack, 17 is_write, 18 immediate, 20..23 const_byte_0..3.
- Gate pattern verified for all 5,725 pairs; `out(r_neg) = −out(r_pos)` everywhere [M].
- **126 pairs are dead** (all 10 Δ = 0). The engine drops them at load: live = 11,202 = 11,198 knots + 4 aux [M].
- Output nnz per `r_pos` neuron, histogram [M]: 1:104, 2:1318, 3:974, 4:1702, 5:1960, 6:2306, 7:2130, 8:512, 9:170, 10:22
  (mean 4.04 out-nnz per neuron, 15.8 nnz per instruction overall).
- Lookup stats [M]: max |Δ| opcode_x/y 358, stack_delta 3, sts/iw 1, immediate **28,766** (after the fix), const bytes 255.
  Unfixed immediate would have max |Δ| = 4,294,967,295 with 4,973 nonzero Δ.
- **Slot numbers are schedule artifacts.** The splicer must discover them structurally (gate rows of the form `x_c − k·x_one`
  with value `x_one`) or read `allocation.yaml`, and must assert they agree. Never hardcode 3/6/8/….

### 1.5 How the engine evaluates it [C]
`tmk_engine.cpp::load` builds per-layer `std::vector<Neuron>{a0,a1,b0,b1,o0,o1}` over packed `nval/ncol`. "a" is the ff_in row j (the
**gate / ReLU argument**), "b" is row F+j (the **value**), and "o" is ff_out column j. Neurons with an empty a, b or o range are dropped.
Per token, for each layer:
```cpp
a = Σ nv[k]·x[nc[k]]  (k in a0..a1, column-ascending);  if (a <= 0) continue;
b = Σ nv[k]·x[nc[k]];  g = a*b;  if (g == 0) continue;
for k in o0..o1: fo[nc[k]] += g*nv[k];         // then x += fo after all neurons
```
Order is the file order of j, so float sums are order-dependent. With `--threads`, the per-worker partials `part[w]` are summed in
worker order, which changes rounding vs 1 thread but stays deterministic for a fixed thread count.

### 1.6 Where the MILP is, and why it can be bypassed [C]
`tmk/bake.py` solves `milp_schedule` once on an 8-instruction template (`TEMPLATE_N`), caches it in `build-out/milp_template.pkl`,
and maps template dims → real dims by creation order. The contiguous step block (`_STEP_RE`) is expanded into one FFN layer.
`_expandable` asserts that no step neuron is alive across a boundary. Consequence: for a fixed graph topology, the schedule,
the slot map, D, L, H and the vocabulary are **independent of N**. Only (a) F, (b) layer 2's knot rows and (c) the base-constant
passthrough (neuron 11452) depend on the program. Re-running `build_graph`+`build_model`+`save_weights` for a 1-instruction change
(currently 1–23 s plus an 89 MB write) recomputes a function we can write down in closed form (§2.2).

---

## 2. Direct FFN neuron splicing (zero-MILP)

### 2.1 Closed form of the cursor ROM
Let `v^c[0..N−1]` be the table for lookup column c (c ∈ the 10 columns). Then
```
Δ^c_i = v^c[i] − v^c[i−1]                    (i = 1..N−1)
L_c(x) = v^c[0] + Σ_{i=1}^{N−1} Δ^c_i · ( relu(x − i + 1) − relu(x − i) )
```
For integer x = k this gives exactly `v^c[k]`. For x = k+ε with |ε| < 1/2:
```
L_c(k+ε) = v^c[k] + ε·Δ^c_{k+1}   (ε > 0)        L_c(k+ε) = v^c[k] + ε·Δ^c_k   (ε < 0)
```
**Immediate rule** (the fix in `interpreter.py`): `v^imm[i]` = the 32-bit LE immediate if `opcode ∈ IMM_OPS`, else `v^imm[i−1]`.
Any splicer **must** reproduce this rule exactly, starting from the last `v^imm[N_old−1]`.

### 2.2 Append algorithm (instructions N_old .. N_new−1)
```python
# tmk/splice.py
COLS = ["opx","opy","sd","sts","iw","imm","cb0","cb1","cb2","cb3"]
def col_values(ins, prev_imm):                     # mirrors interpreter.build exactly
    op = ins["opcode"]; b = ins["bytes"]
    imm = sum(b[j] << 8*j for j in range(4)) if op in IMM_OPS else prev_imm
    return [OPCODE_POINT[op][0], OPCODE_POINT[op][1], STACK_DELTA[op], int(op in STS_OPS),
            int(op in WRITE_OPS), imm, b[0], b[1], b[2], b[3]], imm

def knot_rows(prog_old, new_ins):
    last, prev_imm = col_values_at(prog_old, len(prog_old) - 1)
    rows = []
    for t, ins in enumerate(new_ins):
        i = len(prog_old) + t                       # absolute PC of the new instruction
        v, prev_imm = col_values(ins, prev_imm)
        delta = [v[c] - last[c] for c in range(10)]
        out = [(slot[c], float(d)) for c, d in enumerate(delta) if d != 0]
        if out:                                     # dead pairs are not emitted (engine drops them anyway)
            rows.append(dict(gate={slot_cursor: 1.0, slot_one: float(1 - i)}, value={slot_one: 1.0}, out=out))
            rows.append(dict(gate={slot_cursor: 1.0, slot_one: float(-i)},    value={slot_one: 1.0},
                             out=[(s, -w) for s, w in out]))
        last = v
    return rows
```
Cost: O(10·Δ) arithmetic. The row values are small integers (|w| ≤ 2^32, gate offsets ≤ N), so they are exact in f64.

**Placement:** append the rows **at the end of layer 2's neuron list** (after the 4 aux neurons). The engine's sum order becomes
[old knots][aux][new knots]. That differs from a fresh bake's order, which is fine: the gate is token-trace equality,
not weight-byte equality.

### 2.3 Bit-exactness theorem for append (guard invariant)
Engine gate for a new neuron at PC i ≥ N_old: `a = (1−i)·1.0 + 1.0·c` (column order 3 < 6). For an executed cursor
c = k + ε with k ≤ N_old − 2 and |ε| ≤ 2^-40 [M: max ε = 9.09e-13 for k < 5726]: a ≤ −1 + ε < 0. Then `continue` runs,
nothing is added to `fo`, and every residual, KV key/value and hull entry is **bit-identical** to the old model's.

The theorem needs **no executed instruction at PC N_old−1**. Today PC 5725 is an executed `return` [M], so with ε > 0,
step_pos_{5726} would leak ε·Δ there. **Invariant G (guard):** every baked or spliced program ends with one `halt 00 00 00 00`
that nothing branches to and nothing falls into. The splicer asserts that `prog[-1]` is that guard before and after each splice, and
that no br/br_if/call target equals `len(prog)−1`.

### 2.4 Mutating instruction k in place (dispatch patch)
Changing `v[k]` only changes Δ_k and Δ_{k+1}, so it touches **4 neurons' output weights** (pairs k and k+1; append a pair
if it was dead). For executed cursors c ≤ k−2, all 4 gates are ≤ −1+ε, so the output is bit-identical. For c ≥ k−1 the new values apply.

Conditions for a **live** mutation (no replay):
1. Splice only while the engine is blocked in wait_input (`run_session` at the `fgetc(stdin)` loop). At that point the live call stack
   is exactly `compute → getc_in`, and none of the mutated PCs are on it or in flight.
2. Mutated PCs are only in the **tail stub** of the previous splice region (§2.5), never in base kernel code.
3. Past KV entries are *history*. They encode tokens the old program really produced (stack values, stores, locals keyed by the
   immediates in effect then). Future reads only depend on the discrete tokens. The reference interpreter reproduces the
   same history by switching program lists at the same token index (§3.6).

### 2.5 Dispatch: relocated `ext_dispatch` chain
Kernel change (in `microkernel.c`, `run_cmd`, just before `err(c, "command not found", 0)`):
```c
static volatile int ext_gen;                       /* volatile: blocks clang IPSCCP from folding the stub */
__attribute__((noinline, used)) int ext_dispatch(const char *c) { return ext_gen - 1; }   /* -1 = not found */
...
    { int r = ext_dispatch(c); if (r >= 0) return r; }
```
Post-link pass `tmk/link.py` (new, runs after `compile_wasm_to_prefix`): converts br/br_if/call to absolute targets, **moves**
the `ext_dispatch` body to the tail at PC F0, appends the guard, and converts back to relative. Returns keep `~(j−F0)`.
The resulting tail is `F0: local.set 0 | … | i32.const ffffffff(+ext_gen read) | return ~d | halt(guard)`.
The pass identifies `ext_dispatch` through the wasm `name` section, or `-Wl,--export=ext_dispatch` with the export index mapped through
`func_addresses`.

A splice region R (starting at PC N_old, immediately after the old guard) contains, per tool *t*:
```
link_t:  local.get 0 ; i32.load8_u off=j ; i32.const ch_j ; i32.ne ; br_if next_t     (×len(name), then NUL check)
         local.get 0 ; call tool_t ; return ~(pc−F0)          ; tool returns its rc
next_t:  … next link …
stub:    i32.const ffffffff ; return ~(pc−F0)                   ; new terminal "not found"
tool_t:  local.set k… (params) ; body … ; return ~(pc−tool_start)
guard:   halt
```
The old guard stays where it is (unreachable). The new region starts at **N_old** (right after the old guard). The single
**mutation** is in the previous terminal stub: `i32.const ffffffff` → `br (R_start − pc − 1)`. Name matching is inline, about 5
instructions per character, so it needs no data segment. All returns inside chain links use `F0` because they execute inside
`ext_dispatch`'s frame, which was entered by `call F0`.

### 2.6 Float64 precision: what the fix does and the budget for splicing
**Cursor error** [C]. `cursor = fetch_sum(...)` = `reglu(avg, position)`. The hull computes `avg = vsum · (1.0/count)`
(hull2d_cht.h `HullMeta`; vsum is an exact integer sum) and layer 1 multiplies by `position`:
```
cursor_fl = fl(p · fl(S · fl(1/p)))  ⇒  |ε| ≤ ~3·u·S,   u = 2^-53
```
Measured worst |ε| over S < 5726 and p ∈ {1e3,1e5,1e6,1e7,5e7}: **9.09e-13 = 2^-40** [M]. It does not depend on p.

**Lookup error** (engine-order simulation of the real layer-2 weights, all 5,726 cursors, 5 values of p) [M]:
| column | max abs error | consumer tolerance [D] |
|---|---|---|
| opcode_x / opcode_y | 5.6e-10 / 7.0e-10 | 179·(δx+δy) < 0.99 (stepglu margin) → δ < 2.7e-3 |
| stack_delta / sts / iw | 3.6e-12 / 9.1e-13 / 9.1e-13 | head score gap 1 → 0.25 |
| immediate | **2.15e-8** | see below |
| const_byte_b | ≤ 2.6e-10 | result_byte argmax gap 1 → 0.25 |

**Counterfactual (no fix):** the same simulation with raw immediates for every opcode (max |Δ| = 2^32−1) gives max error
**3.9e-3 = 2^-8 = ulp(2^44)** [M]. This matches the size of the products `Δ·(c−i+1)`: 2^32 · 5.7e3 ≈ 2.5e13 ≈ 2^44.5,
the "≈1e13" in the README. Model:
```
err_c(k) ≲ |ε|·max(|Δ_k|,|Δ_{k+1}|)  +  ρ · ulp(max_i |Δ_i| · N)       (ρ ≈ 1 measured; ≤ n_nz worst case)
```
**Honest caveat:** in isolation, a 2^-8 error in `immediate` is *not* obviously enough to flip a local or memory lookup, because the
attention score `2qk − k²` is stationary at k = q. The README reproduced the corruption end to end (first divergence at token 10,887 in the old
build), but this spec has not identified the exact downstream amplifier. The structural hazard that turns *any* small error into
corruption is **`BIG = 1e30` in `clear_key`** (`graph/core._to_2d_key`: `ky −= clear·BIG`). If a clear expression such as
`not_local_write = 1 − is_op(local.set) − is_op(local.tee) + is_boundary` is off from exactly 0 by even 1 ulp (4.4e-16), it shifts that key by
about ±4e14, so the token either always wins or is never seen. Errors in opcode_x/y feed `is_op` through `stepglu`. **Rule:** splicing must not raise
any column's error above today's measured envelope without a full bit-exact gate. The fast path in §2.8 removes the issue at its source.

**Splice-time precision invariants (enforced by the verifier):**
- P1: `|v^imm| < 2^16` for memory and local immediates (today's max is 28,768 = 0x7060 = input_base) and `max|Δ^imm| ≤ 2^16`.
- P2: N ≤ 2^17 = 131,072 on the dense path. [D]: ε ≤ 3u·2^17 ≈ 4.4e-11, ε·2^16 ≈ 2.9e-6, and ulp(2^16·2^17) = 2^-19 ≈ 1.9e-6, which keeps
  immediate error at or below ~5e-6, under 1/4 of the smallest integer gap after ×4 scaling in `local_write_key_dim`.
- P3: before applying a splice, run the exact engine-order simulation (`precision.py` logic, ported to C++ in `tmk_engine --verify-splice`)
  for every cursor ≥ (first changed PC − 1) on every changed column, and require each error ≤ **max(2× today's measured column error, 1e-9)**.
  For append-only splices that range is just the new PCs, which costs Δ·nnz_L2 ≈ 100·90k ≈ 9 Mflop, about 5–10 ms.
- P4: branch, call and return immediates live in the const_byte columns (bytes 0..255), so the jump size never enters a large-Δ column.
  This is why branches are safe while the immediate column needed the fix. Keep **all** large values out of `immediate`; never route jump
  offsets through IMM_OPS.
- P5: memory addresses used by loads and stores < 2^24. The attention dot product compares values around K² against a gap of 1, so K² < 2^48 [D].
- P6: guard invariant G (§2.3).

### 2.7 Knot merge (halve layer 2), pure weight transform
`r_neg[i−1]` (gate `x6 − i·x3`) ≡ `r_pos[i]` (gate `x6 − (i+1−1)·x3`). Merge into one neuron n_i = relu(c − i):
```
L_c(x) = v[0] + Σ_{i=0}^{N−1} s_i · relu(x − i),   s_0 = Δ_1,  s_i = Δ_{i+1} − Δ_i,  Δ_N := 0
```
The i=0 knot is relu(x) = x for x ≥ 0. [M] on the current program: **5,719 neurons, 54,009 nnz** (vs 11,198 / 90,455).
Splice cost per appended instruction becomes 1 new knot plus an edit to the previous knot's output (because s_{N−1} changes).
For live-session safety the edited knot must be at PC ≥ the guard, so append in merged mode as: rewrite knot N_old−1 (the guard PC,
never executed, so c ≤ N_old−2 keeps its gate ≤ −1) and add new knots. ε behaviour is the same as in §2.1.

### 2.8 Engine fast path: exact "knot block" evaluation (recommended M2)
A knot block = {input column x_in, one column, sorted knots a_0 < a_1 < …, int64 output matrix S[col][i]}. The engine detects
it at load (gate rows `x_in − a·x_one`, value `x_one`) or reads it from TMK2 (§2.9). Precompute int64 prefix sums
P1[c][m] = Σ_{i<m} S[c][i] and P2[c][m] = Σ_{i<m} S[c][i]·a_i. Exact while |S|·a < 2^63. Per token:
```cpp
double x = xr[x_in];  long n = llround(x);  double d = x - (double)n;          // |d| ~ 1e-12
int m = upper_bound(a, a+K, n) - a;            // knots with a_i <= n, contribute relu(x - a_i) = (n - a_i) + d
for each col c: fo[c] += (double)(n*P1[c][m] - P2[c][m]) + d*(double)P1[c][m];
// knot a_i == n with d < 0: relu(d) = 0, so subtract its (n - a_i + d) = d term: fo[c] -= d*S[c][i_n] if d<0 && a[i_n]==n
```
This is **mathematically the same function** as the ReGLU neurons, with one rounding instead of N. Cost: O(log K + #cols) per
token, versus O(K) today. `--snap` mode (optional) sets d = 0, which makes every L2 output an exact integer and removes the ε·Δ term and
the BIG-clear hazard for these columns. It is not a ReGLU function, so it must be gated like any other engine change.
Keep the dense path behind `--no-fastpath` for A/B gating.

### 2.9 TMK2 container (sparse, appendable)
```
magic "TMK2" (0x324B4D54; cannot collide with TMK1's int32 V)   u32 version=1
u32 V,D,L,H,stop ; names ; f64 emb[V][D] (dense, 282 KB, keep) ; f64 head[V][D]
per layer: CSR qkv, CSR out (rows,ptr,col,val) ; u32 n_neurons ; Neuron{u32 a0,a1,b0,b1,o0,o1}[n] ; u32 nnz ; i32 col[nnz] ; f64 val[nnz]
optional KNOT section: {u8 layer, u16 in_col, u16 one_col, u8 ncols, u16 out_col[ncols], u32 K, i64 knot[K], i64 S[ncols][K], i64 base[ncols]}
tie-break table ; erase lists (ignored by engine, kept for tools)
JOURNAL section (append-only): records {u32 gen, u32 base_N, u32 n_ins, u8 op[n], u8 imm[n][4], u32 n_mut, (u32 pc, u8 op, u8 imm[4])[n_mut], u8 sha256_prev[32]}
```
Bytes per baked instruction (dense / TMK2-CSR / TMK2-knot / journal) are in §5. The engine loads TMK1 or TMK2 by magic and applies
JOURNAL records with the same `apply_splice` code as the live path. `tmk/tmk2.py` converts both ways (TMK2→TMK1 for upstream tools).

### 2.10 Engine API (`engine/tmk_engine.cpp`)
```cpp
struct KnotIndex { int layer=2, in_col, one_col; std::vector<int> out_col;          // discovered + asserted at load
                   std::vector<int> pair_neuron;  /* PC i -> index in ly[2].nr of r_pos, -1 if dead */ };
struct SpliceRec { uint32_t gen, base_N; std::vector<Ins> ins; std::vector<std::pair<uint32_t,Ins>> mut; };
struct Undo { size_t nr_size, nval_size; std::vector<std::pair<int,double>> out_restore; size_t store8_size; };

bool verify_splice(const Model&, const KnotIndex&, const std::vector<Ins>& prog, const SpliceRec&, std::string* why);
Undo apply_splice(Model&, KnotIndex&, LiveIO&, std::vector<Ins>& prog, const SpliceRec&);  // appends nr/nval/ncol, edits out vals
void rollback(Model&, KnotIndex&, LiveIO&, std::vector<Ins>& prog, const Undo&);         // truncate vectors + restore vals
```
- Live control line: in `--interactive`, a stdin line beginning with byte 0x01 is a meta command, never injected:
  `\x01splice <path>` → read the record, `verify_splice`, `apply_splice`, update `LiveIO::store8` (push one entry per new PC), reply
  `\x01ok <gen> <N>` or `\x01err <why>`, then keep waiting. `\x01rollback <gen>` undoes the last record.
- Thread safety: a splice only runs while `run_session` is blocked on stdin, so pool workers are idle (spinning on `gen`). Vectors may
  reallocate. Re-derive `nv/nc` pointers after a splice; they are taken per layer per token today, which is already fine.
  For `--jobs`, the model is shared `const&`, so splice through copy-on-write: clone `SLayer` 2 and the program, swap a
  `shared_ptr<const Model>` per session at its next wait.
- `Model::F` is informational only. Remove the `F`-dependent logic in favour of `ly[l].nr.size()`.

---

## 3. In-weights self-hosting assembler (`tas`)

### 3.1 Why an assembler and not Forth or a compiler
The VM already *is* a stack machine (WASM subset with `STACK_DELTA`). A Forth adds an interpreter layer, and every executed
instruction costs about 1–6 tokens. A 2-pass assembler with 3 structured macros is the smallest thing that removes clang from the
tool path. It is about 300 lines of freestanding C for stage 0 (estimate 2–3.5k lowered instructions [D]; measure in M5).

### 3.2 Accepted instruction set (32 ops)
From `OPCODES` minus `global.get`, `global.set` (no graph semantics) minus `input_base` (prologue only), with `halt` allowed **only** as the
emitted guard:
`return call br br_if drop select local.get local.set local.tee i32.load i32.load8_s i32.load8_u i32.load16_s i32.load16_u
i32.store i32.store8 i32.store16 i32.const i32.eqz i32.eq i32.ne i32.lt_s i32.lt_u i32.gt_s i32.gt_u i32.le_s i32.le_u i32.ge_s
i32.ge_u i32.add i32.sub output`.
There is no mul, div or bit ops (they are lowered by `compilation/lower.py` from clang code; `tas` users write loops, as the kernel already does).

### 3.3 Source language (line-oriented, ASCII)
```
; comment
.tool wc2            ; registers name in ext chain; starts a function: params via .param
.param 0             ; local 0 = first param (compiled as local.set 0 prologue, reversed order like compile_wasm)
.local n 1           ; symbolic local name -> index (< 64 = LOCAL_STRIDE/4)
.extern slurp puts_fd putn_fd putc_fd   ; kernel functions (resolved by host from ksyms.json)
.global iobuf argc argv                 ; kernel data addresses (host-resolved absolute i32.const)
label:
  i32.const 1        ; immediates: decimal, 0xhex, 'c'
  local.get n
  call slurp
  if  … else … end   ; -> br_if/br with fixups
  loop … br_if @top … end
  ret                ; return with ~(pc - func_start)
.end
```
Limits (as built, #23): 4096 labels per tool (16-byte names, hashed), 16384 instructions per tool, source ≤ FCAP (128 KiB); `.func <label>` starts a function and `return` is relative to its function.

### 3.4 Kernel-resident layout (stage 0, `kernel/builtins/tas.c`)
```c
#define TAS_MAXI 1024
static char tas_src[4096];                 /* source (from slurp of a ramfs file; requires FCAP >= 4096, see §4.5) */
static unsigned char tas_op[TAS_MAXI];     /* opcode byte (OPCODES value: 0x41 i32.const ...) */
static int  tas_imm[TAS_MAXI];             /* raw 32-bit immediate (relative offsets after pass 2) */
static char tas_sym[64][16]; static int tas_symv[64], tas_nsym;
static int  tas_fix[256], tas_fixsym[256], tas_nfix;     /* pc needing a label offset */
static unsigned char tas_reloc[TAS_MAXI];  /* 0 none, 1 extern call, 2 global addr */
```
Pass 1 tokenizes, emits ops, records labels and fixups. Pass 2 sets `imm = target − pc − 1` for br, br_if and internal call, and
`~(pc − func_start)` for ret. Externals and globals stay symbolic (relocation records). The host knows the final base N_old and ksyms.
No multiplication is needed: hex output uses table lookups.

### 3.5 Output frame (token I/O)
Emitted through `putc_fd(1, …)`, i.e. `out(xx)` tokens. Bytes 0x05 (wait marker) and 0x1e (record separator) never appear inside a frame,
because everything is hex text:
```
TMKS1 tool=<name> n=<hex> nrel=<hex>

<op2hex> <imm8hex LE> [R<k>:<symbol>]
            × n      e.g. "41 2a000000" ; "10 00000000 R1:slurp"
 s1=<8hex> s2=<8hex>
                         Fletcher-style: s1 += byte; s2 += s1 (mod 2^32, i32.add wraps)
```
The checksum covers the 5 raw bytes per instruction, so it needs only i32.add (no bit ops). The host extracts frames from the session's
stdout (`tmk/shell.py` stream). Invocation: `tas /src/wc2.s`. Multiple tools per frame are not allowed (one frame = one splice).

### 3.6 Host verifier + atomic splice protocol (`tmk/splice.py` + engine `verify_splice`)
1. **Frame**: magic, counts, checksum, n ≤ 1024, hex well-formed.
2. **Link**: base := current N (from the journal head; stale base → reject, same as `evolve`'s "stale" rule). Resolve relocations against
   `build-out/ksyms.json` ({name → entry PC, nparams}, written by `tmk/link.py`) and `ksyms.json:data` ({iobuf, argv, argc,
   …} → absolute address). Build the region: [chain link] + [tool body] + [new stub] + [guard], plus 1 mutation (old stub).
3. **Opcode validity**: op ∈ the 32-op set; guard is the last instruction; no `halt` elsewhere; no `input_base`/`global.*`.
4. **Control flow**: br/br_if targets inside the tool body; call targets ∈ {tool entries in region} ∪ {ksyms entries}; ret immediates
   equal `~(pc − func_start)` for the enclosing function (chain links use F0); no target equals the guard; no fallthrough into the guard
   (the last body instruction is br or return).
5. **Stack discipline**: abstract interpretation with `STACK_DELTA` over the CFG. Depth ≥ 0 everywhere, equal at merges, 0 at ret
   except the return value (1). The calls' net effect comes from ksyms nparams/nresults.
6. **Locals/memory**: local index < 64; memory immediates < 2^16 (P1); store and load immediates must not target the kernel text window
   (it has no meaning in this VM, but forbid `[0x200,0x208)`, the INPORT/INBOX, for stores).
7. **Precision**: P2 (N_new ≤ 2^17 dense, or fast path on), P3 simulation on new PCs + the mutated PC.
8. **Dry run**: run `transformer_vm.wasm.reference.run` on the *spliced* program over the gate corpus (batch scripts + one live
   wait_input session) and the tool's own cases. Spawn a **staging engine** (`tmk_engine model.tmk2 --journal staged`) on the
   same prompts and require bit-exact trace, plus stdout equal to the reference. This is `evolve.py`'s gate minus wasmtime, because there is no
   .wasm for asm tools: the reference interpreter is the oracle. Seconds, not ms. `--fast-gate` skips the corpus and runs only the tool's
   cases plus a 3-command smoke test.
9. **Commit**: under `Evolver.lock`: append the JOURNAL record to `microkernel.tmk2` (write-ahead: fsync, then update a `journal.head` file
   with `os.replace`). Write the new `microkernel.txt` atomically. Send `\x01splice` to the live engine. On `\x01err`, truncate the journal
   record (it is the tail) and keep the old head. `generation += 1`.
10. **Reference parity for live sessions**: the tmk wrapper around `reference.run` accepts `program_swaps=[(token_index, program)]`
    and switches the program list when the trace reaches that index. That is valid because PCs < N_old are unchanged and the switch
    happens at a wait point. Implement it in `tmk/kernel.py` (copy the loop), not by editing the vendored file further.

### 3.7 Bootstrap and self-hosting
- **Stage 0**: `kernel/builtins/tas.c` (clang, baked normally). Output: frames.
- **Stage 1**: `kernel/asm/tas.s`, the assembler written in its own language. `tas tas.s` produces frame F1, which is spliced as tool `tas1`.
- **Triple test**: `tas1 tas.s` must produce byte-identical F1. `tas1 x.s == tas x.s` for the whole `kernel/asm/*.s` corpus. Only then may
  the proposer route new tools through `tas1`.
- **Persistence across clang rebuilds**: asm tools are stored as source (`kernel/asm/*.s`). After a clang rebuild (new layout), the host
  re-runs `tas` inside the new weights and re-splices them. Journals are layout-specific and are tagged with the base program's sha256.
- **Stretch (M9)**: `tmk/disasm.py` turns `microkernel.txt` into `kernel.s`; `tas kernel.s` reproduces the kernel. clang is then needed only for
  the very first bootstrap.

---

## 4. Weight-native filesystem (WNFS)

### 4.1 Current data-in-weights overhead [M][C]
- Static data: 1 non-zero byte = 3 instructions (triple) = 6 knot neurons (dense) = **~48 nnz** (1 KiB of random data:
  3,066 instructions, 6,130 neurons, 49,023 nnz; text is the same within 0.2%) [M].
- Boot cost: every session executes all triples. `i32.const` = 5 tokens, `i32.store8` = 2 tokens (reference.py `token_count`), so
  **12 tokens per baked byte per session** [C].
- File data (ramfs) is **not** in weights today. `fdata[32][512]` lives in memory and is written through the KV cache, and it is lost unless
  the session replay log is re-run (`session.py`).
- Dense TMK1 file cost per baked byte: 3 × 15,360 = **46 KB per byte** of `microkernel.bin` [D].

### 4.2 Tier A (no graph change, can ship first): word-store materializers
Encode a file block as a function: `local.set 0 ; {local.get 0 ; i32.const w ; i32.store off}×(nonzero words) ; return`.
1 KiB = 770 instructions, 1,538 neurons, 16.8k nnz dense; **769 neurons, 10.0k nnz merged** [M]. Execution:
15 tokens per 4 bytes = **3.75 tokens/byte**, paid lazily on first open of the file in a session (vs 12 at every boot).
The directory is a materializer chain, extended by splicing (§2.5 pattern). Use this to move today's prologue triples to word
stores as well (a `tmk/link.py` rewrite of compile_wasm Part 2 output): 1,380 → about 360 instructions [D].

### 4.3 Tier B (recommended end state): address-keyed knot ROM with KV overlay
**Graph change** (one time, in `interpreter.build`, specialized branch only), given `rom` = (ROM_BASE, bytes r[0..R−1]):
```python
rom_addr = persist(memory_read_address - ROM_BASE, name="rom_addr")      # A' (exact integer: stack_top_value + immediate + byte_index)
# second differences of r with r[-1]=r[R]=r[R+1]=0  ->  value 0 and slope 0 outside [0,R)
s = second_diff(r)                                                       # s_j, j = 0..R+1
_rom_knots = [ReGLUDimension(one_expr, rom_addr - j, name=f"rom_knot_{j}") for j in range(R+2) if s[j] != 0]
rom_byte = persist(Expression({k: s_j for k, s_j in zip(_rom_knots, nz(s))}), name="rom_byte")
hat = reglu(one, diff + 1) - 2 * reglu(one, diff) + reglu(one, diff - 1)  # 1 iff a RAM write to this exact address exists
unwritten = persist(1 - hat)
memory_byte_total = memory_byte + reglu(rom_byte, unwritten)             # read-your-writes: RAM shadows ROM byte-exactly
# use memory_byte_total in memory_sign and every result_byte/result_carry load term
```
- Activation math (engine): knot j has gate `x[rom_addr] − j·x[one]`, value `x[one]`, out `s_j → rom_byte`. 2+1+1 = **4 nnz per knot**.
  For integer A': `rom_byte = Σ_{j ≤ A'} s_j (A' − j) = r[A']`.
- **Bits per neuron**: 8 (one byte per knot) where content changes. Constant runs cost 0 (s_j = 0 inside a run; only 2–3 knots at
  edges). Zero-filled space costs nothing, so fixed-slot layouts are free.
- Overlay semantics: `diff = memory_byte_dirty_position − memory_read_address` is already computed. A written byte gives diff = 0, hat = 1,
  and RAM wins (including writes of 0, which act as **tombstones** for ROM bytes). An unwritten byte gives hat = 0 and the ROM value.
- Depth: `rom_byte` and `hat` can sit in layer 5's FFN next to `memory_byte+/−/+1`. `reglu(rom_byte, unwritten)` needs one more FFN, which pushes
  `memory_sign` (L6) and `result_carry` (L7) down by one. Expect **L = 9** (+12.5% attention/hull cost) [D]. Let the MILP decide.
- **Bake**: extend `bake.py` to expand **two** blocks: `_STEP_RE` and a new `_ROM_RE = r"^rom_knot_"`. The template gets an 8-byte ROM
  with non-zero s_j (so every edge exists) and is re-solved once; `milp_template.pkl` is versioned with a graph hash. After that,
  ROM growth is pure splicing, the same as instructions.
- Address window precision [D]: knot sums are bounded by 510·span. Worst case, every term rounds:
  `err ≤ K_knots · ½·ulp(510·span)`. With span ≤ 2^20 and K ≤ 2^20: ≤ 2^20 · 2^-24 = **0.0625 < 0.25**. So **ROM span ≤ 1 MiB per knot block**,
  proven worst case; more needs a second block keyed on another base (separate column, separate layer slot). The fast path
  (§2.8) makes it exact and the limit becomes `|S|·a < 2^63`.
- The immediate error (2.15e-8, enters A') × slope ≤ 255 adds ≤ 5.5e-6.

### 4.4 WNFS layout (fixed slots, maps straight onto today's C structs)
```c
#define WNFS_BASE  0x100000            /* 1 MiB; inside -Wl,--initial-memory=10485760 */
#define NINODE 240
#define FCAP   4096                    /* 240*4096 + 240*32 + 64 = 991,104 B  <= 2^20 */
struct wnfs_sb { int magic, gen, ninode, fcap; int pad[12]; };            /* 64 B, magic 'WNFS' */
#define SB    ((volatile struct wnfs_sb *)WNFS_BASE)
#define ITAB  ((struct inode *)(WNFS_BASE + 64))                           /* struct inode unchanged: 32 B */
#define FDATA(i) ((char *)(WNFS_BASE + 64 + NINODE*32 + (i)*FCAP))
```
`boot()`: `if (SB->magic != WNFS_MAGIC) { mkfs: root, /tmp, /home; SB->magic = WNFS_MAGIC; }`, so a flushed ROM skips mkfs. All
existing ramfs code works unchanged after replacing `itab[i]` → `ITAB[i]` and `fdata[i]` → `FDATA(i)`. Deletion stays
`type = T_FREE` (a RAM tombstone over ROM).

### 4.5 KV cache as write-back buffer; flush and compaction
- **Write path**: unchanged. Every store is tokens, i.e. KV/hull entries keyed by address (`memory_write_address`). Reads see the newest write
  (`LATEST` tie-break), else ROM.
- **Flush** (host, at a wait point, under the evolve lock):
  1. RAM image of `[WNFS_BASE, +span)`: run the tmk reference wrapper on the session's input stream (deterministic) and return `mem`
     (add `return_mem=True` to the tmk copy of `run`).
  2. `changed = {a : mem[a] != rom[a]}`. For each changed a, recompute s at a, a+1, a+2 (second difference). Edit, insert or remove
     knots. That is ≤ 3 neuron edits per changed byte, O(|changed|).
  3. Journal a ROM record `{gen, [(addr, old, new)]}` (invertible for rollback). `SB->gen` is part of the data and bumps.
  4. Live session: every changed address was written in RAM, so it reads RAM (hat = 1) and the ROM edit is invisible. Splice live without replay.
- **KV compaction ("hibernate into weights")**: after a flush, reboot a fresh session. `boot()` sees the magic and the FS is already
  there, so context length resets to the boot cost and nothing is replayed. This is the only way to reclaim KV (the hull cache has no delete).
- **Dedup/compaction**: a knot ROM needs no block GC. Space is fixed, and cost tracks content changes only, so deletes reduce the knot
  count (zeroing a slot on flush removes its knots). Optional later: content-addressed shared extents (inode → extent address), dedup at
  flush time on the host, with COW handled by the kernel on first write (copy to the private slot).
- Extend to full machine checkpoints: put `ftab/ptab/cwd/next_pid` in the ROM window too. Only valid at the wait point, where the call
  stack is known (`compute→getc_in`); resume needs a `resume()` path in `compute()`.

---

## 5. Budgets (per instruction, per KiB, latency)

### 5.1 Per compiled instruction
| representation | neurons | nnz | bytes in file |
|---|---|---|---|
| TMK1 dense (today) | 1.956 [M] (2 incl. dead) | 15.8 [M] | **15,360** [D] |
| TMK2 CSR, pairs | 1.956 | 15.8 | 15.8·12 + 1.956·24 ≈ **237** [D] |
| TMK2 CSR, merged knots | 0.999 [M] | 9.43 [M] | ≈ **137** [D] |
| TMK2 KNOT section | (0.999) | — | 8 (knot) + 10·8 (S) ≈ **88**; journal form **5** [D] |

### 5.2 Per KiB stored (random or text, same within 0.2%) [M except where noted]
| encoding | instructions | neurons | nnz | TMK1 bytes | TMK2 CSR bytes | tokens |
|---|---|---|---|---|---|---|
| today: store8 triples | 3,066 | 6,130 | 49,023 | 47.1 MB [D] | 735 KB [D] | 12,288 per boot |
| Tier A word stores | 770 | 1,538 | 16,757 | 11.8 MB [D] | 238 KB [D] | 3,840 on first open |
| Tier A merged | 770 | 769 | 9,979 | — | 138 KB [D] | 3,840 on first open |
| Tier B knot ROM [D] | 0 | ≤1,024 (only where bytes change) | ≤4,096 | — | ≤74 KB (≤1 KB knot form) | 0 |

### 5.3 Forward-pass latency [D, from M: 62.5 µs/token at 16,009 tok/s, README demo; layer 2 dominates]
Dense knot cost per token ≈ 2 gate-nnz × all knots, plus (1 + out-nnz) × knots with a > 0. For cursor knots, all knots with
i ≤ cursor are active, so on average about half. That gives ≈ 2·11,198 + 0.5·(11,198 + 45,240 out-nnz) ≈ 5–7·10^4 MACs, so **β ≈ 0.9–1.0 ns per MAC**.
- +1,000 instructions (dense, pairs): about +12 k MACs, **≈ +11 µs/token (+18%)**. Merged: about +7 µs.
- +1 KiB triples: about +6,130 neurons, **≈ +40 µs/token (+60%)**. Tier A merged: about +6 µs. Tier B dense: ≤ +5 µs per KiB, but a ROM is
  evaluated on **every** token, so 1 MiB dense = about **+4–5 ms/token (~200 tok/s)**. **Tier B requires the fast path.**
- Fast path (§2.8): L2 + ROM ≈ 10–20 cols × (log2 K + 2) ≈ 0.3–0.6 µs/token regardless of size. Expected single-core speedup
  ≥ 3× on today's kernel (attention and hulls then dominate). Measure in M2.
- `--threads` gains fall to ~1× after the fast path (no wide layer left to split). `--jobs` scaling is unchanged.

---

## 6. Roadmap (ordered milestones, files, acceptance tests)
| # | milestone | files | acceptance |
|---|---|---|---|
| M0 | Measurement harness | `scripts/l2_probe.py` (port of `analyze.py`/`precision.py`) | reproduces §1.4 / §2.6 numbers on a fresh build; prints ε, per-column errors, dead pairs |
| M1 | TMK2 container + loader | `tmk/tmk2.py`, `engine/tmk_engine.cpp` (magic switch) | TMK1→TMK2→engine gives a bit-identical demo trace; file ≤ 3 MB |
| M2 | Knot fast path | engine `KnotBlock`, `--no-fastpath`, `--snap` | `pytest` bit-exact suite passes with fastpath on/off; demo tok/s ≥ 2× (target 3×) |
| M3 | Guard + `ext_dispatch` relocation | `microkernel.c` hook, `tmk/link.py`, `ksyms.json` | `prog[-1]=='halt'`, unreachable; all existing tests pass; `foo` still prints command not found |
| M4 | Offline splice | `tmk/splice.py` (rows, verifier 1–7), journal | splice a hand-written `hello` tool: trace equals a fresh full bake's reference trace; old-PC fo bit-identical (assert in probe); splice < 10 ms |
| M5 | Live splice | engine `\x01splice/rollback`, `tmk/shell.py`, reference `program_swaps` | in one `--interactive` session: `hello` not found → splice → `hello` works, no replay, whole-session trace bit-exact vs reference with swap; rollback restores |
| M6 | `tas` stage 0 | `kernel/builtins/tas.c`, `tests/test_tas.py` | frames for 8 corpus tools; host-assembled (Python twin `tmk/tas_ref.py`) frames byte-identical; spliced tools bit-exact |
| M7 | Self-hosting | `kernel/asm/tas.s`, triple test | `tas1(tas.s) == tas(tas.s)` byte for byte; proposer path `--evolve --via tas` grows a command without clang |
| M8 | Knot merge | `tmk/tmk2.py --merge` | 5,719 L2 neurons / 54,009 nnz on the current kernel; suite bit-exact |
| M9 | Tier A data | `tmk/link.py` word-store prologue, materializers | prologue instruction count drops by ≥ 1,000; boot tokens drop accordingly; bit-exact |
| M10 | Tier B ROM graph | `interpreter.py` (vendor, documented in NOTICE), `bake.py` two-block expansion, template re-solve | ROM-backed `cat` of a pre-baked file works with 0 boot tokens; RAM write shadows ROM; suite bit-exact |
| M11 | WNFS + flush + hibernate | `microkernel.c` WNFS layout, `tmk/wnfs.py`, `session.py` | write files → flush → new session sees them with no replay; rollback a flush; ROM span assert ≤ 2^20 |

Later stretch goals: M12 `disasm` → `kernel.s`, then full self-rebuild; M13 copy-on-write multi-job splicing.

---

## 7. Risks, failure modes, hard limits
1. **BIG = 1e30 clear-key amplification** (§2.6). Any inexactness in a clear expression flips lookups globally. Mitigation: fast path with
   snap, P3 envelopes, and the full gate on every engine or graph change.
2. **Guard violation**: a spliced program whose last instruction executes leaks ε·Δ into old tokens, so a live session is no longer
   bit-exact. The verifier hard-fails it.
3. **Context ceiling [D]**: keys on `position` use `position_sq = p²` (engine `x[2] += pos*pos`). The score gap is 1 against magnitude p², so
   p ≤ 2^25 ≈ 33.5 M tokens is the safe limit and p ≥ 2^26 breaks (ulp(p²) ≥ 1). This bounds the KV write-back buffer per session. The hull's own geometric
   predicates may be tighter, so measure with a synthetic long session in M5. Mitigation: flush + reboot (§4.5).
4. **PC ceiling**: dense path N ≤ 2^17 (P2). With the fast path, int64 prefix sums are exact up to |S|·N < 2^63, and the practical limit is
   ε = 3u·N times Δ^imm, so keep N ≤ 2^20 unless `--snap` is on. Branch offsets are int32.
5. **Memory/ROM ceilings**: K² < 2^48 → addresses < 2^24 (P5); one knot ROM block spans ≤ 1 MiB (proven worst case, dense path).
   Initial memory is 10 MiB (`-Wl,--initial-memory`).
6. **Per-token FFN scaling**: dense cost is linear in instructions plus ROM bytes. Without M2, a 1 MiB ROM runs at ~200 tok/s.
7. **Locals**: 64 per frame (`LOCAL_STRIDE = 256`). Call depth enters the local key as 256·depth, so deep recursion grows keys
   (watch P5).
8. **Bootstrap hazards**: a faulty `tas1` can emit structurally valid but wrong code. The trust root is the host verifier plus the
   reference interpreter, never in-weights code. Rate-limit splices, journal everything, and keep an atomic rollback. Two splicers racing:
   the stale-base rejection applies (same as `evolve` generations).
9. **Layout drift**: a clang rebuild invalidates journals, so tag them with the base program sha256 and re-splice asm tools from source.
10. **Thread nondeterminism**: `--threads` changes float summation order. The gate must use the same thread count as production,
    or the fast path, which leaves nothing to split.
11. **Engine drops dead neurons** at load (empty out range). Mutations must be able to *insert* a pair for a dead PC (`KnotIndex::pair_neuron = -1`).
12. **Vendor edits**: the Tier B graph change modifies `vendor/transformer-vm`. Record it in NOTICE, as the existing precision fix is.

---

## Appendix A: measured raw values (current build)
- `analysis.json`: header V=881 D=40 L=8 H=20 F=11454 stop=600; per-layer live neurons [7, 6, 11202, 27, 20, 23, 38, 42];
  L2 nnz 90,471 (knots 90,455 + aux 16); engine nnz total 98,994; emb nnz 2,045; head nnz 5,348.
- `precision.json`: cursor ε ≤ 9.09e-13; per-column max errors as in §2.6; unfixed immediate 3.90625e-3 (worst at PCs 4443/5667/4145/4486);
  with forced ε = 1e-12 / 1e-9 / 1e-6, the fixed immediate error is 2.9e-8 / 2.9e-5 / 2.9e-2 (linear in ε·Δ_max = ε·28,766).
- `fsstats.json`: full program 5,599 live pairs → 11,198 neurons / 90,455 nnz; merged 5,719 / 54,009; prologue 1,392 instructions
  (2,782 neurons, 22,257 nnz); per-KiB rows in §5.2.
- Note: const_byte_2 and const_byte_3 have identical Δ sequences in this build (slots 22 and 23), so structural column ID must
  use `allocation.yaml` names to tell them apart.
