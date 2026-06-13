"""
database.py
~~~~~~~~~~~
Lightweight async JSON "database" for session history and candidate reports.

Structure on disk
-----------------
data/
  sessions/
    {session_id}.json   ← list of {"role": "user"|"assistant", "content": "..."}
  reports/
    {session_id}_report.json  ← final candidate report

Why JSON and not SQLite/Postgres?
  This is a prototype. Swapping to a real DB later only requires changing
  load_history() / save_history() — the rest of the app is unaffected.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiofiles

from app.config import settings

# ── Ensure directories exist at import time ────────────────────────────────────
Path(settings.sessions_dir).mkdir(parents=True, exist_ok=True)
Path(settings.reports_dir).mkdir(parents=True, exist_ok=True)


# ── Internal helpers ───────────────────────────────────────────────────────────

def _session_path(session_id: str) -> Path:
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return Path(settings.sessions_dir) / f"{safe}.json"


def _report_path(session_id: str) -> Path:
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
    return Path(settings.reports_dir) / f"{safe}_report.json"


# ── Session history ────────────────────────────────────────────────────────────

async def load_history(session_id: str) -> list[dict[str, str]]:
    """
    Load conversation history for a session.
    Returns an empty list if the session doesn't exist yet.
    Each item: {"role": "user"|"assistant", "content": "..."}
    """
    path = _session_path(session_id)
    if not path.exists():
        return []
    async with aiofiles.open(path, "r", encoding="utf-8") as f:
        raw = await f.read()
    return json.loads(raw)


async def save_history(session_id: str, history: list[dict[str, str]]) -> None:
    """Persist the full conversation history for a session."""
    path = _session_path(session_id)
    async with aiofiles.open(path, "w", encoding="utf-8") as f:
        await f.write(json.dumps(history, ensure_ascii=False, indent=2))


async def append_message(
    session_id: str,
    role: str,
    content: str,
) -> list[dict[str, str]]:
    """
    Append a single message to the session history and persist it.
    Returns the updated history.
    """
    history = await load_history(session_id)
    history.append({"role": role, "content": content})
    await save_history(session_id, history)
    return history


# ── Candidate report ───────────────────────────────────────────────────────────

async def save_report(session_id: str, extra_meta: dict[str, Any] | None = None) -> Path:
    """
    Build and persist a final candidate report from the session history.

    Report schema
    -------------
    {
      "session_id": "...",
      "generated_at": "2026-...",
      "vacancy": "...",           // extracted from metadata if provided
      "exchanges": [              // only user messages — the candidate's answers
        {"question_number": 1, "answer": "..."},
        ...
      ],
      "full_history": [...]       // complete transcript for HR review
    }
    """
    history = await load_history(session_id)

    # Extract candidate answers (user turns, skipping the initial vacancy selection)
    user_turns = [msg["content"] for msg in history if msg["role"] == "user"]

    # Heuristic: first user turn is likely the greeting/vacancy selection,
    # next three are the actual answers.
    answers = user_turns[1:4] if len(user_turns) > 1 else user_turns

    exchanges = [
        {"question_number": i + 1, "answer": ans}
        for i, ans in enumerate(answers)
    ]

    report: dict[str, Any] = {
        "session_id": session_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "vacancy": (extra_meta or {}).get("vacancy", "unknown"),
        "exchanges": exchanges,
        "full_history": history,
    }
    if extra_meta:
        report["meta"] = extra_meta

    path = _report_path(session_id)
    async with aiofiles.open(path, "w", encoding="utf-8") as f:
        await f.write(json.dumps(report, ensure_ascii=False, indent=2))

    return path


async def session_exists(session_id: str) -> bool:
    return _session_path(session_id).exists()


async def list_sessions() -> list[str]:
    """Return all known session IDs (for admin/debug use)."""
    return [
        p.stem
        for p in Path(settings.sessions_dir).glob("*.json")
    ]


async def list_reports() -> list[str]:
    """Return all report filenames."""
    return [
        p.name
        for p in Path(settings.reports_dir).glob("*_report.json")
    ]
