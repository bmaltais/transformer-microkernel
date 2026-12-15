"""The kernel compile of `./build.sh`: the base kernel and the lane kernel (the base plus builtins-lane.txt, for the app engine), each compiled again only when
what it is made from changed (`kernel.key` beside its program, as `bake.key` is for the weights). Run from the repo root: `uv run python scripts/kernel_build.py`."""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tmk.kernel import (
    BUILTINS_DIR,
    KERNEL_C,
    KERNEL_TXT,
    KERNEL_WASM,
    OPT,
    compile_kernel,
    ksyms_path,
)


def kernel_key(c_path=KERNEL_C, opt=OPT, builtins_dir=BUILTINS_DIR, lane=False):
    """What a compiled kernel is made from, as one hash: its source, every builtin and both lists, the clang that compiles it (its version), the options, runtime.h,
    and the python that lowers it."""
    from transformer_vm.compilation.compile_wasm import find_clang
    comp = Path(__import__("transformer_vm.compilation", fromlist=["x"]).__file__).parent
    h = hashlib.sha256(f"{opt} lane={lane} {subprocess.run([find_clang(), '--version'], capture_output=True, text=True, check=True).stdout}".encode())
    for f in (Path(c_path), ROOT / "tmk" / "kernel.py", ROOT / "tmk" / "link.py", comp / "runtime.h", *sorted(comp.glob("*.py")), *sorted(Path(builtins_dir).glob("*"))):
        h.update(f.name.encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


def compile_kernel_if_changed(c_path=KERNEL_C, wasm_path=KERNEL_WASM, txt_path=KERNEL_TXT, **kw):
    """`compile_kernel`, unless the program in `txt_path` was made from what the kernel is made from now: (lowered instructions, input_base, compiled again)."""
    key_file = Path(os.path.dirname(os.path.abspath(wasm_path)), "kernel.key")
    key = kernel_key(c_path, kw.get("opt", OPT), kw.get("builtins_dir", BUILTINS_DIR), kw.get("lane", False))
    if all(os.path.exists(f) for f in (wasm_path, txt_path, ksyms_path(txt_path))) and key_file.exists():
        done = key_file.read_text().split()
        if done[:1] == [key]:
            return int(done[1]), int(done[2]), False
    key_file.unlink(missing_ok=True)
    n, ib = compile_kernel(c_path, wasm_path, txt_path, **kw)
    key_file.write_text(f"{key} {n} {ib}\n")
    return n, ib, True


if __name__ == "__main__":
    for lane in (False, True):
        out = ROOT / "build-out" / ("lane" if lane else "")
        n, ib, again = compile_kernel_if_changed(KERNEL_C, str(out / "microkernel.wasm"), str(out / "microkernel.txt"), lane=lane)
        print(f"  {'lane: ' if lane else ''}{n} lowered WASM instructions, input_base={ib}" + ("" if again else " (unchanged)"))
