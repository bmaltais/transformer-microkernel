"""Fast First-Futamura baking for large programs ("template schedule expansion").

Upstream transformer-vm schedules every graph dimension with a MILP. For a
specialized (program-baked) model, the program adds 2*(N-1) "step" ReGLU
neurons (r_pos[i], r_neg[i]) that all read the same inputs (cursor, one) and
feed the same handful of piecewise-constant cursor lookups. The rest of the
graph is identical for every program. A MILP over ~17k extra neurons is
intractable, so we:

  1. build the graph for a tiny template program (TEMPLATE_N instructions,
     chosen so every cursor lookup has non-zero steps -> identical edges),
  2. solve the MILP once on that template,
  3. map the template schedule onto the real program's graph by creation
     order, expanding the step-neuron block to all 2*(N-1) neurons in the
     same FFN layer.

This is O(N) and takes seconds for ~10k-instruction programs.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import re
import tempfile
import time

logger = logging.getLogger("tmk.bake")

TEMPLATE_N = 8
_STEP_RE = re.compile(r"^(r_pos|r_neg|step_pos_|step_neg_)")


def template_program(n=TEMPLATE_N):
    a = {"opcode": "i32.const", "bytes": [1, 2, 3, 4]}
    b = {"opcode": "local.set", "bytes": [5, 6, 7, 8]}
    return [dict(a if i % 2 == 0 else b) for i in range(n)]


def _step_block(dims):
    from transformer_vm.graph.core import ReGLUDimension

    idx = [i for i, d in enumerate(dims) if isinstance(d, ReGLUDimension) and _STEP_RE.match(d.name or "")]
    if not idx:
        raise RuntimeError("no step-neuron block found in graph")
    lo, hi = idx[0], idx[-1] + 1
    if hi - lo != len(idx):
        raise RuntimeError("step-neuron block is not contiguous")
    return lo, hi


@contextlib.contextmanager
def _in_dir(path):
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


def build_graph(program):
    from transformer_vm.wasm.interpreter import WASMMachine

    return WASMMachine(program=program).build()


_TEMPLATE_CACHE = {}
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def template_key():
    """Content hash of everything the template schedule depends on: the template
    program, this module (template + expansion logic) and the graph / scheduler /
    weight-builder sources."""
    import hashlib

    import transformer_vm

    h = hashlib.sha256(repr((TEMPLATE_N, template_program())).encode())
    pkg = os.path.dirname(transformer_vm.__file__)
    for rel in ("wasm/interpreter.py", "scheduler/milp.py", "model/weights.py", "graph/core.py"):
        with open(os.path.join(pkg, rel), "rb") as f:
            h.update(rel.encode() + f.read())
    with open(os.path.abspath(__file__), "rb") as f:
        h.update(b"tmk/bake.py" + f.read())
    return h.hexdigest()[:16]


def cache_path():
    """$TMK_MILP_CACHE (a directory) or build-out/, file milp_template-<content hash>.pkl."""
    d = os.environ.get("TMK_MILP_CACHE") or os.path.join(_ROOT, "build-out")
    return os.path.join(d, f"milp_template-{template_key()}.pkl")


def _expandable(tpl_pg, sched):
    lo, hi = _step_block(tpl_pg.all_dims)
    step_ids = {id(d) for d in tpl_pg.all_dims[lo:hi]}
    return not any(id(d) in step_ids for s in sched.get("alive_after", {}).values() for d in s)


def template_schedule(workdir=None):
    """(template graph, MILP schedule). The template is program-independent, so the
    solved schedule is memoized in-process and pickled (graph + schedule together,
    so object identity survives) to build-out/milp_template.pkl. Every candidate
    is still checked bit-exact, so a stale cache cannot promote a wrong model."""
    import pickle

    from transformer_vm.scheduler import milp

    if "v" in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE["v"], 0.0
    t0 = time.time()
    CACHE_PATH = cache_path()
    if os.path.exists(CACHE_PATH):
        with contextlib.suppress(Exception):
            with open(CACHE_PATH, "rb") as f:
                tpl_pg, sched = pickle.load(f)
            if _expandable(tpl_pg, sched):
                _TEMPLATE_CACHE["v"] = (tpl_pg, sched)
                return _TEMPLATE_CACHE["v"], time.time() - t0
    with contextlib.ExitStack() as stack:
        workdir = workdir or stack.enter_context(tempfile.TemporaryDirectory(prefix="tmk_milp_"))   # the solver's scratch files
        for attempt in range(5):  # the time-limited MILP is not deterministic; keep a schedule we can expand
            tpl_pg = build_graph(template_program())
            with _in_dir(workdir):
                sched = milp.milp_schedule(tpl_pg.input_tokens, tpl_pg.output_tokens, program_graph=tpl_pg, log=logger.debug)
            if _expandable(tpl_pg, sched):
                break
            logger.info("template schedule keeps a step neuron alive across a boundary; re-solving (%d)", attempt + 1)
        else:
            raise RuntimeError("could not find an expandable template schedule")
    _TEMPLATE_CACHE["v"] = (tpl_pg, sched)
    with contextlib.suppress(Exception):
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        tmp = CACHE_PATH + f".{os.getpid()}.tmp"
        with open(tmp, "wb") as f:
            pickle.dump((tpl_pg, sched), f)
        os.replace(tmp, CACHE_PATH)
    return _TEMPLATE_CACHE["v"], time.time() - t0


def expanded_schedule(real_pg, workdir=None):
    """Solve (or reuse) the MILP on a template and expand it to real_pg."""
    (tpl_pg, sched), t_milp = template_schedule(workdir)

    T, R = tpl_pg.all_dims, real_pg.all_dims
    t_lo, t_hi = _step_block(T)
    r_lo, r_hi = _step_block(R)
    if t_lo != r_lo or len(T) - t_hi != len(R) - r_hi:
        raise RuntimeError("template graph does not line up with the real graph")
    if len(tpl_pg.all_lookups) != len(real_pg.all_lookups):
        raise RuntimeError("lookup count mismatch between template and real graph")

    t_index = {id(d): i for i, d in enumerate(T)}
    step_ids = {id(d) for d in T[t_lo:t_hi]}
    real_block = R[r_lo:r_hi]

    def mapd(d):
        i = t_index[id(d)]
        if t_lo <= i < t_hi:
            raise KeyError("step dim must be expanded, not mapped")
        j = i if i < t_lo else i - t_hi + r_hi
        rd = R[j]
        if type(rd) is not type(d):
            raise RuntimeError(f"type mismatch mapping {d.name} -> {rd.name}")
        return rd

    lu_index = {id(lu): i for i, lu in enumerate(tpl_pg.all_lookups)}

    std_layers = []
    for attn, p1, ffn, p2 in sched["std_layers"]:
        new_attn = [real_pg.all_lookups[lu_index[id(lu)]] for lu in attn]
        new_ffn, expanded = [], False
        for d in ffn:
            if id(d) in step_ids:
                if not expanded:
                    new_ffn.extend(real_block)
                    expanded = True
            else:
                new_ffn.append(mapd(d))
        std_layers.append(([*new_attn], [mapd(d) for d in p1], new_ffn, [mapd(d) for d in p2]))

    alive_after = {}
    for k, s in sched.get("alive_after", {}).items():
        if any(id(d) in step_ids for d in s):
            raise RuntimeError("step neuron alive across a boundary; unsupported")
        alive_after[k] = frozenset(mapd(d) for d in s)

    return {"std_layers": std_layers, "num_layers": sched["num_layers"], "alive_after": alive_after}, t_milp


def bake(program, workdir=None):
    """Return (model, all_tokens, tok_to_idx_map, stats)."""
    from transformer_vm.model import weights as W
    from transformer_vm.scheduler import milp

    t0 = time.time()
    real_pg = build_graph(program)
    sched, t_milp = expanded_schedule(real_pg, workdir)
    orig = milp.milp_schedule
    milp.milp_schedule = lambda *a, **k: sched
    try:
        model, all_tokens, tok_to_idx_map, _ = W.build_model(program_graph=real_pg)
    finally:
        milp.milp_schedule = orig
    t_total = time.time() - t0
    stats = model_stats(model)
    stats.update(instructions=len(program), milp_seconds=round(t_milp, 2), bake_seconds=round(t_total, 2), vocab=len(all_tokens))
    return model, all_tokens, tok_to_idx_map, stats


def model_stats(model):
    n_params = sum(p.numel() for p in model.parameters())
    nnz = int(sum((p != 0).sum().item() for p in model.parameters()))
    return {
        "d_model": int(model.tok.weight.shape[1]),
        "n_layers": len(model.attn),
        "n_heads": int(model.attn[0].num_heads),
        "d_ffn": int(model.ff_in[0].weight.shape[0] // 2),
        "params": int(n_params),
        "nonzero": nnz,
        "sparsity_pct": round(100.0 * (1 - nnz / n_params), 3),
    }


def file_stats(path):
    """params / nonzero / sparsity of the TMK1 file as written (after the shared-knot merge)."""
    import numpy as np

    from .splice import TMK1

    m = TMK1(path)
    arrs = [m.emb, m.head] + m.attn + m.fi + m.fo
    params = int(sum(a.size for a in arrs))
    nnz = int(sum(np.count_nonzero(a) for a in arrs))
    return {"params": params, "nonzero": nnz, "sparsity_pct": round(100.0 * (1 - nnz / params), 3), "d_ffn": m.F}


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description="Bake a compiled program (.txt) into transformer weights")
    ap.add_argument("program")
    ap.add_argument("--out", required=True)
    ap.add_argument("--stats", default=None, help="write JSON stats here")
    ap.add_argument("--no-merge", action="store_true", help="keep the 2*(N-1) knot pairs (no shared-knot merge)")
    ap.add_argument("--alloc", default="allocation.yaml", help="allocation.yaml written by the bake (slot names)")
    args = ap.parse_args()

    from transformer_vm.model.weights import save_weights
    from transformer_vm.specialize import parse_program

    program = parse_program(args.program)
    model, all_tokens, _, stats = bake(program)
    save_weights(model, all_tokens, args.out)
    if not args.no_merge:  # Phase 3A shared-knot merge (pure weight transform, docs/phase3-spec.md 2.7)
        from .splice import merge_bin

        t0 = time.time()
        ms = merge_bin(args.out, args.out, args.alloc)
        stats.update(l2_neurons_pairs=ms["l2_neurons_before"], l2_neurons=ms["l2_neurons_after"], d_ffn=ms["d_ffn"],
                     merge_seconds=round(time.time() - t0, 3))
    stats.update(file_stats(args.out))   # post-merge: what is actually on disk
    stats["weights_bytes"] = os.path.getsize(args.out)
    logger.info("baked: %s", stats)
    if args.stats:
        import json

        with open(args.stats, "w") as f:
            json.dump(stats, f, indent=2)


if __name__ == "__main__":
    main()
