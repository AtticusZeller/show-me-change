#!/usr/bin/env bash
set -euo pipefail

skill=$(cd "$(dirname "$0")/.." && pwd)
repo=${1:?Pass the path to a backnotprop/plannotator checkout with v0.29.54}
ref=a89feee6f4041d7ec2cc3b4cd470d71f163b04d0
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
for module in packages/ui/utils/{commentSubmitKey,diffFileTree}; do
  for suffix in .ts .test.ts; do
    git -C "$repo" show "$ref:$module$suffix" >"$work/${module##*/}$suffix"
  done
done
git -C "$repo" show "$ref:LICENSE-MIT" >"$work/LICENSE-MIT"
cd "$work"
npm pack --ignore-scripts --silent diff@8.0.4
printf '%s  %s\n' 0cf8b41668e2494e44bd0574fbe1850ce27d012414545879903f8ecce9d8762ee7dd6a66f6159619f07f3b66e57c770c5532f95a44174a74622bd99a921adc9f diff-8.0.4.tgz | sha512sum --check
tar -xf diff-8.0.4.tgz
bun test ./*.test.ts
cat >tools.ts <<'TS'
import Diff from './package/libesm/diff/base'
export { buildDiffFileTree, getVisualFileOrder } from './diffFileTree'
export { isCommentSubmitKey } from './commentSubmitKey'
const extendedWordChars = "a-zA-Z0-9_\\u{AD}\\u{C0}-\\u{D6}\\u{D8}-\\u{F6}\\u{F8}-\\u{2C6}\\u{2C8}-\\u{2D7}\\u{2DE}-\\u{2FF}\\u{1E00}-\\u{1EFF}"
class WordsWithSpaceDiff extends Diff {
  tokenize(value: string) {
    const regex = new RegExp(`(\\r?\\n)|[${extendedWordChars}]+|[^\\S\\n\\r]+|[^${extendedWordChars}]`, 'ug')
    return value.match(regex) || []
  }
}
const wordsWithSpaceDiff = new WordsWithSpaceDiff()
export function diffWordsWithSpace(oldStr: string, newStr: string, options?: Record<string, unknown>) {
  return wordsWithSpaceDiff.diff(oldStr, newStr, options)
}
TS
bun build tools.ts --target=browser --format=esm --outfile=tools.js
{
  printf '/*! Plannotator v0.29.54 https://github.com/backnotprop/plannotator/tree/%s\n' "$ref"
  cat LICENSE-MIT
  printf '\njsdiff 8.0.4 https://github.com/kpdecker/jsdiff\n'
  cat package/LICENSE
  printf '\n*/\n'
  cat tools.js
} >"$skill/assets/review-tools.js"
