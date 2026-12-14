"""Where the tokens of each workload go. Run by hand, a few seconds:

  uv run python scripts/hotspots.py          # every workload of bench/workloads.py
  uv run python scripts/hotspots.py shell    # one

Each workload is run once in the reference interpreter, which says which instruction ran when. Its tokens are counted the way the engine
counts them, and the total is checked against the engine's own count. Three lists follow:
  - the busiest loops: where they are, how often they ran, what they cost a round, and what they do when that is simple to see;
  - the source operations the lowering expanded (a divide, a mask, a shift by a constant) and what they cost in the run;
  - the groups of instructions that would save most if one operation did them (an estimate: nothing here changes the machine).
Shares are of the workload's tokens. A loop's tokens are those of its own instructions, not of what it calls."""
import argparse
import bisect
import collections
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bench"))

import wasmmap
import workloads
from transformer_vm.wasm import reference

from tmk.kernel import load_program

MAX_TOKENS = 50_000_000
LOOPS_SHOWN, EXPANSIONS_SHOWN, GROUPS_SHOWN = 8, 6, 5
MAX_GROUP = 7   # instructions in one fused operation, at most
CONST = "const"   # the key of the constant part of a value in describe_loop

# tokens per executed instruction, as the reference interpreter (and so the engine) counts them; anything else costs 5
TOKENS = {"br": 6, "call": 6, "return": 6, "drop": 1, "halt": 1, "output": 1, "i32.store8": 2, "i32.store16": 3, "tool.store8": 2}   # tool.store: 4 bytes and the commit, 5 like the rest
JUMPS = {"br", "br_if", "call", "return"}
SEGMENT_ENDS = JUMPS | {"output", "halt", "input_base"}


def signed(v):
    return v - (1 << 32) if v >= 1 << 31 else v


def token_cost(op, taken):
    """Tokens one executed instruction generates. A conditional jump is 6 when taken and 1 when not; input_base is the prompt."""
    if op == "input_base":
        return 0
    if op == "br_if":
        return 6 if taken else 1
    return TOKENS.get(op, 5)


class Fetches(list):
    """The program, noting every pc the interpreter reads."""

    def __init__(self, program):
        super().__init__(program)
        self.pcs = []

    def __getitem__(self, pc):
        self.pcs.append(pc)
        return super().__getitem__(pc)


def execute(program, script):
    """The pc of every instruction the program executes for the script, in order."""
    fetched = Fetches(program)
    count, _, _ = reference.run(fetched, script, max_tokens=MAX_TOKENS)
    return fetched.pcs[-count:]


def token_costs(program, pcs):
    """Tokens of each executed instruction, in the order of pcs."""
    following = pcs[1:] + [None]
    return [token_cost(program[pc][0], after != pc + 1) for pc, after in zip(pcs, following)]


# ---------------------------------------------------------------------------- loops
def find_loops(program):
    """{pc: (head, last) of the smallest loop around it}. A jump back to an earlier pc closes a loop; jumps to one head make one loop."""
    last_of = {}
    for pc, (op, imm) in enumerate(program):
        if op in ("br", "br_if") and pc + 1 + signed(imm) <= pc:
            head = pc + 1 + signed(imm)
            last_of[head] = max(last_of.get(head, 0), pc)
    around = {}
    for head, last in sorted(last_of.items(), key=lambda item: item[0] - item[1]):   # widest first, so the narrowest wins
        for pc in range(head, last + 1):
            around[pc] = (head, last)
    return around


def plus(a, b, sign=1):
    """a + sign * b, with a value kept as {name: factor}: the locals at the start of the round, CONST, or something opaque."""
    out = dict(a)
    for key, factor in b.items():
        out[key] = out.get(key, 0) + sign * factor
    return {key: factor for key, factor in out.items() if factor}


def describe_loop(program, head, last):
    """What a loop does when it has a single path and is simple: '' otherwise. Follows one round, then looks at what changed."""
    stack, local, stores, loads = [], {}, [], []

    def pop(pc):
        return stack.pop() if stack else {f"?{pc}": 1}

    for pc in range(head, last + 1):
        op, imm = program[pc]
        if op == "local.get":
            stack.append(local.get(imm, {imm: 1}))
        elif op == "local.set":
            local[imm] = pop(pc)
        elif op == "local.tee":
            local[imm] = stack[-1]
        elif op == "local.addi":
            local_index, constant = imm >> 24, imm & 0xFFFFFF
            local[local_index] = plus(local.get(local_index, {local_index: 1}), {CONST: constant - ((constant & 0x800000) << 1)})
        elif op == "i32.const":
            stack.append({CONST: signed(imm)} if imm else {})
        elif op in ("i32.add", "i32.sub"):
            b, a = pop(pc), pop(pc)
            stack.append(plus(a, b, 1 if op == "i32.add" else -1))
        elif "load" in op:
            loads.append(plus(pop(pc), {CONST: imm}))
            stack.append({f"memory{len(loads) - 1}": 1})
        elif "store" in op:
            value, address = pop(pc), pop(pc)
            stores.append((plus(address, {CONST: imm}), value))
        elif op == "br_if":
            pop(pc)
            target = pc + 1 + signed(imm)
            if head < target <= last or (target == head and pc != last):
                return ""   # a second path inside the loop
        elif op == "br":
            if pc + 1 + signed(imm) != head:
                return ""
        elif op == "drop":
            pop(pc)
        elif op == "select":
            pop(pc), pop(pc), pop(pc)
            stack.append({f"?{pc}": 1})
        elif op == "output":
            return "print"
        elif op.startswith("i32."):
            pop(pc)
            if op != "i32.eqz":
                pop(pc)
            stack.append({f"?{pc}": 1})
        else:
            return ""   # a call or a return

    change = {k: plus(v, {k: 1}, -1) for k, v in local.items()}   # what one round adds to each local it sets
    counting = {k for k, d in change.items() if set(d) == {CONST}}   # x += constant
    adding = {k for k, d in change.items() if d and k not in counting
              and all(key == CONST or (isinstance(key, int) and not change.get(key)) for key in d)}   # x += a value that stays the same
    if not counting and not adding:
        return ""
    if not stores and not loads:
        if any(d and k not in counting and k not in adding for k, d in change.items()):
            return ""
        if adding and counting:
            return "multiply by repeated addition"
        return "divide or shift by repeated subtraction" if len(counting) >= 2 else "count up to a limit"
    moving = counting | adding   # locals that change from round to round: an address that uses one walks through memory
    walks = any(key in moving for address, _ in stores for key in address) or any(key in moving for address in loads for key in address)
    if not walks:
        return ""
    if stores and not loads and all(key == CONST or isinstance(key, int) for _, value in stores for key in value):
        return f"fill memory ({len(stores)} store)"
    if len(stores) == 1 and loads and set(stores[0][1]) == {"memory0"}:
        return "copy memory"
    if loads and not stores:
        return f"scan or compare memory ({len(loads)} load)"
    return ""


def print_loops(program, pcs, costs, total, name_of):
    around = find_loops(program)
    tokens, runs = collections.Counter(), collections.Counter()
    for pc, cost in zip(pcs, costs):
        runs[pc] += 1
        if pc in around:
            tokens[around[pc]] += cost
    # a round runs the head once, unless an inner loop starts at the same pc: then the jump that closes this loop is the count
    rounds = {loop: runs[loop[0]] if around[loop[0]] == loop else runs[loop[1]] for loop in tokens}
    print(f"busiest loops ({sum(tokens.values()) / total:.0%} of the tokens run in loops)")
    for loop, spent in tokens.most_common(LOOPS_SHOWN):
        head, last = loop
        what = describe_loop(program, head, last)
        print(f"  {spent / total:6.1%}  {name_of(head):<16} {rounds[loop]:>8,} rounds x {spent / max(rounds[loop], 1):5.0f} tokens"
              f"  pc {head}-{last}  {what}".rstrip())


# ---------------------------------------------------------------------------- lowering
def print_expansions(functions, pcs, costs, total):
    spent = collections.Counter()
    runs = collections.Counter()
    for pc, cost in zip(pcs, costs):
        spent[pc] += cost
        runs[pc] += 1
    tokens, uses = collections.Counter(), collections.Counter()
    for fn in functions:
        for ex in fn.expansions:
            key = (fn.name, ex.what)
            tokens[key] += sum(spent[pc] for pc in range(ex.first, ex.last + 1))
            uses[key] += runs[ex.first]
    print("source operations the lowering expanded (tokens inside the expansion)")
    for key, spent_here in tokens.most_common(EXPANSIONS_SHOWN):
        function, what = key
        print(f"  {spent_here / total:6.1%}  {function:<16} {what:<18} {uses[key]:>8,} uses x {spent_here / max(uses[key], 1):5.0f} tokens")


# ---------------------------------------------------------------------------- groups worth one operation
STACK = {"i32.const": (0, 1), "local.get": (0, 1), "local.set": (1, 0), "local.tee": (1, 1), "drop": (1, 0), "select": (3, 1),
         "i32.eqz": (1, 1), "br": (0, 0), "br_if": (1, 0)}   # (values taken from the stack, values left)
HAS_IMMEDIATE = {"i32.const", "local.get", "local.set", "local.tee", "br", "br_if"}


def stack_effect(op):
    if op in STACK:
        return STACK[op]
    if "store" in op:
        return (2, 0)
    if "load" in op:
        return (1, 1)
    return (2, 1) if op.startswith("i32.") else None


def saving(group):
    """Tokens saved each time one instruction does the whole group, or None when one could not: the group may give one result (a value, a
    local, or a jump), read three values and carry three immediates at most, and do at most one arithmetic step, no memory access.
    `group` is a list of (op, taken)."""
    taken_from_below = depth = writes = jumps = immediates = arithmetic = 0
    for op, _ in group:
        effect = stack_effect(op)
        if effect is None or "load" in op or "store" in op:
            return None
        pops, pushes = effect
        if depth < pops:
            taken_from_below += pops - depth
            depth = pops
        depth += pushes - pops
        writes += op in ("local.set", "local.tee")
        jumps += op in ("br", "br_if")
        immediates += op in HAS_IMMEDIATE
        arithmetic += op.startswith("i32.") and op not in ("i32.const", "i32.eqz")
    reads = taken_from_below + sum(op == "local.get" for op, _ in group)
    if writes + depth + jumps > 1 or reads > 3 or immediates > 3 or arithmetic > 1:
        return None
    spent = sum(token_cost(op, taken) for op, taken in group)
    one_operation = next(token_cost(op, taken) for op, taken in group if op in ("br", "br_if")) if jumps else 5
    return spent - one_operation


def fusion_candidates(program, pcs, total):
    """[(group, share of the tokens it saves, share left after it)] by repeatedly taking the group that saves most and counting again.
    A group that ends in a taken jump and one that ends in a jump not taken are counted apart."""
    following = pcs[1:] + [None]
    symbol_of, op_of = {}, {}
    targets = {pc + 1 + signed(imm) for pc, (op, imm) in enumerate(program) if op in ("br", "br_if", "call")}
    segments, current = collections.Counter(), []
    for pc, after in zip(pcs, following):
        op = program[pc][0]
        key = (op, op == "br_if" and after != pc + 1)
        symbol = symbol_of.setdefault(key, chr(0x100 + len(symbol_of)))
        op_of[symbol] = key
        if pc in targets and current:   # a group never takes in a jump's target: it could not be jumped to
            segments["".join(current)] += 1
            current = []
        current.append(symbol)
        if op in SEGMENT_ENDS:
            segments["".join(current)] += 1
            current = []
    if current:
        segments["".join(current)] += 1

    saved_by = {}

    def saved(pattern):
        if pattern not in saved_by:
            saved_by[pattern] = saving([op_of[c] for c in pattern])
        return saved_by[pattern]

    left, rows = float(total), []
    for _ in range(GROUPS_SHOWN):
        gain = collections.Counter()
        for segment, times in segments.items():
            seen = set()
            for length in range(2, MAX_GROUP + 1):
                for i in range(len(segment) - length + 1):
                    pattern = segment[i:i + length]
                    if "|" in pattern or pattern in seen:
                        continue
                    seen.add(pattern)
                    per_use = saved(pattern)
                    if per_use and per_use > 0:
                        gain[pattern] += times * segment.count(pattern) * per_use
        if not gain:
            break
        best, tokens = gain.most_common(1)[0]
        left -= tokens
        taken_out = collections.Counter()
        for segment, times in segments.items():
            taken_out[segment.replace(best, "|")] += times
        segments = taken_out
        rows.append((best, tokens / total, left / total, op_of))
    return rows


def print_groups(program, pcs, total):
    print("groups of instructions that would save most as one operation each (estimate; best first, then counted again)")
    for pattern, share, left, op_of in fusion_candidates(program, pcs, total):
        names = " ; ".join(op_of[c][0].replace("i32.", "").replace("local.", "l.") + ("*" if op_of[c][1] else "") for c in pattern)
        print(f"  saves {share:5.1%}  leaves {left:6.1%}  {names}")
    print("  (* a jump that is taken)")


# ---------------------------------------------------------------------------- main
def report(name, functions):
    with workloads.kernel_for(name) as (weights, txt):
        engine = workloads.engine_tokens(name, weights)
        program = load_program(txt)
    pcs = execute(program, workloads.script_of(name))
    costs = token_costs(program, pcs)
    total = sum(costs)
    starts = [fn.start for fn in functions]
    kernel_end = functions[-1].end

    def name_of(pc):
        return "grown tools" if pc >= kernel_end else functions[bisect.bisect_right(starts, pc) - 1].name

    check = "equal to the engine's count" if total == engine else f"NOT the engine's {engine:,}: the cost model is out of date"
    print(f"== {name}: {total:,} tokens ({check}), {len(pcs):,} instructions")
    print_loops(program, pcs, costs, total, name_of)
    print_expansions(functions, pcs, costs, total)
    print_groups(program, pcs, total)
    print()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("workload", nargs="*", choices=list(workloads.WORKLOADS), help="default: all")
    args = ap.parse_args()
    functions = wasmmap.kernel_functions()
    for name in args.workload or workloads.WORKLOADS:
        report(name, functions)


if __name__ == "__main__":
    main()
