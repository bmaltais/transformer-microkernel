#!/bin/sh
# Compile the engine from the weights' circuit, on this machine or on an offload peer (tmk/offload.py runs the same script there).
#   sh engine/build.sh OUT [HULL_DIR]     OUT gets tmk_engine and, with nvcc, libtmk_cuda.so; OUT/tmk_circuit.h is used when it exists
# HULL_DIR holds hull2d_cht.h (default: the vendored copy). CXX, NVCC and TMK_MARCH (default native) override the tools; TMK_NO_CUDA=1 builds no GPU backend.
# A build from the same sources, circuit, tools and machine as the last one in OUT is skipped (OUT/engine.key; delete it to build anyway).
# Linux, macOS (clang++; arm64 spells it -mcpu=native) and Windows (MSYS2 or Git bash with MinGW-w64 g++: tmk_engine.exe, runtime linked in).
set -eu
src=$(cd "$(dirname "$0")" && pwd)
out=$1
hull=${2:-$src/../vendor/transformer-vm/transformer_vm/attention}
fused=
[ -f "$out/tmk_circuit.h" ] && fused=-DTMK_FUSED
cxx=${CXX:-g++}   # unquoted below: it may be "ccache g++" or carry flags
exe='' ldl='' link=''
case $(uname -s) in
  MINGW*|MSYS*|CYGWIN*) exe=.exe link="-static -Wl,--stack,8388608" ;;   # one self-contained exe; a thread gets the 8 MiB stack Linux gives
  Linux) ldl=-ldl ;;
esac
march=${TMK_MARCH:-native}
for flag in "-march=$march" "-mcpu=$march"; do   # Apple clang on arm64 only knows -mcpu=native
  if echo 'int main() { return 0; }' | $cxx -x c++ "$flag" -fsyntax-only - 2>/dev/null; then arch=$flag; break; fi
done
nvcc=
if [ -n "$fused" ] && [ -z "$exe" ]; then   # no CUDA backend on Windows
  # shellcheck disable=SC2012
  nvcc=${NVCC:-$(command -v nvcc || ls /opt/cuda/bin/nvcc /usr/local/cuda/bin/nvcc 2>/dev/null | head -n 1 || true)}
fi
[ -z "${TMK_NO_CUDA:-}" ] || nvcc=   # TMK_NO_CUDA=1: no GPU backend (the lane kernel runs on the CPU)
if [ -n "$nvcc" ] && [ -n "${NVCC_CCBIN:-}" ] && ! command -v "$NVCC_CCBIN" >/dev/null; then
  echo "  NVCC_CCBIN is $NVCC_CCBIN, which is not there: nvcc uses its default compiler" >&2
  unset NVCC_CCBIN
fi
sha() { if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi 2>/dev/null; }
# shellcheck disable=SC2086
key=$({
  cat "$src"/*.* "$hull/hull2d_cht.h"
  if [ -n "$fused" ]; then cat "$out/tmk_circuit.h"; fi
  echo "$cxx ${arch:-} $nvcc ${NVCC_CCBIN:-}"
  uname -nm
  $cxx --version
  $cxx ${arch:-} -Q --help=target 2>/dev/null || true     # what "native" means here (g++ only)
  if [ -n "$nvcc" ]; then "$nvcc" --version; cat /proc/driver/nvidia/gpus/*/information 2>/dev/null | grep Model || true; fi
} | sha) || key=
if [ -n "$key" ] && [ -x "$out/tmk_engine$exe" ] && { [ -z "$nvcc" ] || [ -f "$out/libtmk_cuda.so" ]; } && [ "$(cat "$out/engine.key" 2>/dev/null)" = "$key" ]; then
  echo "  engine unchanged: $out/tmk_engine$exe"
  exit 0
fi
rm -f "$out/engine.key"
# shellcheck disable=SC2086
$cxx -O3 ${arch:-} -std=c++17 -pthread -Wall -Wextra $fused -isystem "$hull" -I"$out" \
  -o "$out/tmk_engine.new$exe" "$src/tmk_engine.cpp" $link $ldl
mv "$out/tmk_engine.new$exe" "$out/tmk_engine$exe"
rm -f "$out/libtmk_cuda.so"
if [ -n "$nvcc" ]; then   # optional GPU backend for batch sessions (--device cuda|auto); a failure here never fails the build
  "$nvcc" -O3 -std=c++17 -arch=native -shared -Xcompiler -fPIC,-Wall,-Wextra -I"$out" -I"$src" "$src/tmk_cuda.cu" -o "$out/libtmk_cuda.so" \
    || echo "  WARNING: the CUDA backend was not built (libtmk_cuda.so); batch sessions run on the CPU" >&2
fi
if [ -n "$key" ]; then echo "$key" >"$out/engine.key"; fi
