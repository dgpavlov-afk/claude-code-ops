"""One shared auto-memory for every Claude Code session, whatever the folder.

Claude Code keeps auto-memory per working folder (~/.claude/projects/<folder>/memory).
Sessions in new scratch folders started with empty memory, so facts had to be repeated.
This script points every project's memory folder (a junction on Windows, a symlink elsewhere) at one global
folder, ~/.claude/memory, after moving any facts already there into it.

  python shared_memory.py migrate-all   # one-off: merge every existing project memory
  python shared_memory.py hook          # SessionStart hook: link the current project
"""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HOME = Path.home() / ".claude"
GLOBAL = HOME / "memory"
PROJECTS = HOME / "projects"
BACKUPS = HOME / "backups"
INDEX = GLOBAL / "MEMORY.md"


def is_link(p: Path) -> bool:
    try:
        return p.is_junction() or p.is_symlink()
    except OSError:
        return False


def index_lines() -> list[str]:
    if not INDEX.exists():
        return []
    return INDEX.read_text(encoding="utf-8", errors="replace").splitlines()


def merge_index(new_lines: list[str]) -> None:
    lines = index_lines()
    seen = {l.strip() for l in lines}
    for l in new_lines:
        if l.strip() and l.strip() not in seen:
            lines.append(l)
            seen.add(l.strip())
    INDEX.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def absorb(mem: Path) -> int:
    """Move a project's memory files into GLOBAL. Returns number of files moved."""
    moved = 0
    renames = {}
    for f in sorted(mem.iterdir()):
        if f.name == "MEMORY.md" or not f.is_file():
            continue
        dest = GLOBAL / f.name
        if dest.exists():
            if dest.read_bytes() == f.read_bytes():
                f.unlink()
                continue
            stem, n = f.stem, 2
            while (GLOBAL / f"{stem}-{n}{f.suffix}").exists():
                n += 1
            dest = GLOBAL / f"{stem}-{n}{f.suffix}"
            renames[f.name] = dest.name
        shutil.move(str(f), str(dest))
        moved += 1
    idx = mem / "MEMORY.md"
    if idx.exists():
        lines = idx.read_text(encoding="utf-8", errors="replace").splitlines()
        for old, new in renames.items():
            lines = [l.replace(f"({old})", f"({new})") for l in lines]
        merge_index(lines)
        idx.unlink()
    return moved


def link_project(project_dir: Path) -> str:
    """Make project_dir/memory a junction to GLOBAL. Returns a status word."""
    GLOBAL.mkdir(parents=True, exist_ok=True)
    INDEX.touch(exist_ok=True)
    mem = project_dir / "memory"
    if is_link(mem):
        return "linked"
    if mem.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = BACKUPS / "memory" / f"{project_dir.name[-60:]}-{stamp}"
        if any(mem.iterdir()):
            shutil.copytree(mem, backup)
        absorb(mem)
        leftovers = list(mem.iterdir())
        if leftovers:  # sub-folders or anything unexpected: leave untouched
            return "skipped"
        mem.rmdir()
    project_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        mem.symlink_to(GLOBAL, target_is_directory=True)
        return "new"
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(mem), str(GLOBAL)],
                       capture_output=True, text=True)
    return "new" if r.returncode == 0 else "failed"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    mode = sys.argv[1] if len(sys.argv) > 1 else "hook"
    if mode == "migrate-all":
        for p in sorted(PROJECTS.iterdir()):
            if p.is_dir():
                print(link_project(p), p.name[-70:])
        return
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    tp = data.get("transcript_path")
    if not tp:
        return
    status = link_project(Path(tp).parent)
    # A folder seen for the first time may have loaded its (empty) memory already:
    # hand the shared index to this session directly.
    if status in ("new", "skipped", "failed"):
        print("[Shared memory] Shared index, loaded by the hook (folder "
              f"{GLOBAL}). The fact files are in the same folder:\n")
        print(INDEX.read_text(encoding="utf-8", errors="replace"))


if __name__ == "__main__":
    main()
