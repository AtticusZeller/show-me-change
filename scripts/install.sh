#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
bin=${HOME}/.local/bin
mkdir -p "$bin"
for command in show-me-change show-me-change-hub; do
  file=review.py
  if [[ "$command" == show-me-change-hub ]]; then file=hub.py; fi
  if [[ -e "$bin/$command" && ! "$bin/$command" -ef "$root/$file" ]]; then
    printf '已有其他命令占用 %s\n' "$bin/$command" >&2
    exit 1
  fi
  ln -sfn "$root/$file" "$bin/$command"
done
