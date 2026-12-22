#!/bin/bash
# b5sweep.sh: one-factor sweep on top of the skipping-off base. Serial: every run needs the whole GPU.
S=$(dirname "$0"); B="reserve_extra_mb=1200;grow=512;tail_skip=-1;tail_depth=-1"
F="--mode default --no-relax --drafter @embedded"
one() { # tag, extra VX_S3, env, extra flags
	local t=$1 x=$2 e=$3; shift 3
	echo "##### $t"
	env $e VX_S3="$B$x" bash $S/b3run.sh "b5-$t" $F "$@" || echo "FAILED $t rc=$?"
}
one base    ""                  A=1
one ctx64k  ""                  A=1 --ctx 65536
one ws1600  ""                  A=1 --prefill-ws-mb 1600
one lend    ";ws_lend=1"        A=1
one cpu6    ";cpus=1-6"         VX_CPU_ISA=avx512vnni
one draft4  ""                  A=1 --draft 4
one base2   ""                  A=1
