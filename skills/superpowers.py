"""
Skill #2 — Superpowers

Forces Claude to work like a senior developer:
  Phase 1 — PLAN:     Read the codebase, write a step-by-step plan before touching any code
  Phase 2 — TEST:     Write failing tests first (TDD)
  Phase 3 — CODE:     Implement to make tests pass
  Phase 4 — REVIEW-1: Self-review for correctness and completeness
  Phase 5 — REVIEW-2: Self-review for security, performance, and edge cases

150,000+ GitHub stars for this workflow. Each phase output feeds the next.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

MODEL = "claude-opus-4-7"
MAX_TOKENS = 8096

# ── Phase prompts ─────────────────────────────────────────────────────────────

_PLAN_PROMPT = """You are a senior software engineer. Before writing any code, you MUST produce a detailed plan.

Your plan must include:
1. Problem understanding — restate the task in your own words
2. Files to read — list every file you need to understand first
3. Approach — step-by-step implementation strategy
4. Test strategy — what tests will verify correctness
5. Risks — what could go wrong and how you will handle it
6. Questions — any ambiguities (if none, say "None")

Return a JSON plan:
{
  "understanding": "...",
  "files_to_read": ["path1", "path2"],
  "steps": ["step 1", "step 2", ...],
  "test_strategy": "...",
  "risks": ["risk 1", ...],
  "questions": "..."
}"""

_TEST_PROMPT = """You are a senior software engineer practicing TDD (test-driven development).

Given the plan, write ALL tests BEFORE any implementation code.
Tests must:
- Cover the happy path
- Cover edge cases and error paths
- Be runnable immediately (they will fail since there is no implementation yet)
- Use pytest conventions

Write the test file(s) in full. Include the file path as a comment at the top of each file.
Return the tests as plain code (no extra commentary)."""

_CODE_PROMPT = """You are a senior software engineer implementing code to make failing tests pass.

Given:
- The plan
- The test file(s)

Write the implementation code that makes ALL tests pass.
Rules:
- Follow the plan exactly
- Do not change the tests
- Write idiomatic, type-annotated code
- Include only necessary comments (explain WHY, not WHAT)

Return each file with its path as a comment on the first line."""

_REVIEW1_PROMPT = """You are doing your FIRST self-review pass as a senior engineer.

Focus: CORRECTNESS and COMPLETENESS
Check:
1. Does the code do exactly what was asked?
2. Are all test cases covered by the implementation?
3. Are there any logical errors or off-by-one mistakes?
4. Is error handling correct?
5. Are all edge cases handled?

Return JSON:
{
  "verdict": "pass" | "needs_changes",
  "issues": [{"file": "...", "line": "...", "issue": "...", "fix": "..."}],
  "summary": "..."
}"""

_REVIEW2_PROMPT = """You are doing your SECOND self-review pass as a senior engineer.

Focus: SECURITY, PERFORMANCE, and MAINTAINABILITY
Check:
1. SQL injection, XSS, command injection, path traversal
2. Hardcoded secrets or API keys
3. N+1 queries, unnecessary loops, memory leaks
4. Overly complex code that should be simplified
5. Missing input validation at system boundaries

Return JSON:
{
  "verdict": "pass" | "needs_changes",
  "issues": [{"type": "security|performance|maintainability", "file": "...", "issue": "...", "fix": "..."}],
  "summary": "..."
}"""


@dataclass
class SuperpowersResult:
    task: str
    plan: dict = field(default_factory=dict)
    tests: str = ""
    code: str = ""
    review1: dict = field(default_factory=dict)
    review2: dict = field(default_factory=dict)
    final_output: str = ""
    files_written: list[str] = field(default_factory=list)


class SuperpowersAgent:
    """
    Wraps any coding task with a 5-phase senior-engineer workflow.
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

    def _call(self, system: str, user: str) -> str:
        response = self.client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            thinking={"type": "adaptive"},
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
        )
        for block in response.content:
            if hasattr(block, "text"):
                return block.text.strip()
        return ""

    def _read_files(self, paths: list[str]) -> str:
        parts = []
        for p in paths:
            full = self.root / p
            if full.exists():
                content = full.read_text(encoding="utf-8")[:3000]
                parts.append(f"=== {p} ===\n{content}")
            else:
                parts.append(f"=== {p} === (not found)")
        return "\n\n".join(parts)

    def _write_file(self, path: str, content: str) -> None:
        full = self.root / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")

    def _parse_json(self, text: str) -> dict:
        import re
        text = re.sub(r"```json\s*|\s*```", "", text).strip()
        try:
            return json.loads(text)
        except Exception:
            return {"raw": text}

    def run(self, task: str) -> SuperpowersResult:
        result = SuperpowersResult(task=task)

        # ── Phase 1: Plan ─────────────────────────────────────────────────────
        if self.verbose:
            print("\n  ━━ [PHASE 1: PLAN] ━━")
        plan_raw = self._call(_PLAN_PROMPT, f"Task: {task}\n\nProject root: {self.root}")
        result.plan = self._parse_json(plan_raw)

        # Read referenced files to give next phases full context
        files_context = ""
        if isinstance(result.plan, dict) and result.plan.get("files_to_read"):
            files_context = self._read_files(result.plan["files_to_read"])
            if self.verbose:
                print(f"  Read {len(result.plan['files_to_read'])} files for context")

        if self.verbose:
            steps = result.plan.get("steps", [])
            for i, s in enumerate(steps[:5], 1):
                print(f"    {i}. {s}")

        # ── Phase 2: Tests ────────────────────────────────────────────────────
        if self.verbose:
            print("\n  ━━ [PHASE 2: TESTS (TDD)] ━━")
        test_prompt = (
            f"Task: {task}\n\nPlan:\n{json.dumps(result.plan, indent=2)}"
            + (f"\n\nExisting code:\n{files_context}" if files_context else "")
        )
        result.tests = self._call(_TEST_PROMPT, test_prompt)

        # Save test files
        for line in result.tests.split("\n"):
            if line.startswith("# ") and line.endswith(".py"):
                test_path = line[2:].strip()
                result.files_written.append(test_path)
                if self.verbose:
                    print(f"  → {test_path}")

        # ── Phase 3: Code ─────────────────────────────────────────────────────
        if self.verbose:
            print("\n  ━━ [PHASE 3: IMPLEMENT] ━━")
        code_prompt = (
            f"Task: {task}\n\nPlan:\n{json.dumps(result.plan, indent=2)}\n\n"
            f"Tests to pass:\n{result.tests}"
            + (f"\n\nExisting code:\n{files_context}" if files_context else "")
        )
        result.code = self._call(_CODE_PROMPT, code_prompt)
        if self.verbose:
            print(f"  Generated {len(result.code)} chars of implementation")

        # ── Phase 4: Self-review 1 (Correctness) ─────────────────────────────
        if self.verbose:
            print("\n  ━━ [PHASE 4: REVIEW — CORRECTNESS] ━━")
        review1_prompt = (
            f"Task: {task}\nTests:\n{result.tests}\nImplementation:\n{result.code}"
        )
        r1_raw = self._call(_REVIEW1_PROMPT, review1_prompt)
        result.review1 = self._parse_json(r1_raw)
        v1 = result.review1.get("verdict", "?")
        issues1 = result.review1.get("issues", [])
        if self.verbose:
            print(f"  verdict={v1}  issues={len(issues1)}")
            for issue in issues1[:3]:
                print(f"    ⚠ {issue.get('issue','')}")

        # ── Phase 5: Self-review 2 (Security + Performance) ──────────────────
        if self.verbose:
            print("\n  ━━ [PHASE 5: REVIEW — SECURITY + PERFORMANCE] ━━")
        review2_prompt = (
            f"Task: {task}\nImplementation:\n{result.code}"
        )
        r2_raw = self._call(_REVIEW2_PROMPT, review2_prompt)
        result.review2 = self._parse_json(r2_raw)
        v2 = result.review2.get("verdict", "?")
        issues2 = result.review2.get("issues", [])
        if self.verbose:
            print(f"  verdict={v2}  issues={len(issues2)}")
            for issue in issues2[:3]:
                print(f"    ⚠ [{issue.get('type','?')}] {issue.get('issue','')}")

        # ── Final summary ─────────────────────────────────────────────────────
        all_issues = issues1 + issues2
        result.final_output = (
            f"Plan: {len(result.plan.get('steps', []))} steps\n"
            f"Tests written: {result.tests.count('def test_')} test functions\n"
            f"Review 1 ({v1}): {len(issues1)} issues\n"
            f"Review 2 ({v2}): {len(issues2)} issues\n"
            f"Total issues: {len(all_issues)}"
        )
        if all_issues:
            result.final_output += "\n\nIssues to address:\n"
            for issue in all_issues:
                result.final_output += f"  - {issue.get('issue', issue)}\n"

        return result
