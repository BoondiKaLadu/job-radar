#!/usr/bin/env bash
# GitHub Actions: bring back the previous run's state (and published site data) from the data branch.
#
# "No data branch yet" (git exit code 2) is a normal first run. Any other failure stops the job on purpose: scanning
# from an empty state would overwrite the whole history (job boards, seen jobs, sent alerts) at the publish step.
# Needs GH_TOKEN and GITHUB_REPOSITORY. The token goes in a one-off header, never into .git/config.
set -uo pipefail
url="https://github.com/${GITHUB_REPOSITORY}.git"
auth="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
g() { git -c "http.https://github.com/.extraheader=$auth" "$@"; }

got=""
for try in 1 2 3 4 5; do
  g ls-remote --exit-code --heads "$url" data >/dev/null 2>&1; rc=$?
  if [ "$rc" -eq 2 ]; then echo "no data branch yet: first run, starting fresh"; exit 0; fi
  if [ "$rc" -eq 0 ] && g fetch -q --depth 1 "$url" data; then got=1; break; fi
  echo "data branch not reachable (try $try, git exit $rc)"; sleep $((try * 10))
done
if [ -z "$got" ]; then echo "::error::cannot read the data branch; not scanning, so its history is not overwritten"; exit 1; fi

git checkout -q FETCH_HEAD -- _state || { echo "::error::the data branch has no _state folder"; exit 1; }
git checkout -q FETCH_HEAD -- site/data 2>/dev/null || true
rm -f _state/companies.json   # the committed seed list, never part of the state
cp -r _state/. data/
echo "restored:" _state/*
