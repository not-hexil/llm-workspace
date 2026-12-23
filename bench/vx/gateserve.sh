#!/bin/bash
# Inside the sandbox: gateserve.sh <gguf>. Serves VoltaXceed default mode + MTP, thinking on, live Qwen4
# sampling, and exposes it only as the unix socket run/vx.sock. Ends when run/stop appears.
V=$HOME/Projects/VoltaXceed; R=$V/build-sm120/run; rm -f "$R/stop" "$R/vx.sock" "$R/ready"
for n in 1 2 3 4 5 6 7 8; do
	L=$("$V/build-sm120/vx" probe --remeasure 2>&1 | grep -o "link: H2D [0-9.]*" | head -1); echo "probe $n: $L"
	awk -v x="${L##* }" 'BEGIN{exit !(x>45)}' && break
done
"$V/build-sm120/vx" serve "$1" --host 127.0.0.1 --port 8092 --slots 1 --ctx "${CTX:-131072}" --lang-guard off --mode default --no-relax \
	--drafter @embedded --temperature 1.0 --top-p 0.95 --top-k 20 --min-p 0 > "$R/gate-serve.log" 2>&1 &
SP=$!
until curl -sf http://127.0.0.1:8092/health >/dev/null 2>&1; do kill -0 $SP 2>/dev/null || { tail -5 "$R/gate-serve.log" | cut -c1-300; exit 1; }; sleep 1; done
grep -q "link H2D [45][0-9]\." "$R/gate-serve.log" || { echo "ABORT: slow link"; kill $SP; exit 2; }
socat UNIX-LISTEN:"$R/vx.sock",fork,mode=600 TCP:127.0.0.1:8092 & 
# WARM: the PLE table (shard 2) is read per token through the page cache; loading the experts can evict it.
P="$1"; P="${P/-00001-of-/-00002-of-}"; PF=$(readlink -f "$P"); M1=$(readlink -f "$1")
dd if="$M1" iflag=nocache count=0 status=none   # the experts are in pinned RAM now: release shard 1's page cache
cat "$PF" | tail -c 1 > /dev/null; free -m | sed -n 2p
echo "shard 1 in page cache: $(fincore -b -n -o RES "$M1")"
echo "PLE shard in page cache: $(fincore -b -n -o RES "$PF") of $(stat -c %s "$PF") bytes"
[ "$(fincore -b -n -o RES "$PF")" -gt 11000000000 ] || { echo "ABORT: PLE table is not in RAM"; kill $SP; wait $SP 2>/dev/null; exit 3; }
touch "$R/ready"; echo ready
while [ ! -e "$R/stop" ] && kill -0 $SP 2>/dev/null; do sleep 1; done
curl -s http://127.0.0.1:8092/metrics > "$R/gate-metrics.txt"; kill $SP; wait $SP 2>/dev/null; rm -f "$R/stop" "$R/vx.sock" "$R/ready"
