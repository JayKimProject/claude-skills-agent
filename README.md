# Claude Skills Agent

6 production-grade Claude Code skills, implemented as runnable Python agents.

> Based on *"I Tried 100+ Claude Code Skills. These 6 Are The Best."*

---

## The 6 Skills

### 1. Skill Creator — `/skill-creator`
The factory that builds every other skill. Describe what you want in plain English. Claude drafts, tests (quality review), and refines it into a proper `SKILL.md` file.

**3-pass pipeline:** Draft → Quality review (scored 0-10) → Refine if score < 7

```bash
python main.py skill-creator "an agent that monitors GitHub PRs and posts summaries to Slack"
python main.py skill-creator "a skill that enforces conventional commit messages" -o skills/commit-lint.md
```

---

### 2. Superpowers — `/superpowers`
Forces Claude to work like a senior dev. Plans before coding. Writes tests first. Reviews its own work in two passes.

**5-phase workflow:**
1. **PLAN** — Read codebase, write step-by-step plan
2. **TEST** — Write failing tests first (TDD)
3. **CODE** — Implement to make tests pass
4. **REVIEW-1** — Self-review: correctness and completeness
5. **REVIEW-2** — Self-review: security and performance

```bash
python main.py superpowers "add rate limiting to the FastAPI auth endpoint"
python main.py superpowers "refactor the payment module to use the strategy pattern" --project ./src
```

---

### 3. GSD (Get Sh*t Done) — `/gsd`
Fixes context rot. Spawns fresh sub-agents for each task so your main session stays clean. Scope reduction detection and security enforcement baked in.

**Pipeline:**
1. Decompose task into 2-6 discrete sub-tasks
2. Scope check — detect scope inflation phrases
3. Security check — block dangerous shell patterns before execution
4. Dispatch — each sub-task runs in an isolated Claude loop (fresh context)
5. Assemble — collect results from parallel + sequential groups

```bash
python main.py gsd "fix all linting errors and add type hints to utils.py"
python main.py gsd "write unit tests for the auth module and add CI/CD config"
```

---

### 4. `/review` + `/ultra-review`
Fast local review or parallel specialist reviewers that independently verify bugs before flagging them.

**`/review`** — Single-pass review of the git diff. Returns in ~15 seconds.

**`/ultra-review`** — 4 parallel agents, each with a different lens:
- 🔴 **Security** — OWASP Top 10, injection, auth flaws (reproduces attack vector)
- 🟠 **Performance** — N+1, memory leaks, blocking I/O
- 🟡 **Correctness** — Logic errors, edge cases (reproduces with concrete I/O)
- 🔵 **Code Quality** — Complexity, naming, DRY violations

Results deduplicated and ranked by severity.

```bash
python main.py review
python main.py review --ultra
python main.py ultra-review
python main.py review --base main        # review against a specific branch
```

---

### 5. Context Mode — `/context`
Keeps garbage out of your context window. A 56KB Playwright snapshot becomes 299 bytes. Tracks every event in local SQLite so when Claude compacts, it picks up exactly where it left off.

**Two components:**
- **Compressor** — Content-aware compression for HTML, logs, JSON, diffs, shell output
- **EventTracker** — SQLite event log; `restore()` rebuilds context after compaction

```bash
# Compress HTML
python main.py context --type html --content "$(cat page.html)"

# Compress shell output piped from stdin
npm install 2>&1 | python main.py context --type shell

# Use EventTracker in code
from skills import EventTracker
tracker = EventTracker(session="my-session")
tracker.record("tool_call", "ran pytest", detail="47 passed, 2 failed")
print(tracker.restore())   # inject into next session
```

---

### 6. Claude Mem — `/mem`
Carries knowledge across sessions. Auto-captures file edits, decisions, and bug fixes. Stores them in local SQLite with full-text search. New sessions get relevant context injected automatically.

**Memory types:** `decision` | `bug_fix` | `file_edit` | `learning` | `preference` | `task`

```bash
# Store a decision
python main.py mem store decision "chose PostgreSQL over MySQL because we need JSONB and FTS"

# Auto-extract memories from text
python main.py mem capture "Fixed a nasty race condition in the session handler. The issue was..."

# Search memories
python main.py mem search "database"
python main.py mem search "auth"

# Inject relevant context into a new session
python main.py mem inject "add caching to user profile endpoints"

# Stats and dump
python main.py mem stats
python main.py mem dump
```

---

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# Add ANTHROPIC_API_KEY to .env
```

## Project Structure

```
claude-skills-agent/
├── main.py                   # CLI entry point for all 6 skills
├── skills/
│   ├── __init__.py
│   ├── skill_creator.py      # Skill #1 — Draft → Review → Refine SKILL.md
│   ├── superpowers.py        # Skill #2 — Plan → TDD → Code → 2-pass review
│   ├── gsd.py                # Skill #3 — Decompose → scope/security check → sub-agents
│   ├── reviewer.py           # Skill #4 — /review + /ultra-review (4 parallel lenses)
│   ├── context_mode.py       # Skill #5 — Compressor + EventTracker (SQLite)
│   └── claude_mem.py         # Skill #6 — Cross-session memory (SQLite + FTS5)
├── requirements.txt
└── .env.example
```

## Claude API Features Used

| Feature | Where |
|---|---|
| `claude-opus-4-7` | All skills |
| Adaptive thinking | Skill Creator, Superpowers, GSD decomposition, Ultra-review |
| Tool use | GSD sub-agents (write_file, run_shell), Superpowers |
| Prompt caching | Superpowers system prompt |
| Parallel Claude calls | Ultra-review (4 lenses), GSD (parallel sub-task groups) |
| SQLite + FTS5 | Context Mode EventTracker, Claude Mem |

## Key Insight

> Stop selling fancy skills and agents. Sell the outcome. 10 hours saved per week.
> Fewer admin mistakes. More time on revenue.

These 6 skills address the real problems in agentic workflows:
- **Context rot** → GSD + Context Mode
- **Quality** → Superpowers + Review
- **Cross-session amnesia** → Claude Mem
- **Skill proliferation** → Skill Creator (build your own, fast)
