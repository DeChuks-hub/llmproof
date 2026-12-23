# The false-alarm corpus

Every false alarm llmproof has raised, kept as a small project it must now get right. Each folder holds:

- `base/`: the files at the commit before the change;
- `new/`: the files the change wrote;
- `case.json`: where the false alarm was found (`found`), what it was (`alarm`), any settings the case
  needs (`options`), and the only findings llmproof may report (`only`, as `[kind, function]` pairs; usually
  none).

`tests/test_false_alarms.py` runs llmproof on every case, with the command line's own settings, on every CI
run. A case whose change is to JavaScript or TypeScript runs in Node, and without Node 22.18 or later it is
skipped. When llmproof raises a new false alarm, it gets a folder here first, and the fix comes after.
