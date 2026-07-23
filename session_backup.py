#!/usr/bin/env python3
"""session-backup: back up local CLI coding-agent session histories.

Each run (intended: every 15 min via launchd):
  1. collect session files written by Claude Code, Codex CLI, Gemini CLI and Kimi Code
  2. copy changed ones to data/<tool>/... and render a readable Markdown next to each
  3. delete backups whose source is stale (> N days without update), whose source
     file disappeared, or whose session working directory (worktree/project) no
     longer exists

Crash-safety note: we deliberately do NOT detect "window closed" — a crash
closes windows too, and deleting on close would defeat the whole purpose.
"""

import argparse
import json
import os
import shutil
import time
from pathlib import Path

HOME = Path.home()
TOOL_DIR = Path(__file__).resolve().parent
DATA_DIR = TOOL_DIR / "data"
STATE_PATH = DATA_DIR / "state.json"
CONFIG_PATH = TOOL_DIR / "config.json"
LOG_PATH = TOOL_DIR / "logs" / "backup.log"

LOG_MAX_BYTES = 1024 * 1024   # rotate backup.log once it grows beyond this
LOG_KEEP_BYTES = 256 * 1024   # ...keeping only its newest tail

CLAUDE_PROJECTS = HOME / ".claude" / "projects"
CODEX_SESSIONS = HOME / ".codex" / "sessions"
KIMI_SESSIONS = HOME / ".kimi-code" / "sessions"
KIMI_WORKSPACES = HOME / ".kimi-code" / "workspaces.json"
GEMINI_TMP = HOME / ".gemini" / "tmp"
GEMINI_PROJECTS = HOME / ".gemini" / "projects.json"

MAX_HEAD_LINES = 30   # lines to scan when looking for a session's cwd
SUMMARY_LEN = 120     # truncation length for one-line tool summaries in Markdown


def log(msg):
    print(time.strftime("[%Y-%m-%d %H:%M:%S]"), msg, flush=True)


def rotate_log():
    """Keep backup.log bounded: once over LOG_MAX_BYTES, keep only its newest tail."""
    try:
        if LOG_PATH.stat().st_size <= LOG_MAX_BYTES:
            return
        with open(LOG_PATH, "rb") as f:
            f.seek(-LOG_KEEP_BYTES, os.SEEK_END)
            tail = f.read()
        with open(LOG_PATH, "wb") as f:
            f.write(b"[... older log truncated ...]\n" + tail)
    except OSError:
        pass


def _short(s, n=SUMMARY_LEN):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n] + "…"


def _iter_json(path):
    """Yield parsed JSON objects from a jsonl file, skipping bad lines."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    yield obj
    except OSError:
        return


# ---------------------------------------------------------------- collect

def _claude_cwd(src):
    """Claude jsonl message lines carry a "cwd" field; grab the first one."""
    for i, d in enumerate(_iter_json(src)):
        if i >= MAX_HEAD_LINES:
            break
        cwd = d.get("cwd")
        if isinstance(cwd, str) and cwd:
            return cwd
    return None


def _codex_cwd(src):
    """Codex rollout first line is SessionMeta with payload.cwd."""
    for d in _iter_json(src):
        payload = d.get("payload")
        if isinstance(payload, dict):
            cwd = payload.get("cwd")
            if isinstance(cwd, str) and cwd:
                return cwd
        cwd = d.get("cwd")
        if isinstance(cwd, str) and cwd:
            return cwd
        break  # only the first line matters
    return None


def collect_claude():
    out = []
    if not CLAUDE_PROJECTS.is_dir():
        return out
    for src in sorted(CLAUDE_PROJECTS.rglob("*.jsonl")):
        rel = src.relative_to(CLAUDE_PROJECTS)
        out.append({
            "tool": "claude",
            "src": str(src),
            "dest": str(DATA_DIR / "claude" / rel),
            "cwd": _claude_cwd(src),
        })
    return out


def collect_codex():
    out = []
    if not CODEX_SESSIONS.is_dir():
        return out
    for src in sorted(CODEX_SESSIONS.rglob("*.jsonl")):
        out.append({
            "tool": "codex",
            "src": str(src),
            "dest": str(DATA_DIR / "codex" / src.name),
            "cwd": _codex_cwd(src),
        })
    return out


def _gemini_cwd_map():
    """~/.gemini/projects.json maps project path -> slug; invert it."""
    try:
        projects = json.loads(GEMINI_PROJECTS.read_text(encoding="utf-8")).get("projects", {})
        return {slug: path for path, slug in projects.items()}
    except (OSError, ValueError):
        return {}


def collect_gemini():
    out = []
    if not GEMINI_TMP.is_dir():
        return out
    by_slug = _gemini_cwd_map()
    for src in sorted(GEMINI_TMP.glob("*/chats/session-*.json")):
        slug = src.relative_to(GEMINI_TMP).parts[0]
        out.append({
            "tool": "gemini",
            "src": str(src),
            "dest": str(DATA_DIR / "gemini" / slug / src.name),
            "cwd": by_slug.get(slug),
        })
    return out


def collect_kimi():
    out = []
    workspaces = {}
    try:
        workspaces = json.loads(KIMI_WORKSPACES.read_text(encoding="utf-8")).get("workspaces", {})
    except (OSError, ValueError):
        pass
    if not KIMI_SESSIONS.is_dir():
        return out
    for src in sorted(KIMI_SESSIONS.glob("*/session_*/agents/*/wire.jsonl")):
        rel = src.relative_to(KIMI_SESSIONS).parts
        # rel = (<wd_id>, session_<uuid>, "agents", <agent>, "wire.jsonl")
        wd_id, session_dir, agent = rel[0], rel[1], rel[3]
        ws = workspaces.get(wd_id) or {}
        out.append({
            "tool": "kimi",
            "src": str(src),
            "dest": str(DATA_DIR / "kimi" / wd_id / "{}__{}.jsonl".format(session_dir, agent)),
            "cwd": ws.get("root"),
        })
    # session state.json too, so a session directory can be fully restored for resume
    for src in sorted(KIMI_SESSIONS.glob("*/session_*/state.json")):
        rel = src.relative_to(KIMI_SESSIONS).parts
        wd_id, session_dir = rel[0], rel[1]
        ws = workspaces.get(wd_id) or {}
        out.append({
            "tool": "kimi",
            "src": str(src),
            "dest": str(DATA_DIR / "kimi" / wd_id / "{}__state.json".format(session_dir)),
            "cwd": ws.get("root"),
            "render": False,
        })
    return out


# ------------------------------------------------------------- render md

def _text_from_blocks(content):
    """Extract text from a string or a list of content blocks."""
    if isinstance(content, str):
        return content
    texts = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                texts.append(b["text"])
    return "\n\n".join(t for t in texts if t.strip())


def render_claude(src):
    chunks = []
    for d in _iter_json(src):
        t = d.get("type")
        if t == "summary":
            s = d.get("summary")
            if isinstance(s, str) and s.strip():
                chunks.append("> session summary: " + s.strip())
            continue
        if t not in ("user", "assistant"):
            continue
        msg = d.get("message") or {}
        role = msg.get("role") or t
        content = msg.get("content")
        if isinstance(content, str):
            if content.strip():
                chunks.append("## {}\n\n{}".format(role, content))
            continue
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text" and isinstance(b.get("text"), str) and b["text"].strip():
                chunks.append("## {}\n\n{}".format(role, b["text"]))
            elif bt == "tool_use":
                chunks.append("> tool_use: **{}** `{}`".format(
                    b.get("name", "?"),
                    _short(json.dumps(b.get("input"), ensure_ascii=False))))
            elif bt == "tool_result":
                c = b.get("content")
                s = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
                chunks.append("> tool_result: `{}`".format(_short(s)))
    return chunks


def render_codex(src):
    lines = [d.get("payload") for d in _iter_json(src)]
    payloads = [p for p in lines if isinstance(p, dict)]
    # newer rollouts duplicate messages as user_message/agent_message events;
    # prefer role-based "message" items when both families are present
    has_message = any(p.get("type") == "message" for p in payloads)
    chunks = []
    for p in payloads:
        pt = p.get("type")
        if pt == "message":
            role = p.get("role", "?")
            texts = []
            for c in p.get("content") or []:
                if isinstance(c, dict) and c.get("type") in ("input_text", "output_text") \
                        and isinstance(c.get("text"), str):
                    texts.append(c["text"])
            body = "\n\n".join(t for t in texts if t.strip())
            if body:
                chunks.append("## {}\n\n{}".format(role, body))
        elif pt in ("user_message", "agent_message") and not has_message:
            role = "user" if pt == "user_message" else "assistant"
            m = p.get("message")
            if isinstance(m, str) and m.strip():
                chunks.append("## {}\n\n{}".format(role, m))
        elif pt in ("function_call", "custom_tool_call"):
            s = p.get("arguments") if pt == "function_call" else p.get("input")
            s = s if isinstance(s, str) else json.dumps(s, ensure_ascii=False)
            chunks.append("> tool_call: **{}** `{}`".format(p.get("name", "?"), _short(s)))
        elif pt in ("function_call_output", "custom_tool_call_output"):
            out = p.get("output")
            s = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
            chunks.append("> tool_output: `{}`".format(_short(s)))
    return chunks


def render_kimi(src):
    chunks = []
    text_idx = {}  # (turnId, step) -> index in chunks; parts are cumulative snapshots
    for d in _iter_json(src):
        t = d.get("type")
        if t == "turn.prompt":
            body = _text_from_blocks(d.get("input"))
            if body:
                chunks.append("## User\n\n" + body)
        elif t == "context.append_message":
            msg = d.get("message") or {}
            if msg.get("role") == "user":
                body = _text_from_blocks(msg.get("content"))
                if body:
                    chunks.append("## User\n\n" + body)
        elif t == "context.append_loop_event":
            ev = d.get("event") or {}
            et = ev.get("type")
            if et == "content.part":
                part = ev.get("part") or {}
                if part.get("type") == "text" and isinstance(part.get("text"), str) \
                        and part["text"].strip():
                    key = (ev.get("turnId"), ev.get("step"))
                    seg = "## Assistant\n\n" + part["text"]
                    if key in text_idx:
                        chunks[text_idx[key]] = seg  # replace earlier snapshot
                    else:
                        text_idx[key] = len(chunks)
                        chunks.append(seg)
            elif et == "tool.call":
                args = ev.get("args")
                s = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                chunks.append("> tool_call: **{}** `{}`".format(ev.get("name", "?"), _short(s)))
    return chunks


def _gemini_text(content):
    """Gemini message content: string or list of {"text": ...} blocks (no "type" key)."""
    if isinstance(content, str):
        return content
    texts = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and isinstance(b.get("text"), str):
                texts.append(b["text"])
    return "\n\n".join(t for t in texts if t.strip())


def render_gemini(src):
    """Gemini session files are one pretty-printed JSON object with a messages array."""
    try:
        obj = json.loads(Path(src).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    chunks = []
    for m in obj.get("messages") or []:
        if not isinstance(m, dict):
            continue
        t = m.get("type")
        if t in ("user", "gemini"):
            body = _gemini_text(m.get("content"))
            if body:
                chunks.append("## {}\n\n{}".format("User" if t == "user" else "Assistant", body))
        elif t == "error":
            c = m.get("content")
            s = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
            chunks.append("> error: `{}`".format(_short(s)))
        # info/warning notices are noise; the raw .json keeps everything
    return chunks


COLLECTORS = {"claude": collect_claude, "codex": collect_codex, "gemini": collect_gemini, "kimi": collect_kimi}
RENDERERS = {"claude": render_claude, "codex": render_codex, "gemini": render_gemini, "kimi": render_kimi}


def render_markdown(tool, src, md_path):
    chunks = RENDERERS[tool](src)
    header = [
        "# session backup — {}".format(tool),
        "",
        "- source: `{}`".format(src),
        "- rendered: {}".format(time.strftime("%Y-%m-%d %H:%M:%S")),
        "",
        "> 原始完整记录见同名原始文件；本文件仅为可读摘要（工具调用截断为一行）。",
        "",
    ]
    body = "\n\n".join(header + chunks) + "\n"
    Path(md_path).write_text(body, encoding="utf-8")


# ------------------------------------------------------------------ sync

def _md_path(path):
    for ext in (".jsonl", ".json"):
        if path.endswith(ext):
            return path[:-len(ext)] + ".md"
    return path + ".md"


def _load_state():
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
    except (OSError, ValueError):
        pass
    return {}


def _load_config():
    """Optional config.json next to the script: {"tools": [...] or "a,b", "stale_days": N}."""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(cfg, dict):
            return cfg
    except (OSError, ValueError):
        pass
    return {}


def sync(sources, state, verbose):
    synced = skipped = 0
    for s in sources:
        src = s["src"]
        try:
            st = os.stat(src)
        except OSError:
            continue
        prev = state.get(src)
        if prev and prev.get("mtime") == st.st_mtime and prev.get("size") == st.st_size \
                and os.path.exists(prev.get("dest", "")):
            skipped += 1
            if s["cwd"] and not prev.get("cwd"):
                prev["cwd"] = s["cwd"]
            continue
        dest = s["dest"]
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(src, dest)
        if s.get("render", True):
            try:
                render_markdown(s["tool"], dest, _md_path(dest))
            except Exception as e:
                log("render failed for {}: {}".format(dest, e))
        state[src] = {
            "mtime": st.st_mtime,
            "size": st.st_size,
            "dest": dest,
            "cwd": s["cwd"],
            "tool": s["tool"],
        }
        synced += 1
        if verbose:
            log("synced {}: {}".format(s["tool"], src))
    return synced, skipped


# --------------------------------------------------------------- cleanup

def _remove_backup(state, src, dest, reason, dry_run):
    """Remove one backup (jsonl + md + state entry). Returns 1 if anything existed."""
    if not (src in state or (dest and os.path.exists(dest))):
        return 0
    log("{} {} ({})".format("[dry-run] would remove" if dry_run else "remove", dest, reason))
    if not dry_run:
        for p in (dest, _md_path(dest or "")):
            if p and os.path.exists(p):
                os.remove(p)
        state.pop(src, None)
    return 1


def cleanup_stale_sources(sources, state, stale_days, dry_run):
    """Drop sources matching the deletion rules. Runs BEFORE sync so stale or
    orphaned sessions are not wastefully re-copied on every run.

    Rule A: source not updated for more than `stale_days` days.
    Rule B: session working directory (worktree/project) no longer exists.
    """
    now = time.time()
    kept = []
    removed = 0
    for s in sources:
        reason = None
        try:
            st = os.stat(s["src"])
            age_days = (now - st.st_mtime) / 86400.0
            if age_days > stale_days:
                reason = "stale: no update for {:.1f}d (> {}d)".format(age_days, stale_days)
        except OSError:
            reason = "source file unreadable"
        if reason is None:
            cwd = s.get("cwd")
            if cwd and not os.path.exists(cwd):
                reason = "worktree/project dir gone: {}".format(cwd)
        if reason is None:
            kept.append(s)
        else:
            removed += _remove_backup(state, s["src"], s["dest"], reason, dry_run)
    return kept, removed


def cleanup_orphans(state, seen_srcs, enabled_tools, dry_run):
    """Backups whose source file no longer exists at the origin.
    Backups of tools not in `enabled_tools` are left untouched."""
    removed = 0
    for src in list(state):
        meta = state[src]
        if meta.get("tool") not in enabled_tools:
            continue
        if src not in seen_srcs:
            removed += _remove_backup(state, src, meta.get("dest"), "source file gone", dry_run)
    return removed


def prune_empty_dirs():
    if not DATA_DIR.is_dir():
        return
    for tool_dir in DATA_DIR.iterdir():
        if not tool_dir.is_dir():
            continue
        for root, _dirs, _files in os.walk(str(tool_dir), topdown=False):
            if root != str(tool_dir) and not os.listdir(root):
                os.rmdir(root)


def search_backups(query):
    """Case-insensitive substring search over all rendered .md backups."""
    if not DATA_DIR.is_dir():
        print("no backups yet (data/ does not exist)")
        return 1
    needle = query.lower()
    matched_files = 0
    for md in sorted(DATA_DIR.rglob("*.md")):
        try:
            lines = md.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        hits = [(n, l) for n, l in enumerate(lines, 1) if needle in l.lower()]
        if not hits:
            continue
        matched_files += 1
        print(md.relative_to(DATA_DIR))
        for n, l in hits[:5]:
            print("  {}: {}".format(n, _short(l.strip(), 200)))
        if len(hits) > 5:
            print("  ... {} more".format(len(hits) - 5))
    if not matched_files:
        print("no matches for {!r}".format(query))
        return 1
    print("-- {} file(s) matched".format(matched_files))
    return 0


# ---------------------------------------------------------------- restore

def _session_key(tool, rest):
    """Identify the session a backup file belongs to (for substring-match dedup)."""
    if tool == "claude":
        return (tool, rest[0], rest[1].partition(".")[0]) if len(rest) > 1 else (tool, rest[0])
    if tool == "kimi":
        return (tool, rest[0], rest[-1].partition("__")[0])
    return (tool, rest[-1])


def _restore_origin(tool, rest, name):
    """Map one backup file back to its origin path (inverse of the collect_* dest naming)."""
    if tool == "claude":
        return CLAUDE_PROJECTS.joinpath(*rest)
    if tool == "codex":
        try:
            y, m, d = name[len("rollout-"):].split("T", 1)[0].split("-")
        except ValueError:
            return None
        return CODEX_SESSIONS / y / m / d / name
    if tool == "gemini":
        return GEMINI_TMP / rest[0] / "chats" / name
    if tool == "kimi":
        session_dir, sep, agent_ext = name.partition("__")
        if not sep:
            return None
        if agent_ext == "state.json":
            return KIMI_SESSIONS / rest[0] / session_dir / "state.json"
        if agent_ext.endswith(".jsonl"):
            return KIMI_SESSIONS / rest[0] / session_dir / "agents" / agent_ext[:-len(".jsonl")] / "wire.jsonl"
    return None


def _restore_group(picked, tool):
    """All backup files belonging to the same session as `picked`."""
    if tool == "kimi":
        prefix = picked.name.partition("__")[0] + "__"
        return [f for f in sorted(picked.parent.glob(prefix + "*"))
                if f.suffix in (".jsonl", ".json")]
    if tool == "claude":
        rest = picked.relative_to(DATA_DIR / "claude").parts
        if len(rest) > 2:  # picked inside a <slug>/<uuid>/ dir (e.g. a subagent file)
            session_dir = picked.parents[len(rest) - 3]
            main = session_dir.parent / (session_dir.name + ".jsonl")
            group = [main] if main.is_file() else []
            return group + sorted(f for f in session_dir.rglob("*.jsonl") if f.is_file())
        group = [picked]
        if picked.name.endswith(".jsonl"):
            sub = picked.parent / picked.name[:-len(".jsonl")]
            if sub.is_dir():
                group += sorted(f for f in sub.rglob("*.jsonl") if f.is_file())
        return group
    return [picked]


def _resume_hint(tool, name, cwd):
    cd = 'cd "{}" && '.format(cwd) if cwd else ""
    if tool == "claude" and name.endswith(".jsonl"):
        return cd + "claude -r " + name[:-len(".jsonl")]
    if tool == "codex":
        stem = name[:-len(".jsonl")] if name.endswith(".jsonl") else name
        parts = stem.rsplit("-", 5)
        return cd + "codex resume " + ("-".join(parts[1:]) if len(parts) == 6 else "")
    if tool == "gemini":
        return cd + "gemini --resume"
    if tool == "kimi":
        sid = name.partition("__")[0]
        if sid.startswith("session_"):
            sid = sid[len("session_"):]
        return cd + "kimi -S " + sid
    return "?"


def restore_backup(target, state):
    """Copy a session's backup files back to their origins; print the resume command."""
    if not DATA_DIR.is_dir():
        print("no backups yet (data/ does not exist)")
        return 1
    cand = Path(target).expanduser()
    if not cand.is_file():
        alt = DATA_DIR / target
        cand = alt if alt.is_file() else None
    if cand is not None and cand.suffix == ".md":
        stem = cand.with_suffix("")
        cand = next((stem.with_suffix(e) for e in (".jsonl", ".json")
                     if stem.with_suffix(e).is_file()), cand)
    if cand is None:
        matches = {}
        for p in DATA_DIR.rglob("*"):
            if not p.is_file() or p.suffix == ".md":
                continue
            rel = p.relative_to(DATA_DIR)
            if target in str(rel):
                matches.setdefault(_session_key(rel.parts[0], rel.parts[1:]), p)
        if not matches:
            print("no backup matching {!r}".format(target))
            return 1
        if len(matches) > 1:
            print("multiple sessions match, be more specific:")
            for _key, p in sorted(matches.items())[:20]:
                print("  {}".format(p.relative_to(DATA_DIR)))
            return 1
        cand = next(iter(matches.values()))
    cand = cand.resolve()
    try:
        rel = cand.relative_to(DATA_DIR)
    except ValueError:
        print("not a backup under {}: {}".format(DATA_DIR, cand))
        return 1
    tool = rel.parts[0]
    restored = kept = 0
    for f in _restore_group(cand, tool):
        frel = f.relative_to(DATA_DIR)
        origin = _restore_origin(tool, frel.parts[1:], frel.name)
        if origin is None:
            print("skip {}: cannot derive origin".format(frel))
            continue
        if origin.exists():
            print("keep existing origin: {}".format(origin))
            kept += 1
            continue
        origin.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, origin)
        print("restored: {}".format(origin))
        restored += 1
    cwd = next((m.get("cwd") for m in state.values() if m.get("dest") == str(cand)), None)
    print()
    if restored:
        print("restored {} file(s){}. resume with:".format(
            restored, ", kept {} existing".format(kept) if kept else ""))
    else:
        print("nothing to restore (origins already exist). resume with:")
    print("  " + _resume_hint(tool, cand.name, cwd))
    return 0


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true",
                    help="sync as usual, but only print what cleanup would delete")
    ap.add_argument("--stale-days", type=float, default=None,
                    help="delete backups whose source has not been updated for this many days "
                         "(default: 7, or stale_days in config.json)")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--tools", default=None,
                    help="comma-separated tools to back up, from: {} "
                         "(default: all, or tools in config.json)".format(",".join(COLLECTORS)))
    ap.add_argument("--search", metavar="KEYWORD", default=None,
                    help="search all .md backups for KEYWORD (case-insensitive) and exit")
    ap.add_argument("--restore", metavar="TARGET", default=None,
                    help="copy a backed-up session back to its origin for native resume, then "
                         "print the resume command. TARGET: backup path (the .md works too), "
                         "or a unique substring of it")
    ap.add_argument("--list-tools", action="store_true",
                    help="print supported tool names and exit")
    args = ap.parse_args()

    if args.list_tools:
        print(",".join(COLLECTORS))
        return

    # precedence: CLI flags > config.json > built-in defaults
    config = _load_config()
    tools_arg = args.tools if args.tools is not None else config.get("tools")
    if isinstance(tools_arg, str):
        tools_arg = tools_arg.split(",")
    if tools_arg is None:
        tools = list(COLLECTORS)
    else:
        tools = [str(t).strip() for t in tools_arg if str(t).strip()]
        unknown = [t for t in tools if t not in COLLECTORS]
        if unknown:
            ap.error("unknown tool(s): {} (choose from {})".format(
                ",".join(unknown), ",".join(COLLECTORS)))

    if args.search is not None:
        raise SystemExit(search_backups(args.search))
    if args.restore is not None:
        raise SystemExit(restore_backup(args.restore, _load_state()))

    stale_days = args.stale_days if args.stale_days is not None else config.get("stale_days")
    if stale_days is None:
        stale_days = 7.0
    try:
        stale_days = float(stale_days)
    except (TypeError, ValueError):
        ap.error("invalid stale_days: {!r}".format(stale_days))

    rotate_log()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = _load_state()

    sources = []
    for name in COLLECTORS:
        if name in tools:
            sources.extend(COLLECTORS[name]())
    kept, removed = cleanup_stale_sources(sources, state, stale_days, args.dry_run)
    removed += cleanup_orphans(state, {s["src"] for s in sources}, set(tools), args.dry_run)
    synced, skipped = sync(kept, state, args.verbose)
    if not args.dry_run:
        prune_empty_dirs()
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")

    log("done: {} source(s), {} synced, {} unchanged, {}{}".format(
        len(sources), synced, skipped, removed,
        " removed" if not args.dry_run else " would be removed (dry-run)"))


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        os._exit(0)  # stdout closed by a downstream pipe (e.g. `| head`); not an error
