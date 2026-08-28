#!/usr/bin/env python3
"""Resume Dashboard v3 - one-click session resume + inline log preview."""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse
import uvicorn

app = FastAPI(title="Resume Dashboard")

HOME = Path.home()
BASE = Path(__file__).parent

# ── resume history (in-memory play log) ───────────────────────────

play_log: list[dict[str, Any]] = []


def log_play(tool: str, sid: str, status: str, detail: str = ""):
    entry = {
        "ts": dt.datetime.now().isoformat(),
        "ts_fmt": dt.datetime.now().strftime("%H:%M:%S"),
        "tool": tool.upper(),
        "sid": sid,
        "status": status,
        "detail": detail,
    }
    play_log.append(entry)
    if len(play_log) > 50:
        play_log[:] = play_log[-50:]


# ── session scanners ──────────────────────────────────────────────

def _fmt_date(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d,%b %I:%M %p").lstrip("0").replace(" 0", " ")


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
    return sessions[:2]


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
    return sessions[:2]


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
    return sessions[:2]


def scan_opencode() -> list[dict[str, Any]]:
    sessions = []
    try:
        res = subprocess.run(
            "opencode session list -n 6",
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
    return sessions[:2]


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
    sessions.sort(key=lambda x: x["date"], reverse=True)
    return sessions[:2]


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
    scanners = {
        "agy":       ("agy",       f"agy --conversation {session_id}", None),
        "claude":    ("claude",    f"claude --resume {session_id}",     None),
        "codex":     ("codex",     f"codex resume {session_id}",        str(BASE)),
        "opencode":  ("opencode",  f"opencode -s {session_id}",         str(BASE)),
        "kimi":      ("kimi",      f"kimi -S {session_id}",             None),
    }
    info = scanners.get(tool)
    if not info:
        log_play(tool, session_id, "error", "unknown tool")
        return JSONResponse({"ok": False, "error": f"Unknown tool: {tool}"}, status_code=400)

    label, cmd, cwd = info
    ok, err = _open_terminal(cmd, cwd)
    if ok:
        log_play(tool, session_id, "launched", cmd)
        return {"ok": True, "tool": label, "sid": session_id, "cmd": cmd}
    log_play(tool, session_id, "error", err)
    return JSONResponse({"ok": False, "error": err}, status_code=500)


# ── log preview (last page of the session) ────────────────────────

def _read_last_lines(path: Path, n: int = 200) -> list[str]:
    """Efficient last-N-lines reader for potentially large jsonl files."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            block = 8192
            data = b""
            while size > 0 and data.count(b"\n") <= n:
                seek = max(0, size - block)
                f.seek(seek)
                data = f.read(size - seek) + data
                size = seek
        return data.decode("utf-8", errors="replace").splitlines()[-n:]
    except Exception:
        return []


def _text_from_content(content: Any) -> str:
    """Extract plain text from Claude/Codex/Anthropic-style content field."""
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
            if t == "text":
                out.append(part.get("text", ""))
            elif t == "input_text":
                out.append(part.get("text", ""))
            elif t == "output_text":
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
        # single content object
        return _text_from_content([content])
    return str(content)


def _entry_from_jsonl(j: dict) -> dict | None:
    """Try many shapes: Claude Code, Codex, Anthropic API."""
    if not isinstance(j, dict):
        return None
    # codex payload metadata line — skip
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
        entries: list[dict] = []
        # opencode schema shifts over versions; try a few shapes
        for stmt in [
            "SELECT role, content, created_ms FROM message WHERE session_id=? ORDER BY created_ms ASC LIMIT 200",
            "SELECT role, content, created_ms FROM messages WHERE session_id=? ORDER BY created_ms ASC LIMIT 200",
            "SELECT role, text, created_ms FROM message WHERE session_id=? ORDER BY created_ms ASC LIMIT 200",
        ]:
            try:
                cur.execute(stmt, (sid,))
                rows = cur.fetchall()
                if rows:
                    for r in rows:
                        raw = r[1]
                        text = raw
                        try:
                            j = json.loads(raw)
                            text = _text_from_content(j)
                        except Exception:
                            pass
                        ts = ""
                        if len(r) > 2 and r[2]:
                            try:
                                ts = dt.datetime.fromtimestamp(int(r[2]) / 1000).strftime("%H:%M:%S")
                            except Exception:
                                ts = str(r[2])
                        entries.append({"role": str(r[0]), "text": str(text)[:4000], "ts": ts})
                    break
            except sqlite3.OperationalError:
                continue
        con.close()
        return entries[-50:]
    except Exception:
        return []


@app.get("/api/logs/{tool}/{session_id}")
def api_logs(tool: str, session_id: str):
    """Return the last page of a session's conversation for preview."""
    tool = tool.lower()

    if tool == "claude":
        f = _find_claude_file(session_id)
        if not f:
            return JSONResponse({"ok": False, "error": "claude session file not found"}, status_code=404)
        entries = _parse_jsonl(_read_last_lines(f, 300))
        if not entries:
            entries = _raw_tail(f, _read_last_lines(f, 100))
        return {"ok": True, "tool": tool, "sid": session_id, "source": str(f), "entries": entries}

    if tool == "codex":
        f = _find_codex_file(session_id)
        if not f:
            return JSONResponse({"ok": False, "error": "codex rollout file not found"}, status_code=404)
        entries = _parse_jsonl(_read_last_lines(f, 300))
        if not entries:
            entries = _raw_tail(f, _read_last_lines(f, 100))
        return {"ok": True, "tool": tool, "sid": session_id, "source": str(f), "entries": entries}

    if tool == "agy":
        base = HOME / ".gemini" / "antigravity-cli" / "brain" / session_id
        if not base.exists():
            return JSONResponse({"ok": False, "error": "agy session directory not found"}, status_code=404)
        candidates = [x for x in base.rglob("*") if x.is_file() and x.suffix.lower() in (".jsonl", ".json", ".txt", ".md", ".log")]
        candidates.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        for f in candidates:
            lines = _read_last_lines(f, 300)
            entries = _parse_jsonl(lines)
            if not entries:
                entries = _raw_tail(f, lines)
            if entries:
                return {"ok": True, "tool": tool, "sid": session_id, "source": str(f), "entries": entries}
        return JSONResponse({"ok": False, "error": "no readable log files in agy session dir"}, status_code=404)

    if tool == "kimi":
        for base_dir in [HOME / ".kimi-code" / "sessions", HOME / ".kimi" / "sessions"]:
            sdir = base_dir / session_id
            if not sdir.exists():
                continue
            candidates = [x for x in sdir.rglob("*") if x.is_file() and x.suffix.lower() in (".jsonl", ".json", ".txt", ".md", ".log")]
            candidates.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            for f in candidates:
                lines = _read_last_lines(f, 300)
                entries = _parse_jsonl(lines)
                if not entries:
                    entries = _raw_tail(f, lines)
                if entries:
                    return {"ok": True, "tool": tool, "sid": session_id, "source": str(f), "entries": entries}
        return JSONResponse({"ok": False, "error": "kimi session not found"}, status_code=404)

    if tool == "opencode":
        entries = _opencode_messages(session_id)
        if entries:
            return {"ok": True, "tool": tool, "sid": session_id, "source": "opencode.db", "entries": entries}
        return JSONResponse({"ok": False, "error": "no opencode messages found for this session"}, status_code=404)

    return JSONResponse({"ok": False, "error": f"Unknown tool: {tool}"}, status_code=400)


# ── play log ──────────────────────────────────────────────────────

@app.get("/api/log")
def get_log():
    return list(reversed(play_log))


@app.delete("/api/log")
def clear_log():
    play_log.clear()
    return {"ok": True}


# ── sessions API ──────────────────────────────────────────────────

@app.get("/api/sessions")
def get_sessions(tool: str = Query("all", description="Tool name or 'all'")):
    scanners = {
        "agy": scan_agy,
        "claude": scan_claude,
        "codex": scan_codex,
        "opencode": scan_opencode,
        "kimi": scan_kimi,
    }
    if tool == "all":
        return {k: v() for k, v in scanners.items()}
    if tool in scanners:
        return {tool: scanners[tool]()}
    return {"error": f"Unknown tool: {tool}"}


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
    --bg: #080211;
    --panel: #110221;
    --border: #2a0b45;
    --text: #e6d5f7;
    --muted: #6b4099;
    --cyan: #00f0ff;
    --green: #00ff9d;
    --amber: #ffb000;
    --red: #ff2a55;
    --pink: #ff2d8a;
    --purple: #b026ff;
    --gold: #ffd700;
    --hotpink: #ff1493;
    --lime: #32ff7e;
    --orange: #ff6348;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  html { overflow-y: scroll; scrollbar-width: auto; }
  body {
    background: var(--bg);
    color: var(--text);
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    padding: 30px;
    min-height: 100vh;
    overflow-y: scroll;
    font-size: 20px;
  }
  ::-webkit-scrollbar { width: 10px; }
  ::-webkit-scrollbar-track { background: var(--bg); }
  ::-webkit-scrollbar-thumb { background: var(--border); border-radius: 5px; }
  ::-webkit-scrollbar-thumb:hover { background: var(--muted); }
  .mono { font-family: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', 'Consolas', monospace; }

  .header {
    display: flex; justify-content: space-between; align-items: center;
    border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 24px;
    background: linear-gradient(90deg, rgba(0,240,255,0.04) 0%, transparent 50%, rgba(255,45,138,0.04) 100%);
    margin: -30px -30px 30px -30px; padding: 30px 30px 20px 30px;
  }
  .header h1 {
    font-size: 34px; font-weight: 800; letter-spacing: 1px;
    background: linear-gradient(135deg, var(--cyan), var(--pink));
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    text-shadow: 0 0 10px rgba(0,240,255,0.3);
  }
  .header .subtitle { font-size: 16px; color: var(--muted); margin-top: 2px; }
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

  .grid {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 20px; margin-bottom: 30px;
  }
  @media (max-width: 1200px) { .grid { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 700px) { .grid { grid-template-columns: 1fr; } }

  .panel {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 20px; transition: border-color .25s, box-shadow .25s;
    display: flex; flex-direction: column; min-height: 240px;
  }
  .panel:hover { box-shadow: 0 0 30px rgba(0,240,255,0.04); }
  .panel.agy      { border-left: 3px solid var(--cyan);   --pc: var(--cyan); }
  .panel.claude   { border-left: 3px solid var(--purple); --pc: var(--purple); }
  .panel.codex    { border-left: 3px solid var(--green);  --pc: var(--green); }
  .panel.opencode { border-left: 3px solid var(--amber);  --pc: var(--amber); }
  .panel.kimi     { border-left: 3px solid var(--pink);   --pc: var(--pink); }

  .panel-title {
    font-size: 14px; font-weight: 700; letter-spacing: 1.5px; text-transform: uppercase;
    margin-bottom: 16px; display: flex; justify-content: space-between; align-items: center;
    padding-bottom: 10px; border-bottom: 1px solid rgba(255,255,255,0.04);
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

  .session-list { flex: 1; display: flex; flex-direction: column; gap: 4px; }
  .session-row {
    padding: 12px 10px; border-radius: 6px;
    transition: background .15s; border: 1px solid transparent;
    border-bottom: 1px solid rgba(255,255,255,0.05);
    display: flex; align-items: center; gap: 8px; min-height: 20px;
  }
  .session-row:last-child { border-bottom: none; }
  .session-row:hover { background: rgba(255,255,255,0.04); border-color: rgba(255,255,255,0.06); }

  .session-row.latest {
    background: linear-gradient(135deg, rgba(255,215,0,0.08) 0%, rgba(255,20,147,0.05) 100%);
    border: 1px solid rgba(255,215,0,0.2);
    box-shadow: 0 0 20px rgba(255,215,0,0.04);
  }
  .session-row.latest:hover { background: linear-gradient(135deg, rgba(255,215,0,0.12) 0%, rgba(255,20,147,0.08) 100%); }
  .session-row.latest .session-date { color: var(--gold); }

  .session-date {
    font-size: 13px; min-width: 120px;
    font-family: 'Cascadia Code', 'Fira Code', 'JetBrains Mono', 'Consolas', monospace;
    color: var(--muted);
  }
  .session-title-link {
    flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    font-size: 14px; font-weight: 600; cursor: pointer;
    font-family: 'Cascadia Code','Fira Code',monospace;
    color: var(--text); transition: color .15s;
  }
  .session-title-link:hover { color: var(--pc, var(--cyan)); text-decoration: underline; }
  .session-id-mini {
    font-size: 11px; color: var(--muted); margin: 0 4px;
    font-family: 'Cascadia Code','Fira Code',monospace;
  }

  .play-btn {
    font-size: 18px; cursor: pointer; padding: 4px 12px; border: none; border-radius: 4px;
    background: transparent; color: var(--muted);
    transition: all .2s; flex-shrink: 0; line-height: 1; font-family: inherit;
  }
  .play-btn:hover { color: var(--pc, var(--green)); background: rgba(255,255,255,0.06); transform: scale(1.2); }
  .play-btn:active { transform: scale(0.92); }
  .play-btn.sending { color: var(--amber); background: rgba(255,176,0,0.1); animation: pulse 0.6s infinite; }
  .play-btn.done { color: var(--bg); background: var(--green); }
  .play-btn.fail { color: var(--bg); background: var(--red); }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.4; } }
  .empty { color: var(--muted); font-size: 14px; padding: 24px 10px; text-align: center; letter-spacing: 0.5px; }

  .section-title {
    font-size: 14px; font-weight: 700; letter-spacing: 2px; text-transform: uppercase;
    color: var(--muted); margin-bottom: 14px; display: flex; align-items: center; gap: 10px;
  }
  .section-title::after {
    content: ''; flex: 1; height: 1px; background: linear-gradient(90deg, var(--border), transparent);
  }

  .log-section { margin-top: 4px; }
  .log-feed {
    background: #040810; border: 1px solid var(--border); border-radius: 8px;
    padding: 10px; max-height: 180px; overflow-y: auto;
    font-family: 'Cascadia Code', 'Fira Code', monospace; font-size: 14px;
  }
  .log-feed::-webkit-scrollbar { width: 6px; }
  .log-feed::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
  .log-entry {
    display: flex; gap: 12px; padding: 4px 6px; border-radius: 3px;
    border-bottom: 1px solid rgba(255,255,255,0.02);
  }
  .log-entry:last-child { border-bottom: none; }
  .log-ts { color: var(--muted); min-width: 72px; }
  .log-tag { font-weight: 700; min-width: 60px; }
  .log-detail { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
  .log-ok { color: var(--green); }
  .log-error { color: var(--red); }

  .footer-bar {
    display: flex; justify-content: space-between; align-items: center;
    margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--border);
    font-size: 14px; color: var(--muted);
  }
  .footer-bar .clear { cursor: pointer; }
  .footer-bar .clear:hover { color: var(--red); }

  .toolbar { display: flex; gap: 8px; margin-bottom: 20px; flex-wrap: wrap; align-items: center; }
  .toolbar .label { font-size: 14px; color: var(--muted); }
  .toolbar .jump-btn {
    background: transparent; border: 1px solid var(--border); color: var(--muted);
    padding: 5px 12px; cursor: pointer; font-size: 13px; border-radius: 4px;
    font-family: inherit; transition: all .15s;
  }
  .toolbar .jump-btn:hover { border-color: var(--cyan); color: var(--cyan); background: rgba(0,240,255,0.05); }

  /* ── session log modal ─────────────────────────────────────── */
  .log-modal-backdrop {
    position: fixed; inset: 0; background: rgba(0,0,0,0.72);
    display: none; align-items: center; justify-content: center;
    z-index: 1000; padding: 40px;
    backdrop-filter: blur(4px);
  }
  .log-modal-backdrop.open { display: flex; }
  .log-modal {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    width: 100%; max-width: 960px; max-height: 88vh;
    display: flex; flex-direction: column;
    box-shadow: 0 20px 80px rgba(0,240,255,0.15);
    border-left: 3px solid var(--pc, var(--cyan));
  }
  .log-modal-header {
    padding: 18px 22px; border-bottom: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: flex-start; gap: 16px;
  }
  .log-modal-title {
    font-size: 14px; font-weight: 700; letter-spacing: 1.5px;
    text-transform: uppercase; color: var(--pc, var(--cyan));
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
  .log-message.role-user      { border-left-color: var(--cyan);   background: rgba(0,240,255,0.04); }
  .log-message.role-human     { border-left-color: var(--cyan);   background: rgba(0,240,255,0.04); }
  .log-message.role-assistant { border-left-color: var(--purple); background: rgba(176,38,255,0.04); }
  .log-message.role-model     { border-left-color: var(--purple); background: rgba(176,38,255,0.04); }
  .log-message.role-tool      { border-left-color: var(--amber);  background: rgba(255,176,0,0.03); }
  .log-message.role-system    { border-left-color: var(--muted); }
  .log-message.role-log       { border-left-color: var(--muted); }
  .log-role {
    font-size: 10px; font-weight: 700; letter-spacing: 1.2px; text-transform: uppercase;
    color: var(--muted); margin-bottom: 6px;
  }
  .log-message.role-user      .log-role,
  .log-message.role-human     .log-role { color: var(--cyan); }
  .log-message.role-assistant .log-role,
  .log-message.role-model     .log-role { color: var(--purple); }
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
    <div class="subtitle">click the session <b>title</b> to preview its last page &middot; click <span style="color:var(--green)">&#9654;</span> to resume in a new terminal</div>
  </div>
  <div class="header-right">
    <div style="display:flex;gap:8px;align-items:center">
      <a href="https://github.com/herochampionai/session-resume" target="_blank" style="text-decoration:none">
        <button class="btn" title="Open GitHub repo">&#128279; GitHub</button>
      </a>
      <button class="btn primary" onclick="refreshAll()">&#8635; REFRESH</button>
      <span class="mono" id="ts" style="font-size:11px;color:var(--muted)"></span>
    </div>
  </div>
</div>

<div class="toolbar">
  <span class="label">JUMP:</span>
  <button class="jump-btn" onclick="scrollToPanel('p-agy')">AGY</button>
  <button class="jump-btn" onclick="scrollToPanel('p-claude')">CLAUDE</button>
  <button class="jump-btn" onclick="scrollToPanel('p-codex')">CODEX</button>
  <button class="jump-btn" onclick="scrollToPanel('p-opencode')">OPENCODE</button>
  <button class="jump-btn" onclick="scrollToPanel('p-kimi')">KIMI</button>
</div>

<div class="grid" id="sessions-grid"></div>

<div class="section-title">PLAY LOG <span style="font-weight:400;color:var(--muted);font-size:13px">(live)</span></div>
<div class="log-feed" id="log-feed"></div>
<div class="footer-bar">
  <span class="mono" id="footer-ts"></span>
  <span class="clear" onclick="clearLog()">&#10005; clear</span>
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
  agy: '#00f0ff', claude: '#b026ff', codex: '#00ff9d',
  opencode: '#ffb000', kimi: '#ff2d8a',
};
const TOOL_KEYS = ['agy','claude','codex','opencode','kimi'];

function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function attrEscape(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function scrollToPanel(id) {
  const el = document.getElementById(id);
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function refreshAll() {
  document.getElementById('ts').textContent = 'loading...';
  await Promise.all([loadSessions(), loadLog()]);
  const n = new Date();
  document.getElementById('ts').textContent = n.toLocaleTimeString();
  document.getElementById('footer-ts').textContent = 'sync: ' + n.toLocaleString();
}

async function loadSessions() {
  try {
    const r = await fetch('/api/sessions');
    const data = await r.json();
    const grid = document.getElementById('sessions-grid');
    grid.innerHTML = '';

    for (const tool of TOOL_KEYS) {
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
          const cls = i === 0 ? 'session-row latest' : 'session-row';
          const dateFmt = escapeHtml(s.date_fmt || '--');
          const rawId = s.id || '';
          const title = s.title || rawId.slice(0, 36);
          const displayId = rawId.length > 24 ? rawId.slice(0, 22) + '..' : rawId;
          rows += '<div class="' + cls + '" style="--pc:' + accent + '">' +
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
                'title="Resume session" style="--pc:' + accent + '">&#9655;</button>' +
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

// event delegation for row actions (avoids inline-quote escaping issues)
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
  loadLog();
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

// ── play log feed ─────────────────────────────────────────────

async function loadLog() {
  try {
    const r = await fetch('/api/log');
    const entries = await r.json();
    const feed = document.getElementById('log-feed');
    feed.innerHTML = entries.map(function(e) {
      return '<div class="log-entry">' +
        '<span class="log-ts">' + escapeHtml(e.ts_fmt) + '</span>' +
        '<span class="log-tag ' + (e.status === 'launched' ? 'log-ok' : 'log-error') + '">' + escapeHtml(e.tool) + '</span>' +
        '<span class="log-detail">' + escapeHtml(e.detail || e.sid) + '</span></div>';
    }).join('');
    feed.scrollTop = feed.scrollHeight;
  } catch (e) {}
}

function clearLog() {
  fetch('/api/log', { method: 'DELETE' }).then(loadLog).catch(function(){});
}

setInterval(loadLog, 3000);
refreshAll();
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return DASHBOARD_HTML


if __name__ == "__main__":
    print("=" * 42)
    print("  RESUME DASHBOARD v3")
    print("  http://localhost:8765")
    print("")
    print("  > one-click session resume")
    print("  * most recent session highlighted")
    print("  > click title to preview last page")
    print("  > live play log")
    print("=" * 42)
    uvicorn.run(app, host="0.0.0.0", port=8765)
