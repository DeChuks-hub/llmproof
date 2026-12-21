#!/usr/bin/env bash
# mutmut runs this once for each bug it plants, with the tests that check the module (mutmut.yml).
#
# pytest's output goes to a file, not to mutmut's terminal. A process the tests start in a session of its own, as
# llmproof starts every run, is out of reach of any kill of pytest, and when a planted bug leaves one running it
# holds that terminal open: mutmut 2.4.5 then waits on it for good. It did, at bug 309 of 522 in sandbox.py, until
# the job's time ran out (run 50044407077). Each run also ends within 300 seconds, and whatever it left running is
# ended after it, found by a mark in its environment that every process it started inherits.
set -u
mark="MUTMUT_RUN=$$-$RANDOM"
log="$(mktemp)"
env "$mark" timeout --kill-after=10 300 python -m pytest -x -q -p no:randomly -o addopts= "$@" >"$log" 2>&1 </dev/null
code=$?
for environ in /proc/[0-9]*/environ; do
  if tr '\0' '\n' 2>/dev/null <"$environ" | grep -qxF "$mark"; then  # another user's process, or one gone: skipped
    pid="${environ#/proc/}"
    kill -KILL "${pid%/environ}" 2>/dev/null
  fi
done
tail -n 25 "$log"
rm -f "$log"
exit "$code"
