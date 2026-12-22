#!/bin/bash
# Inside the sandbox: b3.sh <gguf> <tag> [serve flags...]. Starts vx serve, runs the client, stops the server.
V=$HOME/Projects/VoltaXceed; R=$V/build-sm120/run; G="$1"; TAG="$2"; shift 2
# Wake the PCIe link first: an idle card sits at Gen1/2 and the planner then plans for a slow link.
# The probe result is cached and reused by serve, so repeat it until H2D reads at Gen5 speed.
for n in 1 2 3 4 5 6 7 8; do
	L=$("$V/build-sm120/vx" probe --remeasure 2>&1 | grep -o "link: H2D [0-9.]*" | head -1); echo "probe $n: $L"
	awk -v x="${L##* }" 'BEGIN{exit !(x>45)}' && break
done
"$V/build-sm120/vx" serve "$G" --host 127.0.0.1 --port 8092 --slots 1 --ctx 131072 --no-think --lang-guard off "$@" > "$R/b3-$TAG.log" 2>&1 &
SP=$!
for i in $(seq 900); do
	curl -sf http://127.0.0.1:8092/health >/dev/null 2>&1 && break
	kill -0 $SP 2>/dev/null || { echo "serve exited"; tail -30 "$R/b3-$TAG.log" | cut -c1-400; exit 1; }
	sleep 1
done
echo "== $TAG ready after ${i}s"
grep -iE "^  (link|GPU 0|engine|lossy on|MTP|expected)|drafter|dflash2|experts: VRAM" "$R/b3-$TAG.log" | cut -c1-330 | head -20
grep -q "link H2D [45][0-9]\." "$R/b3-$TAG.log" || { echo "ABORT: slow link at load, result not comparable"; kill $SP; wait $SP 2>/dev/null; exit 2; }
# WARM: the PLE table (shard 2) is read per token through the page cache; loading the experts can evict it.
P="$G"; P="${P/-00001-of-/-00002-of-}"; PF=$(readlink -f "$P"); M1=$(readlink -f "$G")
dd if="$M1" iflag=nocache count=0 status=none   # the experts are in pinned RAM now: release shard 1's page cache
cat "$PF" | tail -c 1 > /dev/null; free -m | sed -n 2p
echo "shard 1 in page cache: $(fincore -b -n -o RES "$M1")"
echo "PLE shard in page cache: $(fincore -b -n -o RES "$PF") of $(stat -c %s "$PF") bytes"
[ "$(fincore -b -n -o RES "$PF")" -gt 11000000000 ] || { echo "ABORT: PLE table is not in RAM"; kill $SP; wait $SP 2>/dev/null; exit 3; }
python3 "$R/${CLIENT:-b3client.py}" "$R/${PROMPTS:-prompts.json}" "$R/b3-$TAG.json"; rc=$?
nvidia-smi --query-gpu=memory.used,pcie.link.gen.current --format=csv,noheader
echo "PLE shard in page cache at end: $(fincore -b -n -o RES "$PF")"
kill $SP; wait $SP 2>/dev/null
exit $rc
