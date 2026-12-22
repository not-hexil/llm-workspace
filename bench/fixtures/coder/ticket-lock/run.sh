#!/usr/bin/env bash
# Build and run every tests/*.c against $SRC with ASan+UBSan (and TSan when TSAN=1). Exit 0 = pass.
set -euo pipefail
CC="${CC:-gcc} -std=c17 -O1 -g -Wall -Wextra -fno-omit-frame-pointer -I. -Itests"
mkdir -p build
for t in tests/*.c; do
  n=$(basename "$t" .c)
  echo "== $n (asan+ubsan)"
  $CC -fsanitize=address,undefined -fno-sanitize-recover=all $t $SRC -o build/$n.asan -lpthread
  timeout 120 ./build/$n.asan
  if [ "${TSAN:-0}" = 1 ]; then
    echo "== $n (tsan)"
    $CC -fsanitize=thread $t $SRC -o build/$n.tsan -lpthread
    TSAN_OPTIONS=halt_on_error=1 timeout 300 ./build/$n.tsan
  fi
done
echo PASS
