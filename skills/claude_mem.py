"""
Skill #6 — Claude Mem

Carries knowledge across sessions. Auto-captures file edits, decisions, and bug fixes.
Stores them in a local SQLite database with full-text search.
New sessions get relevant context injected automatically.

Memory types:
  decision    — architectural or design choices ("chose PostgreSQL over MySQL because...")
  bug_fix     — bugs found and how they were fixed
  file_edit   — significant code changes with rationale
  learning    — things Claude discovered about the codebase
  preference  — user preferences and working style
  task        — completed tasks with outcomes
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

_MEM_TYPES = ("decision", "bug_fix", "file_edit", "learning", "preference", "task")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    type       TEXT    NOT NULL,
    project    TEXT    DEFAULT '',
    summary    TEXT    NOT NULL,
    detail     TEXT    DEFAULT '',
    tags       TEXT    DEFAULT '',
    importance INTEGER DEFAULT 5,
    created_at TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    access_count INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_type    ON memories(type);
CREATE INDEX IF NOT EXISTS idx_project ON memories(project);
CREATE INDEX IF NOT EXISTS idx_importance ON memories(importance DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    summary, detail, tags,
    content=memories, content_rowid=id
);
CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, summary, detail, tags)
    VALUES (new.id, new.summary, new.detail, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS mem_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, summary, detail, tags)
    VALUES ('delete', old.id, old.summary, old.detail, old.tags);
    INSERT INTO memories_fts(rowid, summary, detail, tags)
    VALUES (new.id, new.summary, new.detail, new.tags);
END;
"""

_CAPTURE_PROMPT = """You are an AI memory system. Given a piece of information, extract structured memories from it.

Return JSON:
{
  "memories": [
    {
      "type": "decision|bug_fix|file_edit|learning|preference|task",
      "summary": "One clear sentence. Start with an action verb.",
      "detail": "Optional: extra context, reasoning, or code snippet (max 500 chars)",
      "tags": ["tag1", "tag2"],
      "importance": <1-10>
    }
  ]
}

importance scale:
  9-10 = critical architectural decisions, serious bugs, fundamental learnings
  7-8  = important design choices, significant bugs, useful patterns
  5-6  = routine decisions, minor bugs, helpful notes
  1-4  = preferences, style choices, trivial items

Capture only things that would help a future agent working on the same codebase.
If nothing memory-worthy, return {"memories": []}."""

_INJECT_PROMPT = """You are an AI memory retrieval system. Given a new task and a list of stored memories,
select the most relevant memories to inject as context.

Return JSON:
{
  "selected_ids": [<id1>, <id2>, ...],
  "context_block": "A concise paragraph (max 400 chars) summarizing relevant past context for this task."
}

Select at most 5 memories. Prefer high importance and direct relevance."""


class ClaudeMem:
    """
    Persistent, searchable cross-session memory for Claude agents.

    Usage:
        mem = ClaudeMem(project="my-app")
        mem.capture("Decided to use Redis for caching because PostgreSQL was too slow")
        context = mem.inject_context("add a new cache layer for user sessions")
    """

    def __init__(
        self,
        db_path: str | Path = ".claude_mem.db",
        project: str = "",
        client: anthropic.Anthropic | None = None,
        verbose: bool = False,
    ):
        self._path = str(Path(db_path).resolve())
        self.project = project
        self.client = client
        self.verbose = verbose
        self._init_db()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    # ── Write ─────────────────────────────────────────────────────────────────

    def store(
        self,
        type: str,
        summary: str,
        detail: str = "",
        tags: list[str] | None = None,
        importance: int = 5,
    ) -> int:
        """Manually store a memory. Returns the memory id."""
        if type not in _MEM_TYPES:
            raise ValueError(f"type must be one of {_MEM_TYPES}")
        now = self._now()
        with self._conn() as conn:
            cursor = conn.execute(
                """INSERT INTO memories (type, project, summary, detail, tags, importance, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (type, self.project, summary, detail, ",".join(tags or []), importance, now, now),
            )
            mem_id = cursor.lastrowid
        if self.verbose:
            print(f"  [mem] stored #{mem_id} [{type}] {summary[:60]}")
        return mem_id

    def capture(self, text: str) -> list[int]:
        """
        Auto-extract and store memories from free-form text using Claude.
        Returns list of stored memory ids.
        """
        if not self.client:
            raise RuntimeError("ClaudeMem needs a client for auto-capture. Pass client= to __init__.")

        response = self.client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=_CAPTURE_PROMPT,
            messages=[{"role": "user", "content": f"Extract memories from:\n\n{text}"}],
        )

        ids = []
        for block in response.content:
            if hasattr(block, "text"):
                raw = re.sub(r"```json\s*|\s*```", "", block.text).strip()
                try:
                    data = json.loads(raw)
                    for m in data.get("memories", []):
                        mem_id = self.store(
                            type=m.get("type", "learning"),
                            summary=m.get("summary", ""),
                            detail=m.get("detail", ""),
                            tags=m.get("tags", []),
                            importance=m.get("importance", 5),
                        )
                        ids.append(mem_id)
                except Exception:
                    pass
        return ids

    # ── Auto-capture helpers ──────────────────────────────────────────────────

    def capture_file_edit(self, path: str, before: str, after: str, rationale: str = "") -> int:
        summary = f"Edited {path}: {rationale}" if rationale else f"Modified {path}"
        diff_lines = [
            l for l in after.splitlines()[:10]
            if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))
        ]
        detail = "\n".join(diff_lines[:5])
        return self.store("file_edit", summary, detail=detail, tags=[path], importance=5)

    def capture_decision(self, decision: str, reasoning: str = "", importance: int = 7) -> int:
        return self.store("decision", decision, detail=reasoning, importance=importance)

    def capture_bug_fix(self, bug: str, fix: str, file: str = "") -> int:
        detail = f"Fix: {fix}"
        tags = [file] if file else []
        return self.store("bug_fix", f"Fixed: {bug}", detail=detail, tags=tags, importance=8)

    # ── Read ──────────────────────────────────────────────────────────────────

    def search(self, query: str, limit: int = 10, type_filter: str | None = None) -> list[dict]:
        """Full-text search across all memories."""
        with self._conn() as conn:
            try:
                if type_filter:
                    rows = conn.execute(
                        """SELECT m.* FROM memories_fts f JOIN memories m ON f.rowid = m.id
                           WHERE memories_fts MATCH ? AND m.type = ? ORDER BY rank LIMIT ?""",
                        (query, type_filter, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """SELECT m.* FROM memories_fts f JOIN memories m ON f.rowid = m.id
                           WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?""",
                        (query, limit),
                    ).fetchall()
            except sqlite3.OperationalError:
                # Fallback
                rows = conn.execute(
                    "SELECT * FROM memories WHERE summary LIKE ? LIMIT ?",
                    (f"%{query}%", limit),
                ).fetchall()
        results = [dict(r) for r in rows]
        self._bump_access(r["id"] for r in results)
        return results

    def get_important(self, limit: int = 10, type_filter: str | None = None) -> list[dict]:
        """Return the most important memories."""
        with self._conn() as conn:
            if type_filter:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE project=? AND type=? ORDER BY importance DESC, access_count DESC LIMIT ?",
                    (self.project, type_filter, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE project=? ORDER BY importance DESC, access_count DESC LIMIT ?",
                    (self.project, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def inject_context(self, task: str, limit: int = 5) -> str:
        """
        Return a context block of the most relevant memories for *task*.
        Inject this at the start of a new session.
        """
        # Keyword search first
        keywords = " OR ".join(task.split()[:6])
        candidates = self.search(keywords, limit=20)
        if not candidates:
            candidates = self.get_important(limit=limit)

        if not candidates:
            return ""

        if self.client and len(candidates) > limit:
            # Use Claude to select the most relevant ones
            mem_list = "\n".join(
                f"  id={m['id']} [{m['type']}] importance={m['importance']} {m['summary']}"
                for m in candidates[:20]
            )
            response = self.client.messages.create(
                model=MODEL,
                max_tokens=1024,
                system=_INJECT_PROMPT,
                messages=[{"role": "user", "content": f"Task: {task}\n\nMemories:\n{mem_list}"}],
            )
            for block in response.content:
                if hasattr(block, "text"):
                    raw = re.sub(r"```json\s*|\s*```", "", block.text).strip()
                    try:
                        data = json.loads(raw)
                        selected_ids = set(data.get("selected_ids", []))
                        context_block = data.get("context_block", "")
                        selected = [m for m in candidates if m["id"] in selected_ids]
                        self._bump_access(m["id"] for m in selected)
                        return self._format_context(selected, context_block)
                    except Exception:
                        pass

        # Fallback: top N by importance
        selected = candidates[:limit]
        return self._format_context(selected)

    def _format_context(self, memories: list[dict], summary: str = "") -> str:
        if not memories:
            return ""
        lines = ["=== Relevant memory from past sessions ==="]
        if summary:
            lines.append(f"Summary: {summary}")
        for m in memories:
            ts = m.get("created_at", "")[:10]
            lines.append(f"  [{m['type']}] {m['summary']}")
            if m.get("detail"):
                lines.append(f"    {m['detail'][:150]}")
        return "\n".join(lines)

    def _bump_access(self, ids) -> None:
        id_list = list(ids)
        if not id_list:
            return
        with self._conn() as conn:
            conn.execute(
                f"UPDATE memories SET access_count = access_count + 1 WHERE id IN ({','.join('?' * len(id_list))})",
                id_list,
            )

    # ── Management ────────────────────────────────────────────────────────────

    def delete(self, memory_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))

    def stats(self) -> dict:
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM memories WHERE project=?", (self.project,)).fetchone()[0]
            by_type = conn.execute(
                "SELECT type, COUNT(*) as n FROM memories WHERE project=? GROUP BY type ORDER BY n DESC",
                (self.project,),
            ).fetchall()
            top = conn.execute(
                "SELECT summary, importance, access_count FROM memories WHERE project=? ORDER BY importance DESC LIMIT 5",
                (self.project,),
            ).fetchall()
        return {
            "total": total,
            "project": self.project,
            "by_type": {r["type"]: r["n"] for r in by_type},
            "top_memories": [dict(r) for r in top],
        }

    def dump(self, limit: int = 50) -> str:
        """Print all memories as a readable report."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM memories WHERE project=? ORDER BY importance DESC, id DESC LIMIT ?",
                (self.project, limit),
            ).fetchall()
        if not rows:
            return "(no memories stored)"
        lines = []
        for r in rows:
            lines.append(
                f"#{r['id']:4d} [{r['type']:10s}] importance={r['importance']}  {r['summary']}"
            )
            if r["detail"]:
                lines.append(f"       {r['detail'][:120]}")
        return "\n".join(lines)
