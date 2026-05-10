"""
Skill #5 — Context Mode

Keeps garbage out of your context window.
  - Compressor: A 56KB Playwright snapshot → 299 bytes of essential info
  - EventTracker: Records every agent action to a local SQLite database
  - Resumption: When Claude compacts, it picks up exactly where it left off

The key insight: most context is noise. Logs, stack traces, HTML, JSON blobs —
Claude only needs the signal. Context Mode extracts the signal and discards the rest.
"""

from __future__ import annotations

import json
import re
import sqlite3
import textwrap
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import anthropic

MODEL = "claude-opus-4-7"
MAX_TOKENS = 2048

# ── Compression profiles ──────────────────────────────────────────────────────

_PROFILES: dict[str, str] = {
    "html": """You are a context compressor for AI agents. Extract ONLY:
- Page title and URL (if present)
- Visible text content (buttons, headings, labels, form fields, links)
- Error messages
- Key data values shown on the page
Discard: CSS, scripts, HTML structure, metadata, comments.
Return as compact plain text. No markdown. Max 300 characters.""",

    "log": """You are a log compressor for AI agents. Extract ONLY:
- Error messages and stack traces (first 3 lines only)
- Warning messages
- The final status/result line
- Any actionable information
Discard: debug logs, timestamps, routine INFO messages, repeated lines.
Return as compact plain text. Max 200 characters.""",

    "json": """You are a JSON compressor for AI agents. Extract ONLY:
- The top-level structure (keys and their types)
- Any error or status fields
- Counts/sizes of arrays
- Key scalar values relevant to the current task
Discard: nested detail, bulk array items (summarize them), long string values.
Return as compact plain text. Max 200 characters.""",

    "diff": """You are a diff compressor for AI agents. Extract ONLY:
- Files changed (list)
- Nature of changes per file (added/removed/modified what)
- Any deleted/added function or class names
Discard: exact line contents, whitespace changes, comment changes.
Return as compact plain text. Max 300 characters.""",

    "shell": """You are a shell output compressor for AI agents. Extract ONLY:
- Exit code or success/failure status
- Error messages (first occurrence only)
- Final summary line (e.g. test results, build status)
- Key counts (e.g. "47 tests passed, 2 failed")
Discard: progress bars, verbose install logs, debug output, repeated lines.
Return as compact plain text. Max 150 characters.""",

    "auto": """You are a context compressor for AI agents.
Identify the content type (HTML/log/JSON/diff/shell/other) and compress accordingly.
Keep ONLY information an AI agent needs to understand what happened and take next action.
Discard everything else. Return compact plain text. Max 300 characters.""",
}


class ContextMode:
    """
    Compress any content type to a fraction of its original size.
    """

    def __init__(self, client: anthropic.Anthropic, verbose: bool = False):
        self.client = client
        self.verbose = verbose

    def compress(self, content: str, content_type: str = "auto") -> str:
        """
        Compress *content* to its essential signal.

        content_type: "html" | "log" | "json" | "diff" | "shell" | "auto"
        """
        original_size = len(content)
        if original_size < 200:
            return content  # Already small enough

        system = _PROFILES.get(content_type, _PROFILES["auto"])

        # Use rule-based compression for very large content first
        if original_size > 10_000:
            content = self._pre_compress(content, content_type)

        response = self.client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": content[:8000]}],
        )

        compressed = ""
        for block in response.content:
            if hasattr(block, "text"):
                compressed = block.text.strip()
                break

        if self.verbose:
            ratio = len(compressed) / original_size * 100
            print(f"  [context] {original_size:,} → {len(compressed)} bytes ({ratio:.1f}%)")

        return compressed or content[:300]

    def _pre_compress(self, content: str, content_type: str) -> str:
        """Rule-based first pass for very large content."""
        if content_type == "html":
            # Strip scripts, styles, HTML tags
            content = re.sub(r"<script[^>]*>.*?</script>", "", content, flags=re.DOTALL)
            content = re.sub(r"<style[^>]*>.*?</style>", "", content, flags=re.DOTALL)
            content = re.sub(r"<[^>]+>", " ", content)
            content = re.sub(r"\s+", " ", content).strip()
        elif content_type == "log":
            # Keep only ERROR, WARN, and last 20 lines
            lines = content.splitlines()
            filtered = [l for l in lines if any(kw in l.upper() for kw in ("ERROR", "WARN", "FAIL", "EXCEPTION"))]
            filtered += lines[-20:]
            content = "\n".join(dict.fromkeys(filtered))  # dedup preserving order
        elif content_type == "json":
            try:
                obj = json.loads(content)
                content = json.dumps(obj, indent=None)[:4000]
            except Exception:
                pass
        return content[:8000]

    def compress_batch(self, items: list[dict]) -> list[str]:
        """
        Compress multiple items in one call.
        Each item: {"content": str, "type": str}
        """
        return [self.compress(item["content"], item.get("type", "auto")) for item in items]


# ── EventTracker ─────────────────────────────────────────────────────────────

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    session   TEXT    NOT NULL,
    ts        TEXT    NOT NULL,
    type      TEXT    NOT NULL,
    agent     TEXT    DEFAULT '',
    summary   TEXT    NOT NULL,
    detail    TEXT    DEFAULT '',
    tags      TEXT    DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_session ON events(session);
CREATE INDEX IF NOT EXISTS idx_type    ON events(type);
"""

_CREATE_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    summary, detail, tags,
    content=events, content_rowid=id
);
CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
    INSERT INTO events_fts(rowid, summary, detail, tags)
    VALUES (new.id, new.summary, new.detail, new.tags);
END;
"""


class EventTracker:
    """
    Records every agent action to SQLite so compaction never loses history.

    On session resume, call restore() to get a compact summary of what happened.
    """

    def __init__(self, db_path: str | Path = ".context_events.db", session: str | None = None):
        self._path = str(Path(db_path).resolve())
        self.session = session or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self._init_db()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(_CREATE_TABLE)
            try:
                conn.executescript(_CREATE_FTS)
            except sqlite3.OperationalError:
                pass  # FTS5 not available on all builds

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def record(
        self,
        type: str,
        summary: str,
        detail: str = "",
        agent: str = "",
        tags: list[str] | None = None,
    ) -> int:
        """Record an event. Returns the row id."""
        with self._conn() as conn:
            cursor = conn.execute(
                "INSERT INTO events (session, ts, type, agent, summary, detail, tags) VALUES (?,?,?,?,?,?,?)",
                (
                    self.session,
                    datetime.now(timezone.utc).isoformat(),
                    type,
                    agent,
                    summary,
                    detail,
                    ",".join(tags or []),
                ),
            )
            return cursor.lastrowid

    def restore(self, last_n: int = 50) -> str:
        """
        Return a compact summary of the last *n* events for context injection.
        Suitable for injecting at the start of a new session.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT ts, type, agent, summary FROM events ORDER BY id DESC LIMIT ?",
                (last_n,),
            ).fetchall()

        if not rows:
            return "(no event history)"

        lines = [f"=== Session history (last {len(rows)} events) ==="]
        for row in reversed(rows):
            ts = row["ts"][:16].replace("T", " ")
            agent = f"[{row['agent']}] " if row["agent"] else ""
            lines.append(f"  {ts}  {row['type']:12s}  {agent}{row['summary']}")
        return "\n".join(lines)

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Full-text search across event history."""
        with self._conn() as conn:
            try:
                rows = conn.execute(
                    """SELECT e.ts, e.type, e.agent, e.summary, e.detail
                       FROM events_fts f JOIN events e ON f.rowid = e.id
                       WHERE events_fts MATCH ? ORDER BY rank LIMIT ?""",
                    (query, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                # Fallback to LIKE search
                rows = conn.execute(
                    "SELECT ts, type, agent, summary, detail FROM events WHERE summary LIKE ? LIMIT ?",
                    (f"%{query}%", limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM events WHERE session=?", (self.session,)).fetchone()[0]
            types = conn.execute(
                "SELECT type, COUNT(*) as n FROM events WHERE session=? GROUP BY type ORDER BY n DESC",
                (self.session,),
            ).fetchall()
        return {"total": total, "by_type": {r["type"]: r["n"] for r in types}}
