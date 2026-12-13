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
engine() { ${CXX:-g++} -O3 -march=native -std=c++17 -pthread -Wall -Wextra \
  -isystem vendor/transformer-vm/transformer_vm/attention -Ibuild-out "$@" engine/tmk_engine.cpp -ldl; }
engine -o build-out/tmk_engine.new
circuit=
hash=$(build-out/tmk_engine.new build-out/microkernel.bin --circuit-hash)
if uv run python -m tmk.fuse build-out/microkernel.bin --hash "$hash" --out build-out/tmk_circuit.h; then
  engine -DTMK_FUSED -o build-out/tmk_engine.new
  circuit=1
else
  echo "  WARNING: these weights do not compile to a circuit; the engine falls back to the generic sparse path" >&2
fi
mv build-out/tmk_engine.new build-out/tmk_engine
rm -f build-out/libtmk_cuda.so
if [ -n "$circuit" ] && command -v nvcc >/dev/null; then
  # optional GPU backend for batch sessions (engine --device cuda|auto); a failure here never fails the build
  nvcc -O3 -std=c++17 -arch=native -shared -Xcompiler -fPIC,-Wall,-Wextra -Ibuild-out -Iengine engine/tmk_cuda.cu -o build-out/libtmk_cuda.so \
    || echo "  WARNING: the CUDA backend was not built (libtmk_cuda.so); batch sessions run on the CPU" >&2
fi
echo "done: build-out/microkernel.bin, build-out/tmk_engine"
