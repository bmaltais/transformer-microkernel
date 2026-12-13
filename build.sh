#!/usr/bin/env bash
# Build everything: kernel C -> wasm32 -> lowered program -> baked weights, plus the C++ engine.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p build-out
uv sync -q
echo "[1/3] compiling kernel/microkernel.c -> wasm32 -> lowered transformer-vm program"
uv run python -c "from tmk.kernel import compile_kernel; n, ib = compile_kernel(); print(f'  {n} lowered WASM instructions, input_base={ib}')" 2>&1 | grep -v INFO
echo "[2/3] baking the program into transformer weights (First Futamura Projection)"
(cd build-out && PYTHONPATH=.. uv run python -m tmk.bake microkernel.txt --out microkernel.bin --stats bake_stats.json 2>&1 | tail -1)
echo "[3/3] building the engine: sparse C++ core, then the circuit compiled from the weights"
gen=build-out/generic   # the engine without a circuit, only to hash the weights: the installed engine is replaced once, at the end
rm -rf "$gen"; mkdir "$gen"
sh engine/build.sh "$gen"
hash=$("$gen/tmk_engine" build-out/microkernel.bin --circuit-hash)
if uv run python -m tmk.fuse build-out/microkernel.bin --hash "$hash" --out "$gen/tmk_circuit.h"; then
  mv "$gen/tmk_circuit.h" build-out/tmk_circuit.h
  sh engine/build.sh build-out
else
  rm -f build-out/tmk_circuit.h build-out/libtmk_cuda.so
  mv "$gen/tmk_engine" build-out/tmk_engine
  echo "  WARNING: these weights do not compile to a circuit; the engine falls back to the generic sparse path" >&2
fi
rm -rf "$gen"
echo "done: build-out/microkernel.bin, build-out/tmk_engine"
