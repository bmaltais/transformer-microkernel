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
echo "[3/3] building the sparse multi-core C++ engine"
${CXX:-g++} -O3 -march=native -std=c++17 -pthread -Ivendor/transformer-vm/transformer_vm/attention \
  -o build-out/tmk_engine engine/tmk_engine.cpp
echo "done: build-out/microkernel.bin, build-out/tmk_engine"
