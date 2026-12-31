# Jobs: the whole farm on one project

The gateway hands separate requests to separate boards. `anyjetson job` is the
layer above it: you give it one project, it splits the work across the farm and
puts the results together.

Run it on the head with `sudo anyjetson job ...`, or from any machine that can
reach the farm:

```bash
python3 cluster/jobs.py --url http://HEAD:8900 --key FARM_KEY map ...
```

It is one Python file with no dependencies.

## `job map`: one prompt, many inputs

```bash
sudo anyjetson job map \
  --prompt-file summarise.txt \
  --inputs ./reports \
  --out ./summaries \
  --reduce-prompt-file combine.txt
```

- `--inputs` is a folder (one input per file) or a `.jsonl` file of
  `{"id": ..., "text": ...}` lines.
- In the prompt file, `{input}` is replaced by the input text and `{name}` by
  its name.
- Each result is written to `--out` as `<name>.out.md`.
- As many requests run at once as the farm has free boards.
- **It resumes.** Inputs that already have a result are skipped, so a stopped
  job can simply be run again.
- With `--reduce-prompt-file`, the results are combined into `_combined.md`.
  `{outputs}` is replaced by the results. Large sets are combined in rounds so
  no request outgrows a board's context.

## `job edit`: many boards editing one repository

This is the mode built to avoid edit conflicts. You describe the work as tasks,
and each task names the files it may change:

```json
{
  "test": "python3 -m pytest -q",
  "assemble": [
    {"target": "CHANGELOG.md", "fragments": "changes/*.md", "header": "# Changes\n\n"}
  ],
  "tasks": [
    {"id": "parser", "instruction": "Add parse_date(text) to dates.py ...",
     "files": ["dates.py"], "read": ["README.md"]},
    {"id": "cli", "instruction": "Add a --date flag to cli.py that calls parse_date ...",
     "files": ["cli.py"], "read": ["dates.py"]},
    {"id": "note", "instruction": "Write a one-line changelog entry for the date flag.",
     "files": ["changes/date-flag.md"]}
  ]
}
```

```bash
sudo anyjetson job edit --repo ./myproject --tasks job.json
```

The work lands on a new branch, `anyjetson/job-<time>`, one commit per task.
Your own branch is not touched. Review the branch and merge it yourself.

### How conflicts are avoided

1. **Claims.** `files` is the task's claim. Two tasks that claim the same file
   never run at the same time; one waits for the other. Tasks that share no
   files run in parallel.
2. **Patches, one writer.** A board never writes to the repository. It gets
   the current text of its files and replies with edits. The coordinator is the
   only writer and applies edits one task at a time.
3. **Stale work is redone, not merged.** `read` lists files a task needs to see
   but may not change. If one of them changed while the task was working, its
   reply is discarded and the task runs again on the new text. On your own
   hardware a rerun costs seconds.
4. **Shared files are assembled.** Files everyone would want to touch (a
   changelog, an index, a list of routes) go under `assemble`. Each task writes
   its own fragment and the coordinator builds the shared file at the end.
   A task that claims an assembled file is refused.
5. **Edits are matched by content.** Each edit says "replace this exact text
   with that". It still applies after other lines in the file have moved, and
   it is refused if the text is missing or appears more than once.
6. **A test gate.** With `test`, the command runs after each task's edits. If
   it fails, the edits are undone and the task is retried with the failure
   output in front of it.

A task that still fails after three attempts (`--attempts`) is reported and
left out. The other tasks are unaffected, and the command exits non-zero.

### Writing good tasks

- **Fix the shared names first.** Put exact function names, arguments and file
  names in the instructions. Two boards cannot talk to each other, so anything
  they must agree on has to be written down before they start.
- **Keep tasks small.** One or two files each. Small tasks finish fast, collide
  rarely, and are cheap to redo.
- **Claim narrowly.** Every extra file in `files` is a file no other task can
  work on at the same time.
- **Use `read` for dependencies.** It is what triggers a rerun when the thing
  you depend on changes underneath you.

`anyjetson job plan --repo . --goal "..."` asks the model to draft a job file.
Treat it as a draft: read it before running it.

### What this does not solve

- **Logic conflicts.** Two tasks can each be correct alone and wrong together:
  one renames a function the other now calls. Claims and reruns cannot see
  that. Only the test gate can, so a job without `test` has no protection
  against it.
- **The test gate is serial.** Tests run once per task, on the coordinator. A
  slow test suite becomes the bottleneck, however many boards you have.
- **Model quality.** A small model follows the edit format less reliably and
  writes weaker code. Rejected replies are retried, which costs time.
- **Reruns have a limit.** A task is rerun for stale reads at most twice, then
  its reply is applied anyway, so a task that reads a file everyone keeps
  changing can land slightly behind.
