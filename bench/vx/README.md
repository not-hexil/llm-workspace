# VoltaXceed test scripts

Copies of the scripts used for section 8 of `docs/benchmark.md`. They run from `~/Projects/VoltaXceed/build-sm120/run/`,
the only folder the sandbox can write to, so copy them there first.

- `vxsb.sh`: bwrap sandbox (no network, source and models read-only).
- `b3run.sh <tag> [vx serve flags]`: speed run on the Track A prompts (`b3.sh` + `b3client.py`). Needs `prompts.json` in the run folder.
- `qclient.py`, `qgrade.py`: the 20-task greedy quality screen.
- `gate.sh "<bench.py run args>"`: serves VoltaXceed over a unix socket and runs `bench.py` against it (`gateserve.sh`).
- `b5sweep.sh`, `b5b.sh`: the B5 settings runs (one setting at a time, then VRAM margins). They expect `b3run.sh` next to them. `b5sum.py <tags>` prints the comparison.
- `b5stress.py`: speed prompts, then long prompts, sampling and a dropped connection. Use it with `CLIENT=b5stress.py`.
