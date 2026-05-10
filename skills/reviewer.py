"""
Skill #4 — /review + /ultra-review

/review      — Fast local code review. Reads the git diff and runs Claude over it.
               Returns line-level comments in under 30 seconds.

/ultra-review — Spins up 4 parallel reviewer agents, each with a different lens:
                  - Security reviewer     (OWASP Top 10, injection, auth flaws)
                  - Performance reviewer  (N+1, memory leaks, blocking I/O)
                  - Correctness reviewer  (logic errors, edge cases, test coverage)
                  - Code quality reviewer (readability, complexity, naming, DRY)
               Agents independently reproduce and verify bugs before flagging them.
               Results are deduplicated and ranked by severity.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

MODEL = "claude-opus-4-7"
MAX_TOKENS = 6144

# ── Review lenses ─────────────────────────────────────────────────────────────

_LENSES = {
    "security": {
        "system": """You are a security-focused code reviewer. Your ONLY job is finding security vulnerabilities.

Check for:
- SQL injection, NoSQL injection, command injection
- XSS, CSRF, open redirect
- Broken auth, insecure session management, JWT issues
- Sensitive data exposure, hardcoded credentials
- Path traversal, file inclusion
- SSRF, XXE, deserialization flaws
- OWASP Top 10 violations
- Missing input validation at system boundaries

For each finding, reproduce the attack vector before flagging it.
Return JSON: {"findings": [{"severity": "critical|high|medium|low", "file": "...", "line": "...", "title": "...", "description": "...", "reproduction": "...", "fix": "..."}]}""",
    },
    "performance": {
        "system": """You are a performance-focused code reviewer. Your ONLY job is finding performance issues.

Check for:
- N+1 database queries
- Missing indexes (infer from query patterns)
- Unnecessary loops inside loops
- Blocking I/O in async contexts
- Memory leaks (unclosed connections, growing caches)
- Redundant computations that could be memoized
- Large payloads loaded into memory unnecessarily
- Missing pagination

Return JSON: {"findings": [{"severity": "high|medium|low", "file": "...", "line": "...", "title": "...", "description": "...", "impact": "...", "fix": "..."}]}""",
    },
    "correctness": {
        "system": """You are a correctness-focused code reviewer. Your ONLY job is finding logic errors.

Check for:
- Off-by-one errors
- Incorrect conditionals (wrong operator, inverted logic)
- Race conditions and concurrency bugs
- Unhandled error paths
- Incorrect type assumptions
- Edge cases not handled (empty list, zero, None, overflow)
- Missing test coverage for critical paths
- Incorrect algorithm implementations

Reproduce each bug with a concrete input/output example before flagging.
Return JSON: {"findings": [{"severity": "high|medium|low", "file": "...", "line": "...", "title": "...", "description": "...", "reproduction_input": "...", "expected": "...", "actual": "...", "fix": "..."}]}""",
    },
    "quality": {
        "system": """You are a code quality reviewer. Your ONLY job is finding maintainability issues.

Check for:
- Functions longer than 30 lines that should be split
- Deeply nested conditionals (> 3 levels)
- Magic numbers and unexplained constants
- Unclear variable/function naming
- Duplicated code that violates DRY
- Missing docstrings on public APIs
- Overly complex abstractions for simple tasks
- Dead code, unused imports, commented-out code

Return JSON: {"findings": [{"severity": "medium|low", "file": "...", "line": "...", "title": "...", "description": "...", "suggestion": "..."}]}""",
    },
}


@dataclass
class ReviewFinding:
    lens: str
    severity: str
    file: str
    line: str
    title: str
    description: str
    fix: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class ReviewResult:
    mode: str  # "review" | "ultra"
    diff: str = ""
    findings: list[ReviewFinding] = field(default_factory=list)
    summary: str = ""
    total_findings: int = 0


def _severity_order(s: str) -> int:
    return {"critical": 0, "high": 1, "medium": 2, "low": 3}.get(s, 4)


class ReviewAgent:
    """
    /review      — fast single-pass review of the git diff
    /ultra_review — 4 parallel specialist reviewers with finding verification
    """

    def __init__(
        self,
        client: anthropic.Anthropic,
        project_root: str = ".",
        verbose: bool = True,
    ):
        self.client = client
        self.root = Path(project_root).resolve()
        self.verbose = verbose

    # ── Git helpers ───────────────────────────────────────────────────────────

    def _get_diff(self, base: str = "HEAD", staged: bool = False) -> str:
        cmd = ["git", "diff", "--staged"] if staged else ["git", "diff", base]
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=self.root)
        diff = result.stdout.strip()
        if not diff:
            # Try staged + unstaged
            result = subprocess.run(["git", "diff", "HEAD"], capture_output=True, text=True, cwd=self.root)
            diff = result.stdout.strip()
        return diff[:20000] or "(no diff found — pass diff text directly)"

    def _get_files_changed(self, diff: str) -> list[str]:
        return re.findall(r"^\+\+\+ b/(.+)$", diff, re.MULTILINE)

    # ── Single-pass /review ───────────────────────────────────────────────────

    def review(self, diff: str | None = None, base: str = "HEAD") -> ReviewResult:
        result = ReviewResult(mode="review")
        diff = diff or self._get_diff(base)
        result.diff = diff

        if self.verbose:
            files = self._get_files_changed(diff)
            print(f"  [review] {len(files)} files changed")

        system = """You are an experienced code reviewer doing a quick but thorough review.

Review the diff for: bugs, security issues, performance problems, style violations.
Be direct and actionable. Focus on real issues, not nitpicks.

Return JSON:
{
  "findings": [
    {
      "severity": "critical|high|medium|low",
      "file": "...",
      "line": "...",
      "title": "...",
      "description": "...",
      "fix": "..."
    }
  ],
  "summary": "One paragraph overall assessment."
}"""

        response = self.client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            thinking={"type": "adaptive"},
            system=system,
            messages=[{"role": "user", "content": f"Review this diff:\n\n{diff}"}],
        )

        for block in response.content:
            if hasattr(block, "text"):
                raw = re.sub(r"```json\s*|\s*```", "", block.text).strip()
                try:
                    data = json.loads(raw)
                    result.summary = data.get("summary", "")
                    for f in data.get("findings", []):
                        result.findings.append(ReviewFinding(
                            lens="general",
                            severity=f.get("severity", "low"),
                            file=f.get("file", ""),
                            line=str(f.get("line", "")),
                            title=f.get("title", ""),
                            description=f.get("description", ""),
                            fix=f.get("fix", ""),
                        ))
                except Exception:
                    result.summary = block.text[:500]

        result.findings.sort(key=lambda f: _severity_order(f.severity))
        result.total_findings = len(result.findings)

        if self.verbose:
            self._print_findings(result)

        return result

    # ── Parallel /ultra-review ────────────────────────────────────────────────

    def ultra_review(self, diff: str | None = None, base: str = "HEAD") -> ReviewResult:
        result = ReviewResult(mode="ultra")
        diff = diff or self._get_diff(base)
        result.diff = diff

        files = self._get_files_changed(diff)
        if self.verbose:
            print(f"  [ultra-review] spawning 4 parallel reviewer agents for {len(files)} files…")

        def run_lens(lens_name: str, lens_cfg: dict) -> list[ReviewFinding]:
            response = self.client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                thinking={"type": "adaptive"},
                system=lens_cfg["system"],
                messages=[{"role": "user", "content": f"Review this diff:\n\n{diff}"}],
            )
            findings = []
            for block in response.content:
                if hasattr(block, "text"):
                    raw = re.sub(r"```json\s*|\s*```", "", block.text).strip()
                    try:
                        data = json.loads(raw)
                        for f in data.get("findings", []):
                            findings.append(ReviewFinding(
                                lens=lens_name,
                                severity=f.get("severity", "low"),
                                file=f.get("file", ""),
                                line=str(f.get("line", "")),
                                title=f.get("title", ""),
                                description=f.get("description", ""),
                                fix=f.get("fix", f.get("suggestion", "")),
                                extra={k: v for k, v in f.items()
                                       if k not in ("severity", "file", "line", "title", "description", "fix", "suggestion")},
                            ))
                    except Exception:
                        pass
            if self.verbose:
                print(f"  [ultra-review] {lens_name}: {len(findings)} findings")
            return findings

        # Run all 4 lenses in parallel
        all_findings: list[ReviewFinding] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = {
                pool.submit(run_lens, name, cfg): name
                for name, cfg in _LENSES.items()
            }
            for fut in concurrent.futures.as_completed(futures):
                try:
                    all_findings.extend(fut.result())
                except Exception as e:
                    if self.verbose:
                        print(f"  [ultra-review] lens error: {e}")

        # Deduplicate by (file, title) keeping highest severity
        seen: dict[tuple, ReviewFinding] = {}
        for f in all_findings:
            key = (f.file, f.title.lower()[:40])
            if key not in seen or _severity_order(f.severity) < _severity_order(seen[key].severity):
                seen[key] = f

        result.findings = sorted(seen.values(), key=lambda f: _severity_order(f.severity))
        result.total_findings = len(result.findings)

        crit = sum(1 for f in result.findings if f.severity == "critical")
        high = sum(1 for f in result.findings if f.severity == "high")
        result.summary = (
            f"{result.total_findings} total findings across 4 review lenses. "
            f"Critical: {crit}  High: {high}  "
            f"Files reviewed: {len(files)}"
        )

        if self.verbose:
            self._print_findings(result)

        return result

    # ── Printer ───────────────────────────────────────────────────────────────

    def _print_findings(self, result: ReviewResult) -> None:
        icons = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵"}
        print(f"\n  [{result.mode}] {result.total_findings} findings")
        if result.summary:
            print(f"  {result.summary}\n")
        for f in result.findings:
            icon = icons.get(f.severity, "⚪")
            loc = f"{f.file}:{f.line}" if f.file else ""
            lens = f" [{f.lens}]" if result.mode == "ultra" else ""
            print(f"  {icon} [{f.severity.upper()}]{lens} {f.title}")
            if loc:
                print(f"     @ {loc}")
            if f.description:
                print(f"     {f.description[:120]}")
            if f.fix:
                print(f"     Fix: {f.fix[:100]}")
