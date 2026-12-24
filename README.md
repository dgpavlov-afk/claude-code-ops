# claude-code-ops

Hooks and small tools I use to run Claude Code and Codex on long tasks without watching every step. Python standard library only, plus one PowerShell wrapper.

| File | What it does |
|---|---|
| `hooks/permission_guard.py` | Answers permission prompts: allows routine work, leaves risky actions to a person, refuses financial sites and wording |
| `hooks/shared_memory.py` | Gives every project folder the same Claude Code auto-memory |
| `recovery/checkpoint.py` | Keeps work state on disk, so a new session or a compacted one continues from the right step |
| `codex.ps1` | Starts the newest installed Codex CLI on Windows, so Claude Code can hand work to it with `codex exec` |

## Recovery after a failure

An agent's context can be lost at any point: a crash, a closed window, a compaction. State therefore lives in files, and the disk has the last word.

- A *passport* (JSON) lists the units of work, their expected output files and the next step.
- `check-existing` runs before anything expensive. If the output is already there it exits with 10 and the agent must skip the step.
- `verify` compares the passport with the disk. Work recorded as done whose file is missing is reported (exit code 4).
- `checkpoint` records the finished stage and the next step.
- The `PreCompact` hook writes a checkpoint, and the `SessionStart` hook gives the new session the state and the next step.

It was written for video production, hence "scenes" and "episodes" in the format. Try it on the example:

```
export CHECKPOINT_HUB=recovery/example
python recovery/checkpoint.py status
python recovery/checkpoint.py check-existing recovery/example/production/passports/ep01.json S01
```

For the hooks, set `project_roots` in `production/config.json` to absolute paths. In any other folder the hooks stay silent.

## Permission guard

The guard is a `PermissionRequest` hook. It returns allow or deny, or prints nothing, and then Claude Code shows its usual prompt. If it cannot read its input, it prints nothing.

Know the limits before using it:

- It is a pattern filter, not a sandbox. Whatever the lists miss is **allowed**, so edit the lists for your own work.
- It runs only when Claude Code would have shown a prompt.
- Domains are matched as plain text anywhere in the tool input, so a file that only mentions a listed site is refused too.
- Some patterns are in Russian, because I work in both languages.

## Shared memory

Claude Code keeps auto-memory per working folder. `shared_memory.py` moves the existing facts into `~/.claude/memory` and replaces each project's memory folder with a link to it (a junction on Windows, a symlink elsewhere). It copies the old folder to `~/.claude/backups` first. If two projects have different files with the same name, both are kept.

`python hooks/shared_memory.py migrate-all` converts every existing project at once.

## Setup

Copy the parts you need from `settings.example.json` into `~/.claude/settings.json` and correct the paths.

## Tests

```
python tests/test_ops.py
```

14 offline tests, all in temporary folders. GitHub Actions runs them on Linux and Windows after every push. macOS has not been tried.
