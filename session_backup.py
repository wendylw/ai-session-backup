#!/usr/bin/env python3
"""session-backup: back up local CLI coding-agent session histories.

Each run (intended: every 15 min via launchd):
  1. collect Claude Code, Codex CLI and Kimi Code sessions by default
  2. gzip changed files in data/<tool>/... and render a readable Markdown next to each
  3. clean up stale backups, missing sources after a 24-hour grace period, and
     sessions whose working directory (worktree/project) no longer exists

Crash-safety note: we deliberately do NOT detect "window closed" — a crash
closes windows too, and deleting on close would defeat the whole purpose.
"""

import argparse
import fcntl
import gzip
import hashlib
import json
import os
import shutil
import tempfile
import time
import zlib
from pathlib import Path

HOME = Path.home()
TOOL_DIR = Path(__file__).resolve().parent
DATA_DIR = TOOL_DIR / "data"
STATE_PATH = DATA_DIR / "state.json"
CONFIG_PATH = TOOL_DIR / "config.json"
LOG_PATH = TOOL_DIR / "logs" / "backup.log"

LOG_MAX_BYTES = 1024 * 1024   # rotate backup.log once it grows beyond this
LOG_KEEP_BYTES = 256 * 1024   # ...keeping only its newest tail
SECONDS_PER_DAY = 86400
RECOMPRESS_MIN_BYTES = 10 * 1024 * 1024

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


def _open_session_text(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    return opener(path, "rt", encoding="utf-8", errors="replace")


def _iter_json(path):
    """Yield parsed JSON objects from a jsonl file, skipping bad lines."""
    try:
        with _open_session_text(path) as f:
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
        with _open_session_text(src) as f:
            obj = json.load(f)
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
DEFAULT_TOOLS = ("claude", "codex", "kimi")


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


def _compress_backup(source, archive, level=1):
    """Verify the streamed gzip before replacing any existing archive."""
    original = hashlib.sha256()
    restored = hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        opener = gzip.open if source == archive else open
        with opener(source, "rb") as raw, pending.open("wb") as output:
            with gzip.GzipFile(filename="", fileobj=output, mode="wb",
                               compresslevel=level, mtime=0) as compressed:
                for chunk in iter(lambda: raw.read(1024 * 1024), b""):
                    original.update(chunk)
                    compressed.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        with gzip.open(pending, "rb") as compressed:
            for chunk in iter(lambda: compressed.read(1024 * 1024), b""):
                restored.update(chunk)
        if original.digest() != restored.digest():
            raise OSError("gzip verification failed")
        if source == archive and pending.stat().st_size >= archive.stat().st_size:
            return False
        shutil.copystat(source, pending)
        pending.replace(archive)
        return True
    finally:
        pending.unlink(missing_ok=True)


def sync(sources, state, verbose, dry_run=False):
    synced = skipped = 0
    cold_before = time.time() - SECONDS_PER_DAY
    for s in sources:
        src = s["src"]
        try:
            st = os.stat(src)
        except OSError:
            continue
        prev = state.get(src)
        dest = s["dest"]
        legacy = Path(dest)
        archive = Path(dest + ".gz")
        unchanged = (prev and prev.get("mtime") == st.st_mtime
                     and prev.get("size") == st.st_size and prev.get("dest") == dest)
        has_legacy = legacy.is_file()
        has_archive = archive.is_file()
        md = Path(_md_path(dest))
        if unchanged and has_archive and (dry_run or not has_legacy) \
                and (not s.get("render", True) or md.is_file()):
            if s["cwd"] and not prev.get("cwd"):
                prev["cwd"] = s["cwd"]
            if (st.st_mtime <= cold_before and not prev.get("recompression_checked")
                    and archive.stat().st_size >= RECOMPRESS_MIN_BYTES):
                try:
                    replaced = _compress_backup(archive, archive, level=6)
                except (OSError, EOFError, zlib.error) as e:
                    log("recompression failed for {}: {}".format(dest, e))
                else:
                    prev["recompression_checked"] = True
                    if replaced:
                        synced += 1
                        if verbose:
                            log("recompressed {}: {}".format(s["tool"], src))
                        continue
            skipped += 1
            continue
        migrate = unchanged and has_legacy and not has_archive
        archive.parent.mkdir(parents=True, exist_ok=True)
        _compress_backup(legacy if migrate else src, archive)
        if has_legacy and not dry_run:
            legacy.unlink()
        if s.get("render", True) and (not migrate or not md.is_file()):
            try:
                render_markdown(s["tool"], archive, md)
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
    """Remove the archive, legacy raw file, Markdown and state entry."""
    paths = (dest + ".gz", dest, _md_path(dest)) if dest else ()
    if src not in state and not any(os.path.exists(p) for p in paths):
        return 0
    log("{} {} ({})".format("[dry-run] would remove" if dry_run else "remove", dest, reason))
    if not dry_run:
        for p in paths:
            Path(p).unlink(missing_ok=True)
        state.pop(src, None)
    return 1


def _cleanup_missing_source(state, src, now, dry_run):
    """Start the grace period on the first confirmed absence."""
    meta = state.get(src)
    if meta is None:
        return 0
    since = meta.setdefault("missing_since", now)
    if now - since < SECONDS_PER_DAY:
        return 0
    return _remove_backup(state, src, meta.get("dest"), "source missing for 24h", dry_run)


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
        src = s["src"]
        reason = None
        try:
            st = os.stat(src)
        except (FileNotFoundError, NotADirectoryError):
            removed += _cleanup_missing_source(state, src, now, dry_run)
            continue
        except OSError:
            continue
        if src in state:
            state[src].pop("missing_since", None)
        age_days = (now - st.st_mtime) / SECONDS_PER_DAY
        if age_days > stale_days:
            reason = "stale: no update for {:.1f}d (> {}d)".format(age_days, stale_days)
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
    """Check unlisted sources directly before treating their backups as orphans."""
    now = time.time()
    removed = 0
    for src in list(state):
        meta = state[src]
        if meta.get("tool") not in enabled_tools:
            continue
        if src in seen_srcs:
            continue
        try:
            os.stat(src)
        except (FileNotFoundError, NotADirectoryError):
            removed += _cleanup_missing_source(state, src, now, dry_run)
        except OSError:
            continue
        else:
            meta.pop("missing_since", None)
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


def _raw_path(path):
    return path.with_suffix("") if path.suffix == ".gz" else path


def _find_raw_backup(path):
    """Accept both the current archive and the legacy path for a raw file."""
    raw = _raw_path(path)
    if raw.suffix not in (".jsonl", ".json"):
        return None
    archive = Path(str(raw) + ".gz")
    if archive.is_file():
        return archive
    return raw if raw.is_file() else None


def _restore_group(picked, tool):
    """Logical raw paths for all files in the same session as `picked`."""
    if tool == "kimi":
        prefix = picked.name.partition("__")[0] + "__"
        return sorted({_raw_path(f) for f in picked.parent.glob(prefix + "*")
                       if _raw_path(f).suffix in (".jsonl", ".json") and f.is_file()})
    if tool == "claude":
        rest = picked.relative_to(DATA_DIR / "claude").parts
        if len(rest) > 2:  # picked inside a <slug>/<uuid>/ dir (e.g. a subagent file)
            session_dir = picked.parents[len(rest) - 3]
            main = session_dir.parent / (session_dir.name + ".jsonl")
        else:
            main = picked
            session_dir = picked.with_suffix("")
        group = [main] if _find_raw_backup(main) else []
        return group + sorted({_raw_path(f) for f in session_dir.rglob("*")
                               if _raw_path(f).suffix == ".jsonl" and f.is_file()})
    return [picked]


def _restore_file(backup, origin):
    """Publish a complete file without overwriting a concurrently created origin."""
    opener = gzip.open if backup.suffix == ".gz" else open
    origin.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=origin.parent, delete=False) as temp:
        pending = Path(temp.name)
    try:
        with opener(backup, "rb") as source, pending.open("wb") as output:
            shutil.copyfileobj(source, output)
        shutil.copystat(backup, pending)
        os.link(pending, origin)
    finally:
        pending.unlink(missing_ok=True)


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
    """Restore a session's original files and print the resume command."""
    if not DATA_DIR.is_dir():
        print("no backups yet (data/ does not exist)")
        return 1
    cand = None
    for path in (Path(target).expanduser(), DATA_DIR / target):
        if path.suffix == ".md" and path.is_file():
            stem = path.with_suffix("")
            cand = _find_raw_backup(Path(str(stem) + ".jsonl"))
            if cand is None:
                cand = _find_raw_backup(Path(str(stem) + ".json"))
        else:
            cand = _find_raw_backup(path)
        if cand is not None:
            break
    if cand is None:
        matches = {}
        for p in DATA_DIR.rglob("*"):
            if _raw_path(p).suffix not in (".jsonl", ".json") or not p.is_file():
                continue
            rel = p.relative_to(DATA_DIR)
            if len(rel.parts) >= 2 and rel.parts[0] in COLLECTORS and target in str(rel):
                raw_rel = _raw_path(rel)
                matches.setdefault(_session_key(raw_rel.parts[0], raw_rel.parts[1:]), p)
        if not matches:
            print("no backup matching {!r}".format(target))
            return 1
        if len(matches) > 1:
            print("multiple sessions match, be more specific:")
            for _key, p in sorted(matches.items())[:20]:
                print("  {}".format(p.relative_to(DATA_DIR)))
            return 1
        cand = next(iter(matches.values()))
    cand = _raw_path(cand.resolve())
    try:
        rel = cand.relative_to(DATA_DIR)
    except ValueError:
        print("not a backup under {}: {}".format(DATA_DIR, cand))
        return 1
    tool = rel.parts[0]
    if tool not in COLLECTORS or len(rel.parts) < (3 if tool in ("claude", "gemini", "kimi") else 2):
        print("invalid backup path: {}".format(rel))
        return 1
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
        try:
            backup = _find_raw_backup(f)
            if backup is None:
                raise FileNotFoundError(f)
            _restore_file(backup, origin)
        except FileExistsError:
            print("keep existing origin: {}".format(origin))
            kept += 1
            continue
        except (OSError, EOFError, zlib.error) as e:
            print("restore failed for {}: {}".format(frel, e))
            return 1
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

def _run_backup(tools, stale_days, dry_run, verbose):
    rotate_log()
    state = _load_state()
    sources = []
    for name in COLLECTORS:
        if name in tools:
            sources.extend(COLLECTORS[name]())
    kept, removed = cleanup_stale_sources(sources, state, stale_days, dry_run)
    removed += cleanup_orphans(state, {s["src"] for s in sources}, set(tools), dry_run)
    synced, skipped = sync(kept, state, verbose, dry_run)
    if not dry_run:
        prune_empty_dirs()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=DATA_DIR,
                                     delete=False) as temp:
        pending = Path(temp.name)
        try:
            json.dump(state, temp, ensure_ascii=False, indent=1)
            temp.close()
            pending.replace(STATE_PATH)
        finally:
            pending.unlink(missing_ok=True)

    log("done: {} source(s), {} synced, {} unchanged, {}{}".format(
        len(sources), synced, skipped, removed,
        " removed" if not dry_run else " would be removed (dry-run)"))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true",
                    help="sync backups, keep legacy files, and preview retention deletions")
    ap.add_argument("--stale-days", type=float, default=None,
                    help="delete backups whose source has not been updated for this many days "
                         "(default: 7, or stale_days in config.json)")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--tools", default=None,
                    help="comma-separated tools to back up, from: {} "
                         "(default: {}, or tools in config.json)".format(
                             ",".join(COLLECTORS), ",".join(DEFAULT_TOOLS)))
    ap.add_argument("--search", metavar="KEYWORD", default=None,
                    help="search all .md backups for KEYWORD (case-insensitive) and exit")
    ap.add_argument("--restore", metavar="TARGET", default=None,
                    help="restore original files without overwriting existing files, then "
                         "print the resume command. TARGET: .gz, legacy raw file, .md, "
                         "or unique session ID substring")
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
        tools = DEFAULT_TOOLS
    else:
        tools = [str(t).strip() for t in tools_arg if str(t).strip()]
        unknown = [t for t in tools if t not in COLLECTORS]
        if unknown:
            ap.error("unknown tool(s): {} (choose from {})".format(
                ",".join(unknown), ",".join(COLLECTORS)))

    if args.search is not None:
        raise SystemExit(search_backups(args.search))
    if args.restore is not None:
        if not DATA_DIR.is_dir():
            raise SystemExit(restore_backup(args.restore, {}))
        with (DATA_DIR / ".sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            raise SystemExit(restore_backup(args.restore, _load_state()))

    stale_days = args.stale_days if args.stale_days is not None else config.get("stale_days")
    if stale_days is None:
        stale_days = 7.0
    try:
        stale_days = float(stale_days)
    except (TypeError, ValueError):
        ap.error("invalid stale_days: {!r}".format(stale_days))

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with (DATA_DIR / ".sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _run_backup(tools, stale_days, args.dry_run, args.verbose)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        os._exit(0)  # stdout closed by a downstream pipe (e.g. `| head`); not an error
