#!/usr/bin/env python3
"""Resume Dashboard v4 - one-click resume + log preview + boot autolaunch."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse
import uvicorn

app = FastAPI(title="Resume Dashboard")

HOME = Path.home()
BASE = Path(__file__).resolve().parent
SCRIPT_PATH = Path(__file__).resolve()

# make the editor's session_scanner importable (single source of truth)
_EDITOR_DIR = Path(r"C:\Users\youha\text-editor")
if str(_EDITOR_DIR) not in sys.path:
    sys.path.insert(0, str(_EDITOR_DIR))

STARTUP_DIR = Path(os.environ.get("APPDATA", str(HOME / "AppData" / "Roaming"))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
STARTUP_VBS = STARTUP_DIR / "ResumeDashboard.vbs"

# ── session scanners ──────────────────────────────────────────────

def _fmt_date(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d,%b %I:%M %p").lstrip("0").replace(" 0", " ")


MAX_SCAN = 40  # scanners over-collect; the endpoint slices down per request


def scan_agy() -> list[dict[str, Any]]:
    sessions = []
    brain = HOME / ".gemini" / "antigravity-cli" / "brain"
    if brain.exists():
        for d in sorted(brain.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if d.is_dir() and not d.name.startswith("."):
                ts = d.stat().st_mtime
                sessions.append({
                    "id": d.name,
                    "title": d.name[:32],
                    "date": dt.datetime.fromtimestamp(ts).isoformat(),
                    "date_fmt": _fmt_date(ts),
                    "resume_cmd": f"agy --conversation {d.name}",
                })
    return sessions[:MAX_SCAN]


def scan_claude() -> list[dict[str, Any]]:
    sessions = []
    for pdir in [HOME / ".claude" / "projects", HOME / ".claude-work" / "projects"]:
        if pdir.exists():
            for proj in pdir.iterdir():
                if proj.is_dir():
                    for j in sorted(proj.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
                        ts = j.stat().st_mtime
                        sessions.append({
                            "id": j.stem,
                            "title": proj.name,
                            "date": dt.datetime.fromtimestamp(ts).isoformat(),
                            "date_fmt": _fmt_date(ts),
                            "resume_cmd": f"claude --resume {j.stem}",
                        })
    sessions.sort(key=lambda x: x["date"], reverse=True)
    return sessions[:MAX_SCAN]


def scan_codex() -> list[dict[str, Any]]:
    sessions = []
    cdir = HOME / ".codex" / "sessions"
    if cdir.exists():
        for f in sorted(cdir.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
            parts = f.stem.split("-")
            sid = "-".join(parts[-5:]) if len(parts) >= 5 else f.stem
            ts = f.stat().st_mtime
            sessions.append({
                "id": sid,
                "title": f.parent.name + "/" + f.stem[:20],
                "date": dt.datetime.fromtimestamp(ts).isoformat(),
                "date_fmt": _fmt_date(ts),
                "resume_cmd": f"codex resume {sid}",
            })
            if len(sessions) >= MAX_SCAN:
                break
    return sessions[:MAX_SCAN]


def scan_opencode() -> list[dict[str, Any]]:
    sessions = []
    try:
        res = subprocess.run(
            f"opencode session list -n {MAX_SCAN}",
            capture_output=True, text=True, shell=True, timeout=10,
        )
        for line in res.stdout.strip().split("\n"):
            if not line.strip() or line.startswith("Session") or line.startswith("─"):
                continue
            parts = line.split()
            if parts and parts[0].startswith("ses_"):
                sid = parts[0]
                raw = line[len(sid):].strip()
                m = re.search(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})", raw)
                title = raw[:m.start()].strip().rstrip("-").strip() if m else raw[:40]
                ts = None
                if m:
                    try:
                        ts = dt.datetime.fromisoformat(m.group(1)).timestamp()
                    except Exception:
                        pass
                sessions.append({
                    "id": sid,
                    "title": title[:48],
                    "date_fmt": _fmt_date(ts) if ts else (parts[-2] + " " + parts[-1] if len(parts) >= 2 else "--"),
                    "resume_cmd": f"opencode -s {sid}",
                })
    except Exception:
        pass
    return sessions[:MAX_SCAN]


def scan_kimi() -> list[dict[str, Any]]:
    sessions = []
    for kdir in [HOME / ".kimi-code" / "sessions", HOME / ".kimi" / "sessions"]:
        if kdir.exists():
            for d in sorted(kdir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if d.is_dir() and not d.name.startswith("."):
                    sid = d.name
                    ts = d.stat().st_mtime
                    sessions.append({
                        "id": sid,
                        "title": sid[:32],
                        "date": dt.datetime.fromtimestamp(ts).isoformat(),
                        "date_fmt": _fmt_date(ts),
                        "resume_cmd": f"kimi -S {sid}",
                    })
    sessions.sort(key=lambda x: x.get("date", ""), reverse=True)
    return sessions[:MAX_SCAN]


SCANNERS = {
    "agy": scan_agy,
    "claude": scan_claude,
    "codex": scan_codex,
    "opencode": scan_opencode,
    "kimi": scan_kimi,
}


# ── resume executor ───────────────────────────────────────────────

def _open_terminal(cmd: str, cwd: str | None = None):
    """Open a new terminal window running the command."""
    try:
        if cwd:
            full = f'Set-Location "{cwd}"; {cmd}'
        else:
            full = cmd
        subprocess.Popen(
            ["pwsh", "-NoExit", "-Command", full],
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        return True, ""
    except Exception as e:
        return False, str(e)


@app.post("/api/resume/{tool}/{session_id}")
def api_resume(tool: str, session_id: str):
    commands = {
        "agy":       ("agy",       f"agy --conversation {session_id}", None),
        "claude":    ("claude",    f"claude --resume {session_id}",     None),
        "codex":     ("codex",     f"codex resume {session_id}",        str(BASE)),
        "opencode":  ("opencode",  f"opencode -s {session_id}",         str(BASE)),
        "kimi":      ("kimi",      f"kimi -S {session_id}",             None),
    }
    info = commands.get(tool)
    if not info:
        return JSONResponse({"ok": False, "error": f"Unknown tool: {tool}"}, status_code=400)
    label, cmd, cwd = info
    ok, err = _open_terminal(cmd, cwd)
    if ok:
        return {"ok": True, "tool": label, "sid": session_id, "cmd": cmd}
    return JSONResponse({"ok": False, "error": err}, status_code=500)


# ── log preview (last page of the session) ────────────────────────

def _read_last_lines(path: Path, n: int = 200, max_bytes: int = 2_000_000) -> list[str]:
    """Efficient last-N-lines reader with a byte cap so we don't get stuck
    reading a huge file when individual lines are megabytes long."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            block = 8192
            data = b""
            read_total = 0
            while size > 0 and data.count(b"\n") <= n and read_total < max_bytes:
                seek = max(0, size - block)
                f.seek(seek)
                chunk = f.read(size - seek)
                data = chunk + data
                read_total += len(chunk)
                size = seek
        return data.decode("utf-8", errors="replace").splitlines()[-n:]
    except Exception:
        return []


def _text_from_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
                continue
            if not isinstance(part, dict):
                continue
            t = part.get("type", "")
            if t in ("text", "input_text", "output_text"):
                out.append(part.get("text", ""))
            elif t == "tool_use":
                out.append(f"[tool_use: {part.get('name', '')}]")
            elif t == "tool_result":
                r = part.get("content", "")
                if isinstance(r, list):
                    r = " ".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in r)
                out.append(f"[tool_result] {str(r)[:400]}")
            elif t == "thinking":
                out.append(f"[thinking] {str(part.get('thinking', ''))[:400]}")
            elif t == "reasoning":
                out.append(f"[reasoning] {str(part.get('summary') or part.get('text') or '')[:400]}")
            elif t == "image":
                out.append("[image]")
        return "\n".join(x for x in out if x)
    if isinstance(content, dict):
        return _text_from_content([content])
    return str(content)


def _entry_from_jsonl(j: dict) -> dict | None:
    if not isinstance(j, dict):
        return None
    if "payload" in j and set(j.keys()) <= {"payload", "timestamp"}:
        return None
    role = j.get("type") or j.get("role") or ""
    msg = j.get("message")
    content = None
    if isinstance(msg, dict):
        role = msg.get("role") or role
        content = msg.get("content")
    if content is None:
        content = j.get("content")
    if content is None and "text" in j:
        content = j.get("text")
    text = _text_from_content(content)
    if not text.strip():
        return None
    ts = j.get("timestamp") or j.get("ts") or ""
    if isinstance(ts, (int, float)) and ts > 1_000_000_000:
        try:
            ts = dt.datetime.fromtimestamp(ts if ts < 1e12 else ts / 1000).strftime("%H:%M:%S")
        except Exception:
            ts = str(ts)
    return {"role": str(role) or "log", "text": text[:4000], "ts": str(ts) if ts else ""}


def _parse_jsonl(lines: list[str], max_entries: int = 50) -> list[dict]:
    entries = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            j = json.loads(line)
        except Exception:
            continue
        e = _entry_from_jsonl(j)
        if e:
            entries.append(e)
    return entries[-max_entries:]


def _raw_tail(path: Path, lines: list[str]) -> list[dict]:
    text = "\n".join(lines).strip()
    if not text:
        return []
    return [{"role": "log", "text": text[-6000:], "ts": ""}]


def _find_claude_file(sid: str) -> Path | None:
    for base in [HOME / ".claude" / "projects", HOME / ".claude-work" / "projects"]:
        if not base.exists():
            continue
        for f in base.rglob(f"{sid}.jsonl"):
            return f
    return None


def _find_codex_file(sid: str) -> Path | None:
    cdir = HOME / ".codex" / "sessions"
    if not cdir.exists():
        return None
    for f in cdir.rglob("rollout-*.jsonl"):
        parts = f.stem.split("-")
        stem_sid = "-".join(parts[-5:]) if len(parts) >= 5 else f.stem
        if stem_sid == sid:
            return f
    return None


def _opencode_messages(sid: str) -> list[dict]:
    db = HOME / ".local" / "share" / "opencode" / "opencode.db"
    if not db.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        cur = con.cursor()
        msgs = cur.execute(
            "SELECT id, data FROM message WHERE session_id=? ORDER BY time_created ASC LIMIT 200",
            (sid,)).fetchall()
        parts = cur.execute(
            "SELECT message_id, data FROM part WHERE session_id=? ORDER BY time_created ASC LIMIT 500",
            (sid,)).fetchall()
        con.close()
        by_id: dict[str, dict] = {}
        for mid, raw in msgs:
            try:
                j = json.loads(raw)
            except Exception:
                continue
            role = j.get("role", "?")
            ts = ""
            t = j.get("time") or {}
            if isinstance(t, dict) and t.get("created"):
                try:
                    ts = dt.datetime.fromtimestamp(int(t["created"]) / 1000).strftime("%H:%M:%S")
                except Exception:
                    pass
            by_id[mid] = {"role": role, "ts": ts, "texts": []}
        for mid, raw in parts:
            if mid not in by_id:
                continue
            try:
                j = json.loads(raw)
            except Exception:
                continue
            ptype = j.get("type", "")
            if ptype == "text":
                by_id[mid]["texts"].append(str(j.get("text", "")))
            elif ptype == "tool":
                tool = j.get("tool", "?")
                inp = j.get("state", {}).get("input", {})
                try:
                    inp_s = json.dumps(inp)[:300]
                except Exception:
                    inp_s = str(inp)[:300]
                by_id[mid]["texts"].append(f"[tool:{tool}] {inp_s}")
        entries = []
        for mid, m in by_id.items():
            text = "\n".join(m["texts"]).strip()
            if not text:
                continue
            entries.append({"role": m["role"], "text": text[:4000], "ts": m["ts"]})
        return entries[-50:]
    except Exception:
        return []


def _get_session_entries(tool: str, sid: str, max_entries: int = 50) -> tuple[list[dict], str]:
    """Internal: returns (entries, source_path) or ([], '')."""
    tool = (tool or "").lower()
    if tool == "claude":
        f = _find_claude_file(sid)
        if f:
            entries = _parse_jsonl(_read_last_lines(f, 300), max_entries)
            if not entries:
                entries = _raw_tail(f, _read_last_lines(f, 100))
            return entries, str(f)
    elif tool == "codex":
        f = _find_codex_file(sid)
        if f:
            entries = _parse_jsonl(_read_last_lines(f, 300), max_entries)
            if not entries:
                entries = _raw_tail(f, _read_last_lines(f, 100))
            return entries, str(f)
    elif tool == "agy":
        base = HOME / ".gemini" / "antigravity-cli" / "brain" / sid
        if base.exists():
            files = [x for x in base.rglob("*") if x.is_file() and x.suffix.lower() in (".jsonl", ".json", ".txt", ".md", ".log")]
            files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            for f in files:
                lines = _read_last_lines(f, 300)
                entries = _parse_jsonl(lines, max_entries)
                if not entries:
                    entries = _raw_tail(f, lines)
                if entries:
                    return entries, str(f)
    elif tool == "kimi":
        for base_dir in [HOME / ".kimi-code" / "sessions", HOME / ".kimi" / "sessions"]:
            sdir = base_dir / sid
            if sdir.exists():
                files = [x for x in sdir.rglob("*") if x.is_file() and x.suffix.lower() in (".jsonl", ".json", ".txt", ".md", ".log")]
                files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
                for f in files:
                    lines = _read_last_lines(f, 300)
                    entries = _parse_jsonl(lines, max_entries)
                    if not entries:
                        entries = _raw_tail(f, lines)
                    if entries:
                        return entries, str(f)
    elif tool == "opencode":
        entries = _opencode_messages(sid)
        if entries:
            return entries, "opencode.db"
    return [], ""


@app.get("/api/logs/{tool}/{session_id}")
def api_logs(tool: str, session_id: str):
    entries, source = _get_session_entries(tool, session_id, max_entries=50)
    if not entries:
        return JSONResponse({"ok": False, "error": f"no log data for {tool}/{session_id}"}, status_code=404)
    return {"ok": True, "tool": tool, "sid": session_id, "source": source, "entries": entries}


@app.get("/api/transcript/{tool}/{session_id}")
def api_transcript(tool: str, session_id: str):
    """Full session transcript as text (uses the editor's session_scanner)."""
    try:
        import session_scanner as ss
    except ImportError:
        return JSONResponse({"ok": False, "error": "session_scanner not importable"}, status_code=500)
    entry = ss.find_session(tool, session_id)
    if entry is None:
        return JSONResponse({"ok": False, "error": f"session not found: {tool}/{session_id}"}, status_code=404)
    text = ss.extract_transcript(tool, session_id)
    stats = ss.extract_stats(tool, session_id)
    return {"ok": True, "tool": tool, "id": session_id, "title": entry["title"],
            "date": entry["date"], "size": entry["size"], "text": text, "stats": stats}


def _last_two_preview(entries: list[dict]) -> str:
    if not entries:
        return ""
    last = entries[-2:] if len(entries) >= 2 else entries
    parts = []
    for e in last:
        role = (e.get("role") or "?").upper()[:4]
        text = (e.get("text") or "").strip().replace("\n", " ").replace("\r", " ")
        text = re.sub(r"\s+", " ", text)
        if len(text) > 180:
            text = text[:177] + "..."
        parts.append(f"[{role}] {text}")
    return "  ·  ".join(parts)


_preview_cache: dict[str, Any] = {"ts": 0.0, "data": {}}


def _preview_one(tool: str) -> tuple[str, dict]:
    fn = SCANNERS.get(tool)
    if not fn:
        return tool, {"sid": None, "text": ""}
    try:
        sessions = fn()
    except Exception:
        sessions = []
    if not sessions:
        return tool, {"sid": None, "text": ""}
    sid = sessions[0]["id"]
    try:
        entries, _ = _get_session_entries(tool, sid, max_entries=6)
    except Exception:
        entries = []
    return tool, {"sid": sid, "text": _last_two_preview(entries) or "(no readable content)"}


@app.get("/api/preview")
def api_preview():
    """Return last-2-message preview for each provider's most recent session.
    Runs the 5 tools in parallel and caches results for 20s."""
    now = time.time()
    if _preview_cache["data"] and now - _preview_cache["ts"] < 20:
        return _preview_cache["data"]
    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        for tool, result in pool.map(_preview_one, list(SCANNERS.keys())):
            out[tool] = result
    _preview_cache["ts"] = now
    _preview_cache["data"] = out
    return out


# ── sessions API ──────────────────────────────────────────────────

@app.get("/api/sessions")
def get_sessions(
    tool: str = Query("all", description="Tool name or 'all'"),
    limit: int = Query(0, description="Rows per tool. 0=auto (5 for all, 30 for single)"),
):
    if tool == "all":
        n = limit if limit > 0 else 5
        n = min(max(n, 1), MAX_SCAN)
        return {k: fn()[:n] for k, fn in SCANNERS.items()}
    if tool in SCANNERS:
        n = limit if limit > 0 else 30
        n = min(max(n, 1), MAX_SCAN)
        return {tool: SCANNERS[tool]()[:n]}
    return {"error": f"Unknown tool: {tool}"}


# ── boot autolaunch (Windows Task Scheduler) ──────────────────────

def _find_pythonw() -> str:
    exe = sys.executable
    pyw = Path(exe).with_name("pythonw.exe")
    if pyw.exists():
        return str(pyw)
    return exe


def _vbs_content() -> str:
    py = _find_pythonw()
    return (
        "' ResumeDashboard - auto-start at logon (managed by dashboard)\r\n"
        "Dim shell\r\n"
        "Set shell = CreateObject(\"WScript.Shell\")\r\n"
        f"shell.Run \"\"\"{py}\"\"\" & \" -u \"\"{SCRIPT_PATH}\"\"\", 0, False\r\n"
        "WScript.Sleep 5000\r\n"
        "shell.Run \"http://localhost:8765/\", 1, False\r\n"
    )


@app.get("/api/boot/status")
def api_boot_status():
    """A shortcut in the user's Startup folder is the no-elevation path
    to run-at-logon on Windows. Task Scheduler needs UAC on this box."""
    enabled = False
    if STARTUP_VBS.exists():
        try:
            text = STARTUP_VBS.read_text(encoding="utf-8", errors="replace")
            enabled = str(SCRIPT_PATH) in text
        except Exception:
            enabled = STARTUP_VBS.exists()
    return {"enabled": enabled, "task": "Startup/ResumeDashboard.vbs", "path": str(STARTUP_VBS)}


@app.post("/api/boot/enable")
def api_boot_enable():
    try:
        STARTUP_DIR.mkdir(parents=True, exist_ok=True)
        STARTUP_VBS.write_text(_vbs_content(), encoding="utf-8")
        return {"ok": True, "enabled": True, "path": str(STARTUP_VBS)}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


@app.post("/api/boot/disable")
def api_boot_disable():
    try:
        if STARTUP_VBS.exists():
            STARTUP_VBS.unlink()
        return {"ok": True, "enabled": False}
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


# ── dashboard HTML ────────────────────────────────────────────────

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<meta http-equiv="Expires" content="0">
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' rx='4' fill='%2300f0ff'/><text x='16' y='22' text-anchor='middle' font-size='18' fill='%2305080f' font-weight='bold'>R</text></svg>">
<title>RESUME DASHBOARD</title>
<style>
  :root {
    --bg: #060110;
    --panel: #0e0119;
    --border: #22083a;
    --text: #ede0ff;
    --muted: #7a4bb0;
    --cyan: #00f0ff;
    --green: #00ff9d;
    --amber: #ffb000;
    --red: #ff2a55;
    --pink: #ff2d8a;
    --purple: #7c1bd1;
    --purple-hi: #9634e8;
    --gold: #ffd700;
    --hotpink: #ff1493;
    --lime: #32ff7e;
    --orange: #ff6348;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  html { overflow-y: scroll; scrollbar-width: auto; }
  body {
    background:
      radial-gradient(1200px 700px at 8% -8%, rgba(0,240,255,0.06), transparent 60%),
      radial-gradient(1000px 600px at 108% 108%, rgba(255,45,138,0.05), transparent 60%),
      var(--bg);
    color: var(--text);
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    padding: 30px;
    min-height: 100vh;
    overflow-y: scroll;
    font-size: 20px;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
    text-rendering: optimizeLegibility;
    font-feature-settings: "ss01", "cv01", "calt" 1, "liga" 1;
  }
  ::-webkit-scrollbar { width: 10px; }
  ::-webkit-scrollbar-track { background: var(--bg); }
  ::-webkit-scrollbar-thumb { background: var(--border); border-radius: 5px; }
  ::-webkit-scrollbar-thumb:hover { background: var(--muted); }
  .mono { font-family: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', 'Consolas', monospace; }

  .header {
    display: flex; justify-content: space-between; align-items: center;
    border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 24px;
    background: linear-gradient(90deg, rgba(0,240,255,0.05) 0%, transparent 50%, rgba(255,45,138,0.05) 100%);
    margin: -30px -30px 30px -30px; padding: 30px 30px 20px 30px;
  }
  .header h1 {
    font-size: 38px; font-weight: 800; letter-spacing: 1.5px;
    background: linear-gradient(135deg, var(--cyan), var(--pink));
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    text-shadow: 0 0 14px rgba(0,240,255,0.28);
    text-rendering: geometricPrecision;
  }
  .header .subtitle { font-size: 15px; color: var(--muted); margin-top: 4px; letter-spacing: 0.3px; }
  .header-controls { display: flex; gap: 8px; align-items: center; }
  .header-right { text-align: right; }
  .btn {
    background: rgba(255,255,255,0.03); border: 1px solid var(--border); color: var(--text);
    padding: 9px 20px; cursor: pointer; font-family: inherit; font-size: 15px;
    transition: all .15s; border-radius: 6px; letter-spacing: 0.5px;
  }
  .btn:hover { border-color: var(--cyan); color: var(--cyan); background: rgba(0,240,255,0.06); }
  .btn.primary { border-color: var(--cyan); color: var(--cyan); }
  .btn.primary:hover { background: var(--cyan); color: var(--bg); }
  .btn.boot { border-color: var(--gold); color: var(--gold); }
  .btn.boot:hover { background: var(--gold); color: var(--bg); }
  .btn.boot.on {
    background: linear-gradient(135deg, var(--gold), var(--hotpink));
    color: #000; border-color: transparent;
    box-shadow: 0 0 22px rgba(255,215,0,0.35);
  }

  .grid {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 20px; margin-bottom: 30px;
  }
  @media (max-width: 1200px) { .grid { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 700px) { .grid { grid-template-columns: 1fr; } }
  .grid.single { grid-template-columns: 1fr; }

  .panel {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 20px; transition: border-color .25s, box-shadow .25s;
    display: flex; flex-direction: column; min-height: 240px;
  }
  .panel:hover { box-shadow: 0 0 30px rgba(0,240,255,0.05); }
  .panel.agy      { border-left: 3px solid var(--cyan);      --pc: var(--cyan); }
  .panel.claude   { border-left: 3px solid var(--purple);    --pc: var(--purple); }
  .panel.codex    { border-left: 3px solid var(--green);     --pc: var(--green); }
  .panel.opencode { border-left: 3px solid var(--amber);     --pc: var(--amber); }
  .panel.kimi     { border-left: 3px solid var(--pink);      --pc: var(--pink); }

  .panel-title {
    font-size: 15px; font-weight: 700; letter-spacing: 1.8px; text-transform: uppercase;
    margin-bottom: 16px; display: flex; justify-content: space-between; align-items: center;
    padding-bottom: 10px; border-bottom: 1px solid rgba(255,255,255,0.05);
    text-rendering: geometricPrecision;
  }
  .panel-title .count {
    font-size: 12px; color: var(--muted); font-weight: 400;
    background: rgba(255,255,255,0.04); padding: 2px 10px; border-radius: 10px;
  }
  .panel-title .hint {
    font-size: 10px; font-weight: 400; text-transform: none; letter-spacing: 0;
    color: var(--muted); opacity: 0.5;
    margin-left: 6px;
  }

  .session-list { flex: 1; display: flex; flex-direction: column; gap: 8px; }

  /* every row = bright gold/pink glow */
  .session-row {
    padding: 12px 12px; border-radius: 8px;
    transition: background .18s, box-shadow .18s, border-color .18s;
    display: flex; align-items: center; gap: 8px; min-height: 22px;
    background: linear-gradient(135deg, rgba(255,215,0,0.13) 0%, rgba(255,20,147,0.08) 100%);
    border: 1px solid rgba(255,215,0,0.28);
    box-shadow: 0 0 18px rgba(255,215,0,0.06);
  }
  .session-row:hover {
    background: linear-gradient(135deg, rgba(255,215,0,0.19) 0%, rgba(255,20,147,0.12) 100%);
    border-color: rgba(255,215,0,0.45);
    box-shadow: 0 0 24px rgba(255,215,0,0.12);
  }

  /* the default-selected (first) row = brightest */
  .session-row.selected {
    background: linear-gradient(135deg, rgba(255,215,0,0.28) 0%, rgba(255,20,147,0.20) 100%);
    border: 1.5px solid rgba(255,215,0,0.75);
    box-shadow: 0 0 32px rgba(255,215,0,0.24), inset 0 0 14px rgba(255,215,0,0.10);
  }
  .session-row.selected .session-date { color: var(--gold); font-weight: 700; }
  .session-row .session-date { color: rgba(255,215,0,0.85); }

  .session-date {
    font-size: 13px; min-width: 120px;
    font-family: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', 'Consolas', monospace;
  }
  .session-title-link {
    flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    font-size: 15px; font-weight: 600; cursor: pointer;
    font-family: 'Cascadia Code','Fira Code',monospace;
    color: var(--text); transition: color .15s;
    text-rendering: geometricPrecision;
  }
  .session-title-link:hover { color: var(--gold); text-decoration: underline; }
  .session-id-mini {
    font-size: 11px; color: var(--muted); margin: 0 4px;
    font-family: 'Cascadia Code','Fira Code',monospace;
  }

  .play-btn {
    font-size: 18px; cursor: pointer; padding: 4px 12px; border: none; border-radius: 4px;
    background: transparent; color: var(--gold);
    transition: all .2s; flex-shrink: 0; line-height: 1; font-family: inherit;
  }
  .play-btn:hover { color: var(--bg); background: var(--gold); transform: scale(1.15); }
  .play-btn:active { transform: scale(0.92); }
  .play-btn.sending { color: var(--amber); background: rgba(255,176,0,0.12); animation: pulse 0.6s infinite; }
  .play-btn.done { color: var(--bg); background: var(--green); }
  .play-btn.fail { color: var(--bg); background: var(--red); }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.4; } }
  .empty { color: var(--muted); font-size: 14px; padding: 24px 10px; text-align: center; letter-spacing: 0.5px; }

  .section-title {
    font-size: 14px; font-weight: 700; letter-spacing: 2px; text-transform: uppercase;
    color: var(--muted); margin-bottom: 14px; display: flex; align-items: center; gap: 10px;
    text-rendering: geometricPrecision;
  }
  .section-title::after {
    content: ''; flex: 1; height: 1px; background: linear-gradient(90deg, var(--border), transparent);
  }

  /* selected-session preview list (replaces the old play log) */
  .preview-list {
    display: flex; flex-direction: column; gap: 6px; margin-bottom: 28px;
  }
  .preview-row {
    display: flex; gap: 14px; align-items: center;
    padding: 12px 16px; border-radius: 8px;
    background: rgba(255,255,255,0.02);
    border-left: 3px solid var(--pc, var(--border));
    font-family: 'Cascadia Code','Fira Code',monospace; font-size: 13.5px;
  }
  .preview-row.agy      { --pc: var(--cyan); }
  .preview-row.claude   { --pc: var(--purple-hi); }
  .preview-row.codex    { --pc: var(--green); }
  .preview-row.opencode { --pc: var(--amber); }
  .preview-row.kimi     { --pc: var(--pink); }
  .preview-tag {
    font-weight: 700; letter-spacing: 1.2px; text-transform: uppercase;
    color: var(--pc, var(--text)); min-width: 92px; font-size: 12px;
  }
  .preview-text {
    color: var(--text); opacity: 0.86; flex: 1;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .preview-empty { color: var(--muted); font-style: italic; opacity: 0.6; }

  .footer-bar {
    display: flex; justify-content: space-between; align-items: center;
    margin-top: 6px; padding-top: 14px; border-top: 1px solid var(--border);
    font-size: 13px; color: var(--muted);
  }

  .toolbar { display: flex; gap: 8px; margin-bottom: 20px; flex-wrap: wrap; align-items: center; }
  .toolbar .label { font-size: 14px; color: var(--muted); letter-spacing: 0.6px; }
  .toolbar .jump-btn {
    background: transparent; border: 1px solid var(--border); color: var(--muted);
    padding: 6px 14px; cursor: pointer; font-size: 13px; border-radius: 4px;
    font-family: inherit; transition: all .15s; letter-spacing: 0.8px;
  }
  .toolbar .jump-btn:hover { border-color: var(--cyan); color: var(--cyan); background: rgba(0,240,255,0.06); }
  .toolbar .jump-btn.active {
    background: var(--cyan); color: var(--bg); border-color: var(--cyan);
    box-shadow: 0 0 16px rgba(0,240,255,0.35); font-weight: 700;
  }

  /* ── session log modal ─────────────────────────────────────── */
  .log-modal-backdrop {
    position: fixed; inset: 0; background: rgba(0,0,0,0.76);
    display: none; align-items: center; justify-content: center;
    z-index: 1000; padding: 40px;
    backdrop-filter: blur(6px);
  }
  .log-modal-backdrop.open { display: flex; }
  .log-modal {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    width: 100%; max-width: 960px; max-height: 88vh;
    display: flex; flex-direction: column;
    box-shadow: 0 20px 80px rgba(0,240,255,0.18);
    border-left: 3px solid var(--pc, var(--cyan));
  }
  .log-modal-header {
    padding: 18px 22px; border-bottom: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: flex-start; gap: 16px;
  }
  .log-modal-title {
    font-size: 14px; font-weight: 700; letter-spacing: 1.8px;
    text-transform: uppercase; color: var(--pc, var(--cyan));
    text-rendering: geometricPrecision;
  }
  .log-modal-sub {
    font-size: 12px; color: var(--muted); margin-top: 4px;
    font-family: 'Cascadia Code','Fira Code',monospace;
    word-break: break-all;
  }
  .log-modal-src {
    font-size: 10px; color: var(--muted); opacity: 0.55; margin-top: 3px;
    font-family: 'Cascadia Code','Fira Code',monospace;
    word-break: break-all;
  }
  .log-close-btn {
    background: transparent; border: 1px solid var(--border);
    color: var(--muted); padding: 6px 14px; border-radius: 4px;
    cursor: pointer; font-family: inherit; font-size: 13px; letter-spacing: 0.5px;
    flex-shrink: 0;
  }
  .log-close-btn:hover { color: var(--red); border-color: var(--red); background: rgba(255,42,85,0.06); }
  .log-modal-body {
    padding: 18px 22px; overflow-y: auto; flex: 1;
    font-family: 'Cascadia Code','Fira Code','JetBrains Mono','Consolas',monospace;
    font-size: 13px; line-height: 1.55;
  }
  .log-modal-body::-webkit-scrollbar { width: 8px; }
  .log-modal-body::-webkit-scrollbar-thumb { background: var(--border); border-radius: 4px; }
  .log-message {
    margin-bottom: 12px; padding: 10px 14px; border-radius: 6px;
    border-left: 2px solid var(--border); background: rgba(255,255,255,0.015);
  }
  .log-message.role-user      { border-left-color: var(--cyan);      background: rgba(0,240,255,0.04); }
  .log-message.role-human     { border-left-color: var(--cyan);      background: rgba(0,240,255,0.04); }
  .log-message.role-assistant { border-left-color: var(--purple-hi); background: rgba(124,27,209,0.06); }
  .log-message.role-model     { border-left-color: var(--purple-hi); background: rgba(124,27,209,0.06); }
  .log-message.role-tool      { border-left-color: var(--amber);     background: rgba(255,176,0,0.03); }
  .log-message.role-system    { border-left-color: var(--muted); }
  .log-message.role-log       { border-left-color: var(--muted); }
  .log-role {
    font-size: 10px; font-weight: 700; letter-spacing: 1.4px; text-transform: uppercase;
    color: var(--muted); margin-bottom: 6px;
  }
  .log-message.role-user      .log-role,
  .log-message.role-human     .log-role { color: var(--cyan); }
  .log-message.role-assistant .log-role,
  .log-message.role-model     .log-role { color: var(--purple-hi); }
  .log-message.role-tool      .log-role { color: var(--amber); }
  .log-text {
    white-space: pre-wrap; word-break: break-word; color: var(--text);
    font-family: 'Cascadia Code','Fira Code','JetBrains Mono','Consolas',monospace;
    font-size: 13px;
  }
  .log-loading, .log-empty {
    text-align: center; color: var(--muted); padding: 60px 20px;
    font-family: 'Cascadia Code','Fira Code',monospace; font-size: 13px;
  }
  .log-empty.err { color: var(--red); }
</style>
</head>
<body>
<div class="header">
  <div>
    <h1 class="mono">RESUME DASHBOARD</h1>
    <div class="subtitle">click the session <b>title</b> to preview its last page &middot; click <span style="color:var(--gold)">&#9654;</span> to resume in a new terminal</div>
  </div>
  <div class="header-right">
    <div style="display:flex;gap:8px;align-items:center">
      <button class="btn boot" id="boot-btn" onclick="toggleBoot()" title="Install a Startup shortcut so this dashboard opens automatically at logon">&#9654; RUN ON BOOT</button>
      <a href="https://github.com/herochampionai/session-resume" target="_blank" style="text-decoration:none">
        <button class="btn" title="Open GitHub repo">&#128279; GitHub</button>
      </a>
      <button class="btn primary" onclick="refreshAll()">&#8635; REFRESH</button>
      <span class="mono" id="ts" style="font-size:11px;color:var(--muted)"></span>
    </div>
  </div>
</div>

<div class="toolbar">
  <span class="label">FILTER:</span>
  <button class="jump-btn active" data-filter="all" onclick="setFilter('all')">ALL</button>
  <button class="jump-btn" data-filter="agy" onclick="setFilter('agy')">AGY</button>
  <button class="jump-btn" data-filter="claude" onclick="setFilter('claude')">CLAUDE</button>
  <button class="jump-btn" data-filter="codex" onclick="setFilter('codex')">CODEX</button>
  <button class="jump-btn" data-filter="opencode" onclick="setFilter('opencode')">OPENCODE</button>
  <button class="jump-btn" data-filter="kimi" onclick="setFilter('kimi')">KIMI</button>
  <span class="label" id="filter-hint" style="margin-left:10px"></span>
</div>

<div class="grid" id="sessions-grid"></div>

<div class="section-title">SELECTED SESSIONS &middot; LAST 2 LINES</div>
<div class="preview-list" id="preview-list"></div>

<div class="footer-bar">
  <span class="mono" id="footer-ts"></span>
  <span class="mono" id="boot-status" style="font-size:11px"></span>
</div>

<!-- session log modal -->
<div class="log-modal-backdrop" id="log-modal" onclick="handleBackdropClick(event)">
  <div class="log-modal" id="log-modal-inner">
    <div class="log-modal-header">
      <div style="min-width:0;flex:1">
        <div class="log-modal-title" id="log-modal-title">SESSION LOG</div>
        <div class="log-modal-sub" id="log-modal-sub"></div>
        <div class="log-modal-src" id="log-modal-src"></div>
      </div>
      <button class="log-close-btn" onclick="closeLogModal()">&#10005; close</button>
    </div>
    <div class="log-modal-body" id="log-modal-body">
      <div class="log-loading">loading...</div>
    </div>
  </div>
</div>

<script>
const LABELS = {
  agy: 'Antigravity',
  claude: 'Claude Code',
  codex: 'Codex CLI',
  opencode: 'OpenCode',
  kimi: 'Kimi Code',
};
const ACCENTS = {
  agy: '#00f0ff', claude: '#9634e8', codex: '#00ff9d',
  opencode: '#ffb000', kimi: '#ff2d8a',
};
const TOOL_KEYS = ['agy','claude','codex','opencode','kimi'];

let currentFilter = 'all';

function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function attrEscape(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function setFilter(tool) {
  currentFilter = tool;
  document.querySelectorAll('.jump-btn').forEach(function(b) {
    b.classList.toggle('active', b.dataset.filter === tool);
  });
  document.getElementById('filter-hint').textContent =
    tool === 'all' ? '' : ('showing last 30 sessions for ' + LABELS[tool]);
  loadSessions();
}

async function refreshAll() {
  document.getElementById('ts').textContent = 'loading...';
  await Promise.all([loadSessions(), loadPreviews(), loadBootStatus()]);
  const n = new Date();
  document.getElementById('ts').textContent = n.toLocaleTimeString();
  document.getElementById('footer-ts').textContent = 'sync: ' + n.toLocaleString();
}

async function loadSessions() {
  try {
    const url = currentFilter === 'all'
      ? '/api/sessions?limit=5'
      : '/api/sessions?tool=' + currentFilter + '&limit=30';
    const r = await fetch(url);
    const data = await r.json();
    const grid = document.getElementById('sessions-grid');
    grid.innerHTML = '';
    grid.classList.toggle('single', currentFilter !== 'all');

    const tools = currentFilter === 'all' ? TOOL_KEYS : [currentFilter];

    for (const tool of tools) {
      const sessions = data[tool] || [];
      const accent = ACCENTS[tool] || '#00f0ff';
      const panel = document.createElement('div');
      panel.className = 'panel ' + tool;
      panel.id = 'p-' + tool;

      let rows = '';
      if (sessions.length === 0) {
        rows = '<div class="empty">&#8212; no sessions found &#8212;</div>';
      } else {
        for (let i = 0; i < sessions.length; i++) {
          const s = sessions[i];
          const cls = 'session-row' + (i === 0 ? ' selected' : '');
          const dateFmt = escapeHtml(s.date_fmt || '--');
          const rawId = s.id || '';
          const title = s.title || rawId.slice(0, 36);
          const displayId = rawId.length > 24 ? rawId.slice(0, 22) + '..' : rawId;
          rows += '<div class="' + cls + '">' +
            '<span class="session-date">' + dateFmt + '</span>' +
            '<span class="session-title-link" ' +
                'data-tool="' + attrEscape(tool) + '" ' +
                'data-sid="' + attrEscape(rawId) + '" ' +
                'data-title="' + attrEscape(title) + '" ' +
                'title="Click to view last page of this session\'s log">' +
                escapeHtml(title) + '</span>' +
            '<span class="session-id-mini" title="' + attrEscape(rawId) + '">' + escapeHtml(displayId) + '</span>' +
            '<button class="play-btn" ' +
                'data-action="resume" ' +
                'data-tool="' + attrEscape(tool) + '" ' +
                'data-sid="' + attrEscape(rawId) + '" ' +
                'title="Resume session">&#9655;</button>' +
          '</div>';
        }
      }

      panel.innerHTML = '<div class="panel-title" style="color:' + accent + '">' +
        LABELS[tool] + '<span class="hint">sessions</span>' +
        '<span class="count">' + sessions.length + '</span>' +
        '</div><div class="session-list">' + rows + '</div>';
      grid.appendChild(panel);
    }
  } catch (e) {
    document.getElementById('sessions-grid').innerHTML =
      '<div style="color:var(--red);padding:20px">Error: ' + escapeHtml(e.message) + '</div>';
  }
}

// event delegation for row actions
document.getElementById('sessions-grid').addEventListener('click', function(ev) {
  const playBtn = ev.target.closest('[data-action="resume"]');
  if (playBtn) {
    ev.stopPropagation();
    return playResume(playBtn.dataset.tool, playBtn.dataset.sid, playBtn);
  }
  const titleLink = ev.target.closest('.session-title-link');
  if (titleLink) {
    ev.stopPropagation();
    return openLogModal(titleLink.dataset.tool, titleLink.dataset.sid, titleLink.dataset.title);
  }
});

async function playResume(tool, sid, btn) {
  btn.classList.remove('done','fail');
  btn.classList.add('sending');
  btn.textContent = '..';
  try {
    const r = await fetch('/api/resume/' + tool + '/' + encodeURIComponent(sid), { method: 'POST' });
    const data = await r.json();
    if (data.ok) {
      btn.classList.remove('sending');
      btn.classList.add('done');
      btn.textContent = 'OK';
      setTimeout(() => { btn.innerHTML = '&#9654;'; btn.classList.remove('done'); }, 1500);
    } else {
      throw new Error(data.error || 'unknown');
    }
  } catch (e) {
    btn.classList.remove('sending');
    btn.classList.add('fail');
    btn.textContent = '!!';
    setTimeout(() => { btn.innerHTML = '&#9654;'; btn.classList.remove('fail'); }, 2000);
  }
}

// ── selected-session previews ──────────────────────────────────

async function loadPreviews() {
  const list = document.getElementById('preview-list');
  list.innerHTML = TOOL_KEYS.map(function(t) {
    return '<div class="preview-row ' + t + '"><span class="preview-tag">' +
      LABELS[t] + '</span><span class="preview-text preview-empty">loading…</span></div>';
  }).join('');
  try {
    const r = await fetch('/api/preview');
    const data = await r.json();
    list.innerHTML = TOOL_KEYS.map(function(t) {
      const p = data[t] || {};
      const text = p.text || '(no session)';
      const cls = p.text ? 'preview-text' : 'preview-text preview-empty';
      return '<div class="preview-row ' + t + '">' +
        '<span class="preview-tag">' + LABELS[t] + '</span>' +
        '<span class="' + cls + '" title="' + attrEscape(text) + '">' + escapeHtml(text) + '</span>' +
      '</div>';
    }).join('');
  } catch (e) {
    list.innerHTML = '<div class="preview-row"><span class="preview-text preview-empty">error: ' +
      escapeHtml(e.message) + '</span></div>';
  }
}

// ── boot autolaunch ───────────────────────────────────────────

async function loadBootStatus() {
  try {
    const r = await fetch('/api/boot/status');
    const d = await r.json();
    const btn = document.getElementById('boot-btn');
    const status = document.getElementById('boot-status');
    if (d.enabled) {
      btn.classList.add('on');
      btn.innerHTML = '&#9679; ON BOOT';
      btn.title = 'Startup shortcut installed at ' + (d.path || d.task) + '. Click to disable.';
      status.textContent = 'autolaunch: ENABLED (' + d.task + ')';
    } else {
      btn.classList.remove('on');
      btn.innerHTML = '&#9654; RUN ON BOOT';
      btn.title = 'Install a Startup shortcut so this dashboard opens automatically at logon';
      status.textContent = 'autolaunch: disabled';
    }
  } catch (e) {}
}

async function toggleBoot() {
  const btn = document.getElementById('boot-btn');
  const isOn = btn.classList.contains('on');
  const label = btn.innerHTML;
  btn.innerHTML = '...';
  btn.disabled = true;
  try {
    const r = await fetch('/api/boot/' + (isOn ? 'disable' : 'enable'), { method: 'POST' });
    const d = await r.json();
    if (!d.ok && !d.enabled) {
      alert('Failed: ' + (d.error || 'unknown'));
    }
  } catch (e) {
    alert('Error: ' + e.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = label;
    loadBootStatus();
  }
}

// ── session log modal ─────────────────────────────────────────

async function openLogModal(tool, sid, title) {
  const modal = document.getElementById('log-modal');
  const inner = document.getElementById('log-modal-inner');
  const body = document.getElementById('log-modal-body');
  const accent = ACCENTS[tool] || 'var(--cyan)';
  inner.style.setProperty('--pc', accent);
  document.getElementById('log-modal-title').textContent =
    'SESSION LOG · ' + (LABELS[tool] || tool).toUpperCase();
  document.getElementById('log-modal-title').style.color = accent;
  document.getElementById('log-modal-sub').textContent = (title || '') + '  ·  ' + sid;
  document.getElementById('log-modal-src').textContent = '';
  body.innerHTML = '<div class="log-loading">loading last page of session…</div>';
  modal.classList.add('open');
  try {
    const r = await fetch('/api/logs/' + tool + '/' + encodeURIComponent(sid));
    const data = await r.json();
    if (!data.ok) {
      body.innerHTML = '<div class="log-empty err">' + escapeHtml(data.error || 'unknown error') + '</div>';
      return;
    }
    if (data.source) {
      document.getElementById('log-modal-src').textContent = 'source: ' + data.source;
    }
    const entries = data.entries || [];
    if (entries.length === 0) {
      body.innerHTML = '<div class="log-empty">&#8212; no log entries found &#8212;</div>';
      return;
    }
    body.innerHTML = entries.map(function(e) {
      const roleRaw = (e.role || 'log').toLowerCase();
      const known = ['user','human','assistant','model','tool','system','log'];
      const roleCls = 'role-' + (known.includes(roleRaw) ? roleRaw : 'log');
      const tsPart = e.ts ? ' · ' + escapeHtml(e.ts) : '';
      return '<div class="log-message ' + roleCls + '">' +
        '<div class="log-role">' + escapeHtml(roleRaw) + tsPart + '</div>' +
        '<div class="log-text">' + escapeHtml(e.text || '') + '</div>' +
      '</div>';
    }).join('');
    body.scrollTop = body.scrollHeight;
  } catch (err) {
    body.innerHTML = '<div class="log-empty err">error: ' + escapeHtml(err.message) + '</div>';
  }
}

function closeLogModal() {
  document.getElementById('log-modal').classList.remove('open');
}
function handleBackdropClick(ev) {
  if (ev.target.id === 'log-modal') closeLogModal();
}
document.addEventListener('keydown', function(ev) {
  if (ev.key === 'Escape') closeLogModal();
});

setInterval(loadPreviews, 15000);
refreshAll();
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return DASHBOARD_HTML


if __name__ == "__main__":
    print("=" * 42)
    print("  RESUME DASHBOARD v4")
    print("  http://localhost:8765")
    print("")
    print("  > one-click session resume")
    print("  * 5 per tool · 30 when filtered")
    print("  > gold-lit rows · brightest = selected")
    print("  > click title to preview last page")
    print("  > run-on-boot via Startup shortcut (no elevation needed)")
    print("=" * 42)
    uvicorn.run(app, host="0.0.0.0", port=8765)
