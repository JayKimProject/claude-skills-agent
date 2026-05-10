"""
Skill #1 — Skill Creator

The factory that builds every other skill. Describe what you want in plain English.
Claude drafts, tests, and packages it into a proper SKILL.md file.

No manually editing skill.md files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import anthropic

MODEL = "claude-opus-4-7"

_DRAFTER_PROMPT = """You are an expert Claude Code skill author. Your job is to turn a plain-English
description into a complete, production-quality SKILL.md file.

A SKILL.md must contain:
1. A YAML frontmatter block with: name, description, version, author
2. ## Overview — 1 paragraph explaining what the skill does
3. ## Trigger — the slash command(s) that invoke it (e.g. /skill-name)
4. ## Instructions — step-by-step behavioral rules Claude must follow when the skill runs
5. ## Examples — 2-3 concrete before/after examples
6. ## Edge Cases — what to do when things go wrong
7. ## Subcommands (optional) — if the skill has sub-modes

Write instructions in second-person imperative ("When invoked, you must...").
Be specific. Avoid vague guidance. Every instruction should be testable.

Return ONLY the SKILL.md content — no preamble, no markdown fences."""

_TESTER_PROMPT = """You are a quality reviewer for Claude Code skill files.

Given a SKILL.md, evaluate it on these criteria:
1. Clarity — are instructions unambiguous?
2. Completeness — does it cover the main use case fully?
3. Examples — are they concrete and realistic?
4. Edge cases — are failure modes handled?
5. Trigger — is the slash command sensible?

Return a JSON object:
{
  "score": <0-10>,
  "issues": ["<issue 1>", ...],
  "suggestions": ["<suggestion 1>", ...],
  "approved": <true|false>
}
approved = true when score >= 7 and no critical issues."""

_REFINER_PROMPT = """You are an expert Claude Code skill author.

Given a SKILL.md draft and a list of reviewer issues, produce an improved version
that addresses every issue and suggestion. Return ONLY the improved SKILL.md content."""


class SkillCreator:
    """
    Turn a plain-English description into a packaged SKILL.md.

    Flow:
      1. Draft: Claude writes the SKILL.md
      2. Test:  A second Claude pass reviews it (clarity, completeness, examples)
      3. Refine: If score < 7, Claude rewrites it addressing reviewer notes
      4. Package: Save to disk
    """

    def __init__(self, client: anthropic.Anthropic, verbose: bool = True):
        self.client = client
        self.verbose = verbose

    def _call(self, system: str, user: str) -> str:
        response = self.client.messages.create(
            model=MODEL,
            max_tokens=4096,
            thinking={"type": "adaptive"},
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        for block in response.content:
            if hasattr(block, "text"):
                return block.text.strip()
        return ""

    def _draft(self, description: str) -> str:
        if self.verbose:
            print("  [skill_creator] drafting skill…")
        return self._call(_DRAFTER_PROMPT, f"Create a SKILL.md for: {description}")

    def _test(self, skill_md: str) -> dict:
        if self.verbose:
            print("  [skill_creator] reviewing quality…")
        raw = self._call(_TESTER_PROMPT, f"Review this SKILL.md:\n\n{skill_md}")
        try:
            raw = re.sub(r"```json\s*|\s*```", "", raw).strip()
            return json.loads(raw)
        except Exception:
            return {"score": 5, "issues": ["Could not parse review"], "suggestions": [], "approved": False}

    def _refine(self, skill_md: str, review: dict) -> str:
        if self.verbose:
            print("  [skill_creator] refining based on review…")
        issues = "\n".join(f"- {i}" for i in review.get("issues", []))
        suggestions = "\n".join(f"- {s}" for s in review.get("suggestions", []))
        prompt = (
            f"SKILL.md draft:\n\n{skill_md}\n\n"
            f"Issues to fix:\n{issues}\n\n"
            f"Suggestions:\n{suggestions}"
        )
        return self._call(_REFINER_PROMPT, prompt)

    def create(self, description: str, output_path: str | None = None) -> str:
        """
        Generate a SKILL.md from *description*.
        Optionally saves to *output_path*.
        Returns the final SKILL.md content.
        """
        skill_md = self._draft(description)
        review = self._test(skill_md)

        if self.verbose:
            print(f"  [skill_creator] review score: {review.get('score')}/10  approved={review.get('approved')}")

        if not review.get("approved", False):
            skill_md = self._refine(skill_md, review)
            review2 = self._test(skill_md)
            if self.verbose:
                print(f"  [skill_creator] revised score: {review2.get('score')}/10")

        if output_path:
            path = Path(output_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(skill_md, encoding="utf-8")
            if self.verbose:
                print(f"  [skill_creator] saved → {output_path}")

        return skill_md
