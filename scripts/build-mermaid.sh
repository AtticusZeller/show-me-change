#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
cd "$work"
version=11.17.2
archive="mermaid-$version.tgz"
npm pack --ignore-scripts --silent "https://registry.npmjs.org/mermaid/-/$archive"
printf '%s  %s\n' 57a2b70bc101744b0f1595d228c25eea9a50384371b87011afd1af1d7e21878ee501b84c443f6a7f8a042bb2e869143150b31af34feab798073bbdda0a578106 "$archive" | sha512sum --check
{
  printf '/*! Mermaid %s\n' "$version"
  tar -xOf "$archive" package/LICENSE
  printf '\n*/\n'
  tar -xOf "$archive" package/dist/mermaid.min.js
} > "$root/assets/mermaid.js"
