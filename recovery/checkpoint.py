"""Checkpoints and project memory for long agent-run productions. Stdlib only, no network.

The hub folder comes from CHECKPOINT_HUB (default: the folder of this file).

Usage:
  checkpoint.py status                         summary of production/current-state.json + real file check
  checkpoint.py verify <passport.json>         stat every output path in a passport, write exists/bytes back
  checkpoint.py check-existing <passport> <scene_id>
                                       exit 10 + "SKIP" if a result for the scene already exists (BLOCK regeneration),
                                       exit 0 + "NONE" if nothing exists (generation allowed after cost OK), exit 2 unknown scene
  checkpoint.py checkpoint --stage S --note N --next X [--episode E] [--project P]
                                       append production/checkpoints.jsonl, update current-state.json
  checkpoint.py validate [files...]            validate state + passports JSON structure
  checkpoint.py hook session-start|pre-compact Claude Code hooks (read hook JSON from stdin)

Safety: only reads its own JSON files under the hub; other files are only stat()-ed, never opened.
Paths matching secret patterns are never touched. Hooks do nothing outside the configured project roots.
"""
import argparse, datetime as dt, fnmatch, json, os, sys
from pathlib import Path

HUB = Path(os.environ.get("CHECKPOINT_HUB") or Path(__file__).parent).resolve()
PROD = HUB / "production"
STATE = PROD / "current-state.json"
CONFIG = PROD / "config.json"
CHECKPOINTS = PROD / "checkpoints.jsonl"

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_json(p, data):
    p = Path(p)
    tmp = p.with_suffix(p.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, p)


def config():
    return load_json(CONFIG)


def norm(p):
    return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")


def is_secret(path, cfg=None):
    cfg = cfg or config()
    name = Path(path).name.lower()
    return any(fnmatch.fnmatch(name, pat.lower()) for pat in cfg.get("secret_patterns", []))


def in_root(path, root):
    p, r = norm(path), norm(root)
    return p == r or p.startswith(r + os.sep)


def is_project_cwd(cwd, cfg=None):
    cfg = cfg or config()
    if not cwd:
        return False
    if any(in_root(cwd, r) for r in cfg.get("excluded_roots", [])):
        return False
    return any(in_root(cwd, r) for r in cfg.get("project_roots", []))


def resolve(root, rel):
    p = Path(rel)
    return p if p.is_absolute() else Path(root) / p


def stat_file(path, cfg=None):
    """Existence/size only. Never opens the file."""
    if is_secret(path, cfg):
        return {"exists": None, "bytes": None, "note": "skipped: secret pattern"}
    try:
        st = os.stat(path)
        return {"exists": True, "bytes": st.st_size,
                "mtime": dt.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")}
    except OSError:
        return {"exists": False, "bytes": None}


# ---------- passports ----------

def passport_paths(pp):
    """Yield (label, dict_holding_path) for every output path in a passport."""
    for d in pp.get("deliverables", []):
        yield ("deliverable", d)
    for s in pp.get("scenes", []):
        for o in s.get("outputs", []):
            yield (s.get("scene_id"), o)
        for j in s.get("jobs", []):
            if j.get("output"):
                yield (s.get("scene_id"), j)


def verify_passport(path, write=True):
    cfg = config()
    pp = load_json(path)
    root = resolve(HUB, pp["project_root"])  # a relative root is relative to the hub
    missing, present = [], 0
    for label, holder in passport_paths(pp):
        key = "path" if "path" in holder else "output"
        info = stat_file(resolve(root, holder[key]), cfg)
        holder.update({k: v for k, v in info.items() if k != "mtime"})
        if info["exists"]:
            present += 1
        elif info["exists"] is False:
            missing.append(f"{label}: {holder[key]}")
    pp["files_verified_at"] = now()
    if write:
        save_json(path, pp)
    return pp, present, missing


def check_existing(path, scene_id):
    cfg = config()
    pp = load_json(path)
    root = resolve(HUB, pp["project_root"])  # a relative root is relative to the hub
    scene = next((s for s in pp.get("scenes", []) if s.get("scene_id") == scene_id), None)
    if scene is None:
        print(f"UNKNOWN scene {scene_id} in {path}")
        return 2
    found = []
    for o in scene.get("outputs", []) + [j for j in scene.get("jobs", []) if j.get("output")]:
        rel = o.get("path") or o.get("output")
        if stat_file(resolve(root, rel), cfg)["exists"]:
            found.append(f"{o.get('kind', o.get('provider', '?'))}: {rel}")
    if found:
        print(f"SKIP {scene_id}: results already exist, do not regenerate without explicit user request:")
        for f in found:
            print("  " + f)
        return 10
    print(f"NONE {scene_id}: no result files on disk; generation allowed after cost confirmation.")
    return 0


# ---------- validation ----------

STATE_KEYS = ["schema", "updated_at", "active", "projects", "sources", "next_step"]
PASSPORT_KEYS = ["schema", "episode_id", "project_root", "status", "characters", "scenes",
                 "costs", "deliverables", "next_step"]
SCENE_KEYS = ["scene_id", "prompt", "model", "jobs", "outputs", "cost_usd", "status", "next_step"]


def validate(files=None):
    errors = []
    files = [Path(f) for f in files] if files else [STATE] + sorted((PROD / "passports").glob("*.json"))
    for f in files:
        try:
            d = load_json(f)
        except Exception as e:
            errors.append(f"{f}: invalid JSON: {e}")
            continue
        schema = str(d.get("schema", ""))
        if schema.startswith("video-production-state"):
            errors += [f"{f}: missing '{k}'" for k in STATE_KEYS if k not in d]
        elif schema.startswith("video-passport"):
            errors += [f"{f}: missing '{k}'" for k in PASSPORT_KEYS if k not in d]
            ids = set()
            for i, s in enumerate(d.get("scenes", [])):
                errors += [f"{f}: scene[{i}] missing '{k}'" for k in SCENE_KEYS if k not in s]
                if s.get("scene_id") in ids:
                    errors.append(f"{f}: duplicate scene_id {s.get('scene_id')}")
                ids.add(s.get("scene_id"))
                for j in s.get("jobs", []):
                    if "job_id" not in j:
                        errors.append(f"{f}: scene {s.get('scene_id')} job without 'job_id' key (use null if unknown)")
        else:
            errors.append(f"{f}: unknown schema '{schema}'")
    for e in errors:
        print("ERROR", e)
    print("OK" if not errors else f"{len(errors)} error(s)", f"({len(files)} file(s))")
    return 0 if not errors else 1


# ---------- state / checkpoints ----------

def last_checkpoint():
    if not CHECKPOINTS.exists():
        return None
    last = None
    with open(CHECKPOINTS, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    last = json.loads(line)
                except json.JSONDecodeError:
                    pass
    return last


def append_checkpoint(rec):
    rec = {"time": now(), **rec}
    with open(CHECKPOINTS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    st = load_json(STATE)
    st["last_checkpoint"] = rec
    st["updated_at"] = rec["time"]
    if rec.get("next_step"):
        st["next_step"] = rec["next_step"]
        for p in st.get("projects", []):
            for e in p.get("episodes", []):
                if e.get("id") == rec.get("episode"):
                    e["next_step"] = rec["next_step"]
                    if rec.get("stage"):
                        e["last_stage"] = rec["stage"]
    save_json(STATE, st)
    return rec


def active_passport(st):
    a = st.get("active") or {}
    for p in st.get("projects", []):
        if p.get("id") == a.get("project"):
            for e in p.get("episodes", []):
                if e.get("id") == a.get("episode") and e.get("passport"):
                    return HUB / e["passport"]
    return None


def summary(st, verify=True, limit=4000):
    lines = [f"[Project memory] state updated {st.get('updated_at')}  hub={HUB}"]
    a = st.get("active") or {}
    lines.append(f"Active: project={a.get('project')} episode={a.get('episode')}")
    for p in st.get("projects", []):
        lines.append(f"- project {p.get('id')} [{p.get('status')}] root={p.get('root')}")
        for e in p.get("episodes", []):
            lines.append(f"  - episode {e.get('id')} [{e.get('status')}] next: {e.get('next_step')}")
    lines.append(f"Next step: {st.get('next_step')}")
    cp = st.get("last_checkpoint")
    if cp:
        lines.append(f"Last checkpoint {cp.get('time')} [{cp.get('event', 'manual')}] stage={cp.get('stage')} note={cp.get('note')}")
    ap = active_passport(st)
    if verify and ap and ap.exists():
        try:
            _, present, missing = verify_passport(ap, write=False)
            lines.append(f"Passport {ap.name}: {present} output file(s) present, {len(missing)} missing on disk.")
            for m in missing[:8]:
                lines.append(f"  MISSING {m}")
        except Exception as e:
            lines.append(f"Passport check failed: {e}")
    src = st.get("sources", {})
    if src:
        lines.append("Sources: " + "; ".join(f"{k}={v.get('status') if isinstance(v, dict) else v}" for k, v in src.items()))
    lines.append("Rules: run `checkpoint.py check-existing` before any "
                 "generation; paid calls only after the user confirms the cost; checkpoint after every stage.")
    text = "\n".join(lines)
    return text[:limit]


# ---------- hooks ----------

def read_hook_input():
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", "replace").strip().lstrip("\ufeff")
    except Exception:
        return {}
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        try:  # unescaped Windows paths like "C:\Users\..."
            return json.loads(raw.replace("\\\\", "\0").replace("\\", "\\\\").replace("\0", "\\\\"))
        except Exception:
            return {}


def hook(event):
    data = read_hook_input()
    cwd = data.get("cwd") or os.getcwd()
    try:
        cfg = config()
    except Exception:
        return 0
    if not is_project_cwd(cwd, cfg):
        return 0  # silent outside the configured projects
    if event == "session-start":
        try:
            st = load_json(STATE)
            ctx = summary(st)
            ctx = f"(SessionStart source={data.get('source')})\n" + ctx
        except Exception as e:
            ctx = f"[Project memory] could not read {STATE}: {e}"
        out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}
        sys.stdout.write(json.dumps(out, ensure_ascii=True))
        return 0
    if event == "pre-compact":
        try:
            st = load_json(STATE)
            ap = active_passport(st)
            files = None
            if ap and ap.exists():
                _, present, missing = verify_passport(ap, write=False)
                files = {"present": present, "missing": missing[:20]}
            a = st.get("active") or {}
            append_checkpoint({"event": "pre_compact", "trigger": data.get("trigger"),
                               "session_id": data.get("session_id"), "cwd": cwd,
                               "project": a.get("project"), "episode": a.get("episode"),
                               "stage": (st.get("last_checkpoint") or {}).get("stage"),
                               "note": "automatic checkpoint before context compaction",
                               "next_step": None, "files": files})
        except Exception as e:
            sys.stderr.write(f"checkpoint pre-compact: {e}\n")
        return 0  # never block compaction
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    v = sub.add_parser("verify"); v.add_argument("passport")
    c = sub.add_parser("check-existing"); c.add_argument("passport"); c.add_argument("scene_id")
    k = sub.add_parser("checkpoint")
    k.add_argument("--stage", required=True); k.add_argument("--note", default="")
    k.add_argument("--next", dest="next_step", required=True)
    k.add_argument("--episode"); k.add_argument("--project")
    va = sub.add_parser("validate"); va.add_argument("files", nargs="*")
    h = sub.add_parser("hook"); h.add_argument("event", choices=["session-start", "pre-compact"])
    a = ap.parse_args()

    if a.cmd == "hook":
        return hook(a.event)
    if a.cmd == "status":
        print(summary(load_json(STATE), limit=20000)); return 0
    if a.cmd == "verify":
        pp, present, missing = verify_passport(a.passport)
        print(f"{present} present, {len(missing)} missing")
        for m in missing:
            print("MISSING", m)
        return 0 if not missing else 4
    if a.cmd == "check-existing":
        return check_existing(a.passport, a.scene_id)
    if a.cmd == "checkpoint":
        st = load_json(STATE)
        act = st.get("active") or {}
        rec = append_checkpoint({"event": "manual", "stage": a.stage, "note": a.note,
                                 "project": a.project or act.get("project"),
                                 "episode": a.episode or act.get("episode"), "next_step": a.next_step})
        print("checkpoint saved:", json.dumps(rec, ensure_ascii=False)); return 0
    if a.cmd == "validate":
        return validate(a.files)


if __name__ == "__main__":
    sys.exit(main() or 0)
