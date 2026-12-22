#!/usr/bin/env bash
set -u
die() { echo "usage: prune.sh [--dry-run] DIR KEEP" >&2; exit 2; }
dry=0; [[ ${1-} == --dry-run ]] && { dry=1; shift; }
[[ $# -eq 2 && $2 =~ ^[0-9]+$ && -d $1 ]] || die
dir=$1; keep=$((10#$2)); [[ $dir == -* ]] && p=./$dir || p=$dir
shopt -s nullglob dotglob
declare -A seen; files=("$p"/*)
for d in $(for f in "${files[@]}"; do b=${f##*/}; [[ $b =~ -([0-9]{8})\.tar\.gz$ ]] && echo "${BASH_REMATCH[1]}"; done | sort -ru); do
  for f in "${files[@]}"; do
    b=${f##*/}; [[ $b == ?*-"$d".tar.gz && -f $f && ! -L $f ]] || continue
    n=x${b%-"$d".tar.gz}; c=${seen["$n"]-0}; seen["$n"]=$((c + 1))
    ((c < keep)) && continue
    if ((dry)); then printf '%s\0' "$dir/$b"; else rm -f -- "$f"; fi
  done
done
exit 0
