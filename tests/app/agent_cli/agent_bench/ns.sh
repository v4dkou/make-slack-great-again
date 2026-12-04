#!/bin/sh
# Usage: ns.sh RUN_ROOT stack.py [args…]
# Runs one fixture stack (fake Slack + headless compositor + desktop) in a private user and
# network namespace: loopback only (no route to real Slack or to anything else), the operator's
# home hidden behind an empty tmpfs, the filesystem read-only except RUN_ROOT.
set -eu
bench=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$1; script=$2; shift 2
exec /usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 \
 /usr/bin/bwrap --unshare-user --unshare-net --uid 0 --gid 0 --cap-add CAP_NET_BIND_SERVICE \
 --ro-bind / / --proc /proc --dev /dev --tmpfs /home --tmpfs /tmp --tmpfs /run/user \
 --ro-bind "$bench/hosts" /etc/hosts --bind "$root" "$root" --chdir "$bench" -- \
 /usr/bin/python3 "$bench/$script" "$@"
