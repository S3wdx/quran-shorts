#!/usr/bin/env bash
# Commit only the adhkar files given as arguments, so the Quran bot's own state is never touched.
set -e
git config user.name "quran-shorts-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -- "$@"
if git diff --cached --quiet; then echo "nothing changed"; exit 0; fi
git commit -q -m "Update adhkar files [skip ci]"
for i in 1 2 3 4 5; do
  if git push -q origin HEAD:main; then exit 0; fi
  sleep $((i * 3)); git pull -q --rebase --autostash origin main
done
exit 1
