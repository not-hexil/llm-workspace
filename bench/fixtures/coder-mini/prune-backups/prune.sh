#!/usr/bin/env bash
# usage: prune.sh [--dry-run] DIR KEEP
#
# DIR holds backups named <name>-YYYYMMDD.tar.gz. For each <name>, keep the KEEP newest by the date in the file
# name (not mtime) and delete the older ones.
#  - <name> is any non-empty string: it may contain spaces, dashes, glob characters, quotes or newlines.
#  - Only regular files directly in DIR count. Subdirectories, symlinks and other file names are never touched.
#  - --dry-run deletes nothing and prints what would be deleted, each path as DIR/<file> followed by a NUL byte.
#    A normal run prints nothing on stdout.
#  - DIR may start with a dash. KEEP is a non-negative decimal integer (08 is eight).
#  - Wrong usage, a bad KEEP or a DIR that is not a directory: message on stderr, exit 2, nothing deleted.
echo "not implemented" >&2; exit 1
