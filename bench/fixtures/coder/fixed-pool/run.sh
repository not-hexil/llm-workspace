#!/usr/bin/env bash
# Build and run every tests/*.cpp with ASan+UBSan (and TSan when TSAN=1). Exit 0 = pass.
set -euo pipefail
CXX="${CXX:-g++} -std=c++20 -O1 -g -Wall -Wextra -fno-omit-frame-pointer -I. -Itests"
mkdir -p build
for t in tests/*.cpp; do
  n=$(basename "$t" .cpp)
  echo "== $n (asan+ubsan)"
  $CXX -fsanitize=address,undefined -fno-sanitize-recover=all $t ${EXTRA_SRC:-} -o build/$n.asan -lpthread
  ASAN_OPTIONS=detect_leaks=1 timeout 120 ./build/$n.asan
  if [ "${TSAN:-0}" = 1 ]; then
    echo "== $n (tsan)"
    $CXX -fsanitize=thread $t ${EXTRA_SRC:-} -o build/$n.tsan -lpthread
    TSAN_OPTIONS=halt_on_error=1 timeout 300 ./build/$n.tsan
  fi
done
echo PASS
