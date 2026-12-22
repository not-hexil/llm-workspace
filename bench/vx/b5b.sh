#!/bin/bash
S=$(dirname "$0"); export CLIENT=b5stress.py
one() { echo "##### $1"; VX_S3="tail_skip=-1;tail_depth=-1;$2" bash $S/b3run.sh "b5-$1" --mode default --no-relax --drafter @embedded --ctx 65536 || echo "FAILED $1 rc=$?"; }
one c64-r1200g512 "reserve_extra_mb=1200;grow=512"
one c64-r1200g256 "reserve_extra_mb=1200;grow=256"
one c64-r600g256  "reserve_extra_mb=600;grow=256"
