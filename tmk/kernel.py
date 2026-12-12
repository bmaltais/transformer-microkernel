"""Compile the microkernel to WASM / token programs, and run reference executions."""

from __future__ import annotations

import os
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KERNEL_C = os.path.join(ROOT, "kernel", "microkernel.c")
BUILD = os.path.join(ROOT, "build-out")
KERNEL_WASM = os.path.join(BUILD, "microkernel.wasm")
KERNEL_TXT = os.path.join(BUILD, "microkernel.txt")
KERNEL_BIN = os.path.join(BUILD, "microkernel.bin")
OPT = os.environ.get("TMK_OPT", "-Oz")


def compile_kernel(c_path=KERNEL_C, wasm_path=KERNEL_WASM, txt_path=KERNEL_TXT, opt=OPT):
    from transformer_vm.compilation.compile_wasm import compile_wasm_to_prefix, find_clang

    os.makedirs(os.path.dirname(wasm_path), exist_ok=True)
    runtime_h = os.path.join(os.path.dirname(__import__("transformer_vm.compilation", fromlist=["x"]).__file__), "runtime.h")
    cmd = [
        find_clang(), "--target=wasm32", "-nostdlib", opt, "-fno-builtin", "-fno-jump-tables",
        "-mllvm", "--combiner-store-merging=false",
        "-Wl,--no-entry", "-Wl,--export=compute", "-Wl,--export=__heap_base",
        "-Wl,-z,stack-size=4096", "-Wl,--initial-memory=10485760",
        f"-include{runtime_h}", "-o", wasm_path, c_path,
    ]
    subprocess.run(cmd, check=True)
    prefix, input_base = compile_wasm_to_prefix(wasm_path)
    with open(txt_path, "w") as f:
        f.write(prefix)
    n = len(prefix.split("\n")) - 3
    return n, input_base


def load_program(txt_path=KERNEL_TXT):
    from transformer_vm.wasm.reference import load_program as lp

    program, _ = lp(txt_path)
    return program


def input_tokens(script: str) -> list[str]:
    """Specialized-model prompt: start + script bytes + NUL + commit."""
    toks = ["start"]
    for b in script.encode("utf-8") + b"\x00":
        if 0x20 < b < 0x7F and chr(b) not in ("{", "}"):
            toks.append(chr(b))
        else:
            toks.append(f"{b:02x}")
    toks.append("commit(+0,sts=0,bt=0)")
    return toks


def reference_trace(program, script: str, max_tokens=50_000_000):
    """Execute the lowered program with upstream's reference interpreter.

    Returns (wasm_instructions_executed, token_trace, stdout)."""
    from transformer_vm.wasm.reference import run

    n_instr, _ntok, out, trace = run(program, script, max_tokens=max_tokens, trace=True)
    return n_instr, ["start"] + trace, out


def wasmtime_stdout(script: str, wasm_path=KERNEL_WASM) -> str:
    """Run the original (unlowered) .wasm in a real WASM engine (wasmtime)."""
    import wasmtime

    engine = wasmtime.Engine()
    store = wasmtime.Store(engine)
    module = wasmtime.Module.from_file(engine, wasm_path)
    out = bytearray()

    def output_byte(c):
        out.append(c & 0xFF)

    func = wasmtime.Func(store, wasmtime.FuncType([wasmtime.ValType.i32()], []), output_byte)
    linker = wasmtime.Linker(engine)
    linker.define(store, "env", "output_byte", func)
    inst = linker.instantiate(store, module)
    exports = inst.exports(store)
    mem = exports["memory"]
    heap_base = exports["__heap_base"].value(store)
    base = (heap_base + 15) & ~15
    data = script.encode("utf-8") + b"\x00"
    mem.write(store, data, base)
    exports["compute"](store, base)
    return out.decode("latin-1")
