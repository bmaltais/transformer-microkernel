#!/usr/bin/env bash
# Build everything: kernel C -> wasm32 -> lowered program -> baked weights, plus the C++ engine.
# The kernel compile, the bake and the engines are skipped when nothing they are made from changed; `rm -rf build-out` builds everything again.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build-out
uv sync -q
echo "[1/3] compiling kernel/microkernel.c -> wasm32 -> lowered transformer-vm program (the base, and the lane kernel: the base plus builtins-lane.txt)"
uv run python scripts/kernel_build.py 2>&1 | grep -v INFO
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
echo "[3/3] building the engine: sparse C++ core, then the circuit compiled from the weights (the lane kernel's too: its own circuit, on the CPU only)"
gen=build-out/generic   # the engine without a circuit, only to hash the weights: the installed engine is replaced once, at the end
mkdir -p "$gen"; rm -f "$gen/tmk_circuit.h"
sh engine/build.sh "$gen"
engine() {   # engine DIR: DIR/microkernel.bin -> DIR/tmk_engine with its circuit (the generic engine when the weights do not compile to one)
  hash=$("$gen/tmk_engine" "$1/microkernel.bin" --circuit-hash)
  fkey=$({ echo "$hash"; cat tmk/fuse.py tmk/splice.py; } | sha256sum)   # the circuit is made from the weights (their hash) and these two files
  if [ -f "$1/tmk_circuit.h" ] && [ "$(cat "$1/fuse.key" 2>/dev/null)" = "$fkey" ]; then
    sh engine/build.sh "$1"   # the circuit is the one of the last build
  elif uv run python -m tmk.fuse "$1/microkernel.bin" --hash "$hash" --out "$gen/tmk_circuit.h"; then
    mv "$gen/tmk_circuit.h" "$1/tmk_circuit.h"   # not left in $gen: the engine there stays without a circuit
    echo "$fkey" > "$1/fuse.key"
    sh engine/build.sh "$1"
  else
    rm -f "$1/tmk_circuit.h" "$1/libtmk_cuda.so" "$1/fuse.key"
    cp "$gen/tmk_engine" "$1/tmk_engine.new"
    mv "$1/tmk_engine.new" "$1/tmk_engine"
    rm -f "$1/engine.key"
    echo "  WARNING: these weights do not compile to a circuit; the engine falls back to the generic sparse path" >&2
  fi
}
engine build-out
TMK_NO_CUDA=1 engine build-out/lane
echo "done: build-out/microkernel.bin, build-out/tmk_engine"
