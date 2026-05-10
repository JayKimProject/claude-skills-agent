"""
Skill #3 — GSD (Get Sh*t Done)

Fixes context rot by spawning fresh sub-agents for each task so your main session
stays clean. Has scope reduction detection and security enforcement baked in.

How it works:
  1. Decompose: Break the task into discrete, independent sub-tasks
  2. Scope check: Detect if any sub-task is doing more than it should
  3. Security check: Block dangerous patterns before execution
  4. Dispatch: Each sub-task runs in its own isolated Claude loop (fresh context)
  5. Assemble: Collect results and produce final output
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anthropic

MODEL = "claude-opus-4-7"
MAX_TOKENS = 6144
MAX_ITERATIONS = 15

# ── Dangerous patterns to block ───────────────────────────────────────────────
_BLOCKED_PATTERNS = [
    r"rm\s+-rf\s+/",
    r"dd\s+if=",
    r":\s*\(\s*\)\s*\{.*fork.*\}",   # fork bomb
    r"curl.*\|\s*sh",
    r"wget.*\|\s*sh",
    r"base64\s+--decode.*\|.*sh",
    r"eval\s+\$\(",
    r"chmod\s+777\s+/",
    r">\s*/etc/passwd",
    r"DROP\s+TABLE",
    r"DELETE\s+FROM\s+\w+\s*;?\s*$",   # bare DELETE with no WHERE
]

# ── Scope inflation keywords ──────────────────────────────────────────────────
_SCOPE_INFLATION = [
    "rewrite the entire",
    "refactor all",
    "upgrade all dependencies",
    "migrate the whole",
    "redesign the",
    "rebuild from scratch",
]


@dataclass
class SubTaskResult:
    task: str
    output: str
    files_written: list[str] = field(default_factory=list)
    blocked: bool = False
    block_reason: str = ""
    success: bool = True


@dataclass
class GSDResult:
    original_task: str
    sub_tasks: list[str] = field(default_factory=list)
    results: list[SubTaskResult] = field(default_factory=list)
    final_output: str = ""
    scope_warnings: list[str] = field(default_factory=list)
    security_blocks: list[str] = field(default_factory=list)


_DECOMPOSE_PROMPT = """You are a technical project manager. Break the given task into 2-6 discrete,
independent sub-tasks that can each be completed in isolation.

Rules:
- Each sub-task must be self-contained (no hidden dependencies between them)
- Each sub-task should take < 10 minutes of focused work
- Do not inflate scope — stay strictly within what was asked
- Order sub-tasks so they can run in parallel where possible

Return JSON:
{
  "sub_tasks": ["sub-task 1", "sub-task 2", ...],
  "parallel_groups": [[0, 1], [2], [3, 4]],
  "rationale": "..."
}
parallel_groups: list of groups; tasks within a group can run simultaneously."""

_SUBTASK_SYSTEM = """You are a focused sub-agent. You have ONE job: complete the single sub-task given to you.

Rules you MUST follow:
1. Do ONLY what the sub-task asks — nothing more
2. Do not refactor unrelated code
3. Do not upgrade dependencies unless explicitly asked
4. Do not add features that weren't requested
5. If something seems out of scope, note it but skip it

Use the write_file and run_shell tools to complete your task.
When done, summarize what you did in 2-3 sentences."""

_SUBTASK_TOOLS = [
    {
        "name": "write_file",
        "description": "Write content to a file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a file's content.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "run_shell",
        "description": "Run a shell command (safe commands only).",
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
]


class GSDAgent:
    """
    Get Sh*t Done — spawn fresh sub-agents with clean context for each sub-task.
    """

    def __init__(
        self,
        client: anthropic.Anthropic,
        project_root: str = ".",
        verbose: bool = True,
        max_workers: int = 3,
    ):
        self.client = client
        self.root = Path(project_root).resolve()
        self.verbose = verbose
        self.max_workers = max_workers

    # ── Security ──────────────────────────────────────────────────────────────

    def _security_check(self, text: str) -> list[str]:
        violations = []
        for pattern in _BLOCKED_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                violations.append(f"Blocked pattern: {pattern}")
        return violations

    def _scope_check(self, sub_tasks: list[str], original_task: str) -> list[str]:
        warnings = []
        for task in sub_tasks:
            for phrase in _SCOPE_INFLATION:
                if phrase.lower() in task.lower():
                    warnings.append(f"Scope inflation detected in: {task!r}")
        return warnings

    # ── Decompose ─────────────────────────────────────────────────────────────

    def _decompose(self, task: str) -> dict:
        response = self.client.messages.create(
            model=MODEL,
            max_tokens=2048,
            thinking={"type": "adaptive"},
            system=_DECOMPOSE_PROMPT,
            messages=[{"role": "user", "content": f"Task: {task}"}],
        )
        for block in response.content:
            if hasattr(block, "text"):
                raw = re.sub(r"```json\s*|\s*```", "", block.text).strip()
                try:
                    return json.loads(raw)
                except Exception:
                    return {"sub_tasks": [task], "parallel_groups": [[0]]}
        return {"sub_tasks": [task], "parallel_groups": [[0]]}

    # ── Sub-agent execution ───────────────────────────────────────────────────

    def _run_subtask(self, sub_task: str) -> SubTaskResult:
        result = SubTaskResult(task=sub_task)

        # Security pre-check
        violations = self._security_check(sub_task)
        if violations:
            result.blocked = True
            result.block_reason = "; ".join(violations)
            result.success = False
            if self.verbose:
                print(f"  [GSD] ⛔ BLOCKED: {sub_task[:50]}  ({result.block_reason})")
            return result

        if self.verbose:
            print(f"  [GSD] ▶ {sub_task[:70]}")

        messages: list[dict] = [{"role": "user", "content": sub_task}]

        for _ in range(MAX_ITERATIONS):
            response = self.client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=_SUBTASK_SYSTEM,
                tools=_SUBTASK_TOOLS,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "end_turn":
                for block in response.content:
                    if hasattr(block, "text"):
                        result.output = block.text
                break

            tool_results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue

                name, inputs = block.name, block.input

                # Security check on tool inputs
                cmd = inputs.get("command", "") + inputs.get("content", "")
                violations = self._security_check(cmd)
                if violations:
                    output = f"BLOCKED: {violations[0]}"
                    result.blocked = True
                else:
                    output = self._dispatch(name, inputs, result)

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": output,
                })
            messages.append({"role": "user", "content": tool_results})

        return result

    def _dispatch(self, name: str, inputs: dict, result: SubTaskResult) -> str:
        if name == "write_file":
            path = self.root / inputs["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(inputs["content"], encoding="utf-8")
            result.files_written.append(inputs["path"])
            return f"Written: {inputs['path']}"
        if name == "read_file":
            path = self.root / inputs["path"]
            return path.read_text(encoding="utf-8") if path.exists() else "File not found"
        if name == "run_shell":
            try:
                r = subprocess.run(
                    inputs["command"], shell=True, capture_output=True,
                    text=True, timeout=60, cwd=self.root,
                )
                return (r.stdout + r.stderr)[-1500:] or "(no output)"
            except subprocess.TimeoutExpired:
                return "ERROR: timed out"
        return f"Unknown tool: {name}"

    # ── Main ──────────────────────────────────────────────────────────────────

    def run(self, task: str) -> GSDResult:
        gsd_result = GSDResult(original_task=task)

        if self.verbose:
            print(f"\n  [GSD] decomposing task…")

        decomp = self._decompose(task)
        sub_tasks = decomp.get("sub_tasks", [task])
        groups = decomp.get("parallel_groups", [[i] for i in range(len(sub_tasks))])

        # Scope check
        gsd_result.scope_warnings = self._scope_check(sub_tasks, task)
        if gsd_result.scope_warnings and self.verbose:
            for w in gsd_result.scope_warnings:
                print(f"  [GSD] ⚠ {w}")

        gsd_result.sub_tasks = sub_tasks
        if self.verbose:
            print(f"  [GSD] {len(sub_tasks)} sub-tasks in {len(groups)} execution groups")

        # Execute group by group (parallel within a group)
        all_results: list[SubTaskResult] = [None] * len(sub_tasks)  # type: ignore
        for group in groups:
            group_tasks = [sub_tasks[i] for i in group]
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futures = {pool.submit(self._run_subtask, t): idx for idx, t in zip(group, group_tasks)}
                for fut in concurrent.futures.as_completed(futures):
                    idx = futures[fut]
                    try:
                        all_results[idx] = fut.result()
                    except Exception as e:
                        all_results[idx] = SubTaskResult(
                            task=sub_tasks[idx], output=f"ERROR: {e}", success=False
                        )

        gsd_result.results = all_results
        gsd_result.security_blocks = [
            r.block_reason for r in all_results if r and r.blocked
        ]

        # Summary
        done = sum(1 for r in all_results if r and r.success and not r.blocked)
        blocked = sum(1 for r in all_results if r and r.blocked)
        files = [f for r in all_results if r for f in r.files_written]

        gsd_result.final_output = (
            f"Completed {done}/{len(sub_tasks)} sub-tasks  |  "
            f"Blocked: {blocked}  |  Files written: {len(files)}\n\n"
        )
        for r in all_results:
            if r:
                status = "⛔ BLOCKED" if r.blocked else ("✓" if r.success else "✗")
                gsd_result.final_output += f"  {status}  {r.task[:60]}\n"
                if r.output:
                    gsd_result.final_output += f"       → {r.output[:100]}\n"

        return gsd_result
