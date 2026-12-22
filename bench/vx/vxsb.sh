#!/usr/bin/env bash
# Run a VoltaXceed binary in the sandbox: no network, source + models read-only, GPU devices passed,
# writable: build-sm120/run only. Usage: vxsb.sh <vx args...>
V=$HOME/Projects/VoltaXceed; MD=$HOME/Projects/llm-workspace/models; R=$V/build-sm120/run
mkdir -p "$R"
exec bwrap --ro-bind / / --dev-bind /dev /dev --proc /proc --tmpfs /tmp --tmpfs /run --tmpfs "$HOME" \
	--ro-bind "$V" "$V" --bind "$R" "$R" --ro-bind "$MD" "$MD" \
	--unshare-all --die-with-parent --new-session --chdir "$R" \
	--setenv VX_ASSETS_DIR "$V/assets" -- ${VXSB_CMD:-"$V/build-sm120/vx"} "$@"
