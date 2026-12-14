#!/usr/bin/env bash
# Build everything: kernel C -> wasm32 -> lowered program -> baked weights, plus the C++ engine.
# The bake and the engines are skipped when nothing they are made from changed; `rm -rf build-out` builds everything again.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build-out
uv sync -q
echo "[1/3] compiling kernel/microkernel.c -> wasm32 -> lowered transformer-vm program"
uv run python -c "from tmk.kernel import compile_kernel; n, ib = compile_kernel(); print(f'  {n} lowered WASM instructions, input_base={ib}')" 2>&1 | grep -v INFO
echo "[2/3] baking the program into transformer weights (First Futamura Projection)"
key=$({ cat build-out/microkernel.txt tmk/bake.py tmk/splice.py tmk/link.py uv.lock; find vendor/transformer-vm -name '*.py' | LC_ALL=C sort | xargs cat; } | sha256sum)
if [ -f build-out/microkernel.bin ] && [ -f build-out/allocation.yaml ] && [ "$(cat build-out/bake.key 2>/dev/null)" = "$key" ]; then
  echo "  weights unchanged: build-out/microkernel.bin"
else
  rm -f build-out/bake.key
  (cd build-out && PYTHONPATH=.. uv run python -m tmk.bake microkernel.txt --out microkernel.bin --stats bake_stats.json 2>&1 | tail -1)
  echo "$key" > build-out/bake.key
fi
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
