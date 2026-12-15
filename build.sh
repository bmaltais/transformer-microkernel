#!/usr/bin/env bash
# Build everything: kernel C -> wasm32 -> lowered program -> baked weights, plus the C++ engine.
# The bake and the engines are skipped when nothing they are made from changed; `rm -rf build-out` builds everything again.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build-out
uv sync -q
echo "[1/3] compiling kernel/microkernel.c -> wasm32 -> lowered transformer-vm program (the base, and the lane kernel: the base plus builtins-lane.txt)"
uv run python -c "
from tmk.kernel import KERNEL_C, LANE_TXT, LANE_WASM, compile_kernel
n, ib = compile_kernel(); print(f'  {n} lowered WASM instructions, input_base={ib}')
n, ib = compile_kernel(KERNEL_C, LANE_WASM, LANE_TXT, lane=True); print(f'  lane: {n} lowered WASM instructions')" 2>&1 | grep -v INFO
echo "[2/3] baking the program into transformer weights (First Futamura Projection)"
root=$PWD
bake() {   # bake DIR: DIR/microkernel.txt -> DIR/microkernel.bin, skipped when what it is made from is unchanged
  key=$({ cat "$1/microkernel.txt" tmk/bake.py tmk/splice.py tmk/link.py uv.lock; find vendor/transformer-vm -name '*.py' | LC_ALL=C sort | xargs cat; } | sha256sum)
  if [ -f "$1/microkernel.bin" ] && [ -f "$1/allocation.yaml" ] && [ "$(cat "$1/bake.key" 2>/dev/null)" = "$key" ]; then
    echo "  weights unchanged: $1/microkernel.bin"
  else
    rm -f "$1/bake.key"
    (cd "$1" && PYTHONPATH="$root" uv run python -m tmk.bake microkernel.txt --out microkernel.bin --stats bake_stats.json 2>&1 | tail -1)
    echo "$key" > "$1/bake.key"
  fi
}
bake build-out
bake build-out/lane
echo "[3/3] building the engine: sparse C++ core, then the circuit compiled from the weights"
gen=build-out/generic   # the engine without a circuit, only to hash the weights: the installed engine is replaced once, at the end
mkdir -p "$gen"; rm -f "$gen/tmk_circuit.h"
sh engine/build.sh "$gen"
hash=$("$gen/tmk_engine" build-out/microkernel.bin --circuit-hash)
if uv run python -m tmk.fuse build-out/microkernel.bin --hash "$hash" --out "$gen/tmk_circuit.h"; then
  mv "$gen/tmk_circuit.h" build-out/tmk_circuit.h   # not left in $gen: the engine there stays without a circuit
  sh engine/build.sh build-out
else
  rm -f build-out/tmk_circuit.h build-out/libtmk_cuda.so
  cp "$gen/tmk_engine" build-out/tmk_engine.new
  mv build-out/tmk_engine.new build-out/tmk_engine
  rm -f build-out/engine.key
  echo "  WARNING: these weights do not compile to a circuit; the engine falls back to the generic sparse path" >&2
fi
echo "done: build-out/microkernel.bin, build-out/tmk_engine"
