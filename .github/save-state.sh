#!/usr/bin/env bash
# Commit state/state.json back to the repository so the next run knows what is waiting and what was used.
set -e
git config user.name "quran-shorts-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add state/state.json
if git diff --cached --quiet; then echo "state unchanged"; exit 0; fi
git commit -q -m "Update bot state [skip ci]"
for i in 1 2 3 4; do
  if git push -q; then exit 0; fi
  sleep $((i * 3)); git pull -q --rebase
done
exit 1
