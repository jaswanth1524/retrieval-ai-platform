#!/usr/bin/env bash
# Prints "true" when this push to main only merges a pull request whose own CI run passed
# on the very same files: running the same tests on the same tree again tells nothing new.
# Anything unexpected prints "false" (run everything). Needs the full history, GH_TOKEN,
# GITHUB_REPOSITORY and BEFORE (the commit main was at).
set -uo pipefail

no() {
  echo "Running everything: $1" >&2
  echo false
  exit 0
}

read -r -a parents <<< "$(git rev-list --parents -n 1 HEAD)" || no "no history"
[ "${#parents[@]}" -eq 3 ] || no "not a merge of one branch"
base=${parents[1]}
head=${parents[2]}
[ "$base" = "${BEFORE:-}" ] || no "the push holds more than this merge"
# The branch already held main's last commit, so its run tested this merge and not an
# older main; and the merge changed nothing on top.
git merge-base --is-ancestor "$base" "$head" || no "main moved after the branch was tested"
[ "$(git rev-parse 'HEAD^{tree}')" = "$(git rev-parse "$head^{tree}")" ] || no "the trees differ"

bases=$(gh api "repos/$GITHUB_REPOSITORY/commits/$(git rev-parse HEAD)/pulls" \
  --jq '[.[].base.ref] | unique | join(",")') || no "the pull request can't be read"
[ "$bases" = main ] || no "no pull request into main"
# The newest run counts: one that failed after an earlier pass isn't a pass.
conclusion=$(gh api \
  "repos/$GITHUB_REPOSITORY/actions/workflows/ci.yml/runs?head_sha=$head&event=pull_request&per_page=1" \
  --jq '.workflow_runs[0].conclusion // "none"') || no "the pull request's run can't be read"
[ "$conclusion" = success ] || no "the pull request's run: $conclusion"

echo "Same files as $head, whose pull request run passed." >&2
echo true
