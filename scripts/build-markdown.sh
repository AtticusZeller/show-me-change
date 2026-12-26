#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
cd "$work"
version=15.0.3
archive="markdown-it-$version.tgz"
npm pack --ignore-scripts --silent "https://registry.npmjs.org/markdown-it/-/$archive"
printf '%s  %s\n' f80cfb3a3cf78911aef0a60cbc9eb1561bebc4fdde13ebc4b495fbe4ec3cf17069710355ff49465f96729c82017ed444a380c2da3b2f78030369e96d9a6f10bd "$archive" | sha512sum --check
{
  printf '/*! markdown-it %s\n' "$version"
  tar -xOf "$archive" package/LICENSE
  printf '\n*/\n'
  tar -xOf "$archive" package/dist/browser/markdown-it.esm.min.mjs | sed '/^\/\/# sourceMappingURL=/d' | sed '${/^$/d;}'
} > "$root/assets/markdown-it.js"
