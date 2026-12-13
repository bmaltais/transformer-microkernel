#!/bin/sh
# Compile the engine from the weights' circuit, on this machine or on an offload peer (tmk/offload.py runs the same script there).
#   sh engine/build.sh OUT [HULL_DIR]     OUT gets tmk_engine and, with nvcc, libtmk_cuda.so; OUT/tmk_circuit.h is used when it exists
# HULL_DIR holds hull2d_cht.h (default: the vendored copy). CXX, NVCC and TMK_MARCH (default native) override the tools.
set -eu
src=$(cd "$(dirname "$0")" && pwd)
out=$1
hull=${2:-$src/../vendor/transformer-vm/transformer_vm/attention}
fused=
[ -f "$out/tmk_circuit.h" ] && fused=-DTMK_FUSED
# shellcheck disable=SC2086
${CXX:-g++} -O3 -march="${TMK_MARCH:-native}" -std=c++17 -pthread -Wall -Wextra $fused -isystem "$hull" -I"$out" \
  -o "$out/tmk_engine.new" "$src/tmk_engine.cpp" -ldl
mv "$out/tmk_engine.new" "$out/tmk_engine"
rm -f "$out/libtmk_cuda.so"
[ -n "$fused" ] || exit 0
nvcc=${NVCC:-$(command -v nvcc || ls /opt/cuda/bin/nvcc /usr/local/cuda/bin/nvcc 2>/dev/null | head -n 1 || true)}
if [ -n "$nvcc" ]; then   # optional GPU backend for batch sessions (--device cuda|auto); a failure here never fails the build
  "$nvcc" -O3 -std=c++17 -arch=native -shared -Xcompiler -fPIC,-Wall,-Wextra -I"$out" -I"$src" "$src/tmk_cuda.cu" -o "$out/libtmk_cuda.so" \
    || echo "  WARNING: the CUDA backend was not built (libtmk_cuda.so); batch sessions run on the CPU" >&2
fi
