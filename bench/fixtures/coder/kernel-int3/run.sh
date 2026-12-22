#!/usr/bin/env bash
# Build, boot in QEMU, and check the serial output. Exit 0 = pass.
set -uo pipefail
cargo build --release --offline -q 2>&1 || { echo "BUILD FAILED"; exit 1; }
ELF=target/x86_64-unknown-none/release/kernel
objcopy -I elf64-x86-64 -O elf32-i386 "$ELF" kernel32.elf || exit 1
ACCEL=tcg; [ -w /dev/kvm ] && ACCEL=kvm
timeout 30 qemu-system-x86_64 -accel $ACCEL -m 128M -kernel kernel32.elf -serial file:serial.log \
  -display none -no-reboot -nic none -monitor none -no-user-config \
  -device isa-debug-exit,iobase=0xf4,iosize=0x04
rc=$?
echo "--- serial (qemu exit $rc) ---"; cat serial.log 2>/dev/null; echo "---"
[ "$rc" -eq 33 ] || { echo "FAIL: expected isa-debug-exit status 33 (code 0x10), got $rc"; exit 1; }
objdump -d "$ELF" > disasm.txt
mapfile -t lines < <(tr -d '\r' < serial.log)
[ "${lines[0]-}" = "BOOT OK" ] || { echo "FAIL: line 1 should be 'BOOT OK'"; exit 1; }
for i in 1 2; do
  [[ "${lines[$i]-}" =~ ^INT3\ \#$i\ rip=0x([0-9a-f]+)$ ]] || { echo "FAIL: line $((i+1)) should be 'INT3 #$i rip=0x<hex>'"; exit 1; }
  rip=$((16#${BASH_REMATCH[1]}))
  addr=$(printf '%x' $((rip - 1)))
  grep -qE "^ +$addr:\s+cc\s+int3" disasm.txt || { echo "FAIL: rip 0x${BASH_REMATCH[1]} is not right after an int3"; exit 1; }
done
[ "${lines[3]-}" = "REGS OK" ] || { echo "FAIL: caller-saved registers not preserved (line 4: '${lines[3]-}')"; exit 1; }
[ "${lines[4]-}" = "RESUMED" ] || { echo "FAIL: line 5 should be 'RESUMED'"; exit 1; }
echo PASS
