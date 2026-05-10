"""
Claude Skills Agent
====================
6 production-grade Claude Code skills, implemented as runnable Python agents.

  skill-creator   — Describe a skill in plain English → get a SKILL.md file
  superpowers     — Plan → TDD → Implement → 2-pass self-review
  gsd             — Decompose task → spawn fresh sub-agents → scope + security checks
  review          — Fast single-pass code review of git diff
  ultra-review    — 4 parallel specialist reviewers (security/perf/correctness/quality)
  context         — Compress any content (HTML/logs/JSON) to signal only
  mem             — Cross-session memory: store, search, inject context

Usage:
    python main.py skill-creator "an agent that monitors GitHub PRs and posts summaries to Slack"
    python main.py superpowers "add rate limiting to the FastAPI auth endpoint" --project ./my-app
    python main.py gsd "fix all linting errors and add type hints to utils.py"
    python main.py review
    python main.py ultra-review
    python main.py context --type html < page.html
    python main.py mem store decision "chose PostgreSQL because we need JSONB and full-text search"
    python main.py mem search "database"
    python main.py mem inject "add caching layer to user endpoints"
    python main.py mem stats
"""

import argparse
import os
import sys

import anthropic
from dotenv import load_dotenv

load_dotenv()

BANNER = """
╔══════════════════════════════════════════════════════════════════╗
║           CLAUDE SKILLS AGENT                                   ║
╚══════════════════════════════════════════════════════════════════╝"""


def get_client() -> anthropic.Anthropic:
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        print("ERROR: ANTHROPIC_API_KEY not set. Copy .env.example → .env and add your key.")
        sys.exit(1)
    return anthropic.Anthropic(api_key=key)


def cmd_skill_creator(args) -> None:
    from skills import SkillCreator
    client = get_client()
    creator = SkillCreator(client, verbose=True)
    skill_md = creator.create(
        description=args.description,
        output_path=args.output or f"skills_output/{args.description[:30].replace(' ', '_')}.md",
    )
    print("\n" + "─" * 70)
    print(skill_md)


def cmd_superpowers(args) -> None:
    from skills import SuperpowersAgent
    client = get_client()
    agent = SuperpowersAgent(client, project_root=args.project, verbose=True)
    result = agent.run(args.task)
    print("\n" + "─" * 70)
    print(result.final_output)
    if args.show_code:
        print("\n=== Generated Code ===\n")
        print(result.code[:3000])


def cmd_gsd(args) -> None:
    from skills import GSDAgent
    client = get_client()
    agent = GSDAgent(client, project_root=args.project, verbose=True)
    result = agent.run(args.task)
    print("\n" + "─" * 70)
    print(result.final_output)
    if result.scope_warnings:
        print("\n⚠ Scope warnings:")
        for w in result.scope_warnings:
            print(f"  {w}")
    if result.security_blocks:
        print("\n⛔ Security blocks:")
        for b in result.security_blocks:
            print(f"  {b}")


def cmd_review(args) -> None:
    from skills import ReviewAgent
    client = get_client()
    agent = ReviewAgent(client, project_root=args.project, verbose=True)
    if args.ultra:
        result = agent.ultra_review(base=args.base)
    else:
        result = agent.review(base=args.base)
    if not args.verbose:
        print(f"\n{result.total_findings} findings. Run with --verbose for details.")


def cmd_context(args) -> None:
    from skills import ContextMode
    import sys as _sys
    client = get_client()
    mode = ContextMode(client, verbose=True)
    content = args.content or _sys.stdin.read()
    if not content.strip():
        print("ERROR: provide --content or pipe content via stdin.")
        sys.exit(1)
    compressed = mode.compress(content, content_type=args.type)
    print("\n─── Compressed output ───")
    print(compressed)


def cmd_mem(args) -> None:
    from skills import ClaudeMem
    client = get_client()
    mem = ClaudeMem(
        db_path=args.db,
        project=args.project,
        client=client,
        verbose=True,
    )

    if args.mem_cmd == "store":
        mem_id = mem.store(
            type=args.type,
            summary=args.summary,
            detail=args.detail or "",
            importance=args.importance,
        )
        print(f"Stored memory #{mem_id}")

    elif args.mem_cmd == "capture":
        text = args.text or sys.stdin.read()
        ids = mem.capture(text)
        print(f"Captured {len(ids)} memories: {ids}")

    elif args.mem_cmd == "search":
        results = mem.search(args.query, limit=args.limit)
        if not results:
            print("No memories found.")
        for r in results:
            print(f"  #{r['id']:4d} [{r['type']:10s}] {r['summary']}")
            if r.get("detail"):
                print(f"       {r['detail'][:100]}")

    elif args.mem_cmd == "inject":
        context = mem.inject_context(args.task)
        print(context or "(no relevant memories)")

    elif args.mem_cmd == "stats":
        stats = mem.stats()
        print(f"Total memories: {stats['total']}  project={stats['project']}")
        print("By type:")
        for t, n in stats.get("by_type", {}).items():
            print(f"  {t:15s}: {n}")
        print("\nTop memories:")
        for m in stats.get("top_memories", []):
            print(f"  [{m['importance']}] {m['summary'][:70]}  (accessed {m['access_count']}x)")

    elif args.mem_cmd == "dump":
        print(mem.dump(limit=args.limit))

    elif args.mem_cmd == "delete":
        mem.delete(args.id)
        print(f"Deleted memory #{args.id}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="6 Claude Code skills as runnable Python agents.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = p.add_subparsers(dest="command", required=True)

    # skill-creator
    sc = sub.add_parser("skill-creator", help="Generate a SKILL.md from a plain-English description.")
    sc.add_argument("description", help="What the skill should do.")
    sc.add_argument("--output", "-o", help="Output file path (default: auto-named).")

    # superpowers
    sp = sub.add_parser("superpowers", help="Plan → TDD → Implement → 2-pass self-review.")
    sp.add_argument("task", help="Coding task to complete.")
    sp.add_argument("--project", default=".", help="Project root directory.")
    sp.add_argument("--show-code", action="store_true", help="Print generated code.")

    # gsd
    gsd = sub.add_parser("gsd", help="Decompose and dispatch via isolated sub-agents.")
    gsd.add_argument("task", help="Task to decompose and execute.")
    gsd.add_argument("--project", default=".", help="Project root directory.")

    # review / ultra-review
    rv = sub.add_parser("review", help="Code review of the current git diff.")
    rv.add_argument("--ultra", action="store_true", help="Run 4 parallel specialist reviewers.")
    rv.add_argument("--base", default="HEAD", help="Git base ref (default: HEAD).")
    rv.add_argument("--project", default=".", help="Git repo directory.")
    rv.add_argument("--verbose", "-v", action="store_true", help="Print all findings.")

    sub.add_parser("ultra-review", help="Alias for: review --ultra").set_defaults(
        command="review", ultra=True, base="HEAD", project=".", verbose=True
    )

    # context
    ctx = sub.add_parser("context", help="Compress content to signal only.")
    ctx.add_argument("--type", default="auto",
                     choices=["html", "log", "json", "diff", "shell", "auto"],
                     help="Content type (default: auto-detect).")
    ctx.add_argument("--content", help="Content to compress (or pipe via stdin).")

    # mem
    mem_p = sub.add_parser("mem", help="Cross-session memory: store, search, inject.")
    mem_p.add_argument("--db", default=".claude_mem.db", help="SQLite database path.")
    mem_p.add_argument("--project", default="", help="Project namespace.")
    mem_sub = mem_p.add_subparsers(dest="mem_cmd", required=True)

    mem_store = mem_sub.add_parser("store", help="Store a memory manually.")
    mem_store.add_argument("type", choices=list(
        ("decision", "bug_fix", "file_edit", "learning", "preference", "task")
    ))
    mem_store.add_argument("summary")
    mem_store.add_argument("--detail", default="")
    mem_store.add_argument("--importance", type=int, default=5)

    mem_cap = mem_sub.add_parser("capture", help="Auto-extract memories from text.")
    mem_cap.add_argument("text", nargs="?", help="Text to extract from (or pipe via stdin).")

    mem_srch = mem_sub.add_parser("search", help="Search memories.")
    mem_srch.add_argument("query")
    mem_srch.add_argument("--limit", type=int, default=10)

    mem_inj = mem_sub.add_parser("inject", help="Get relevant context for a task.")
    mem_inj.add_argument("task")

    mem_sub.add_parser("stats", help="Show memory statistics.")

    mem_dump = mem_sub.add_parser("dump", help="Dump all memories.")
    mem_dump.add_argument("--limit", type=int, default=50)

    mem_del = mem_sub.add_parser("delete", help="Delete a memory by id.")
    mem_del.add_argument("id", type=int)

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    print(BANNER)

    dispatch = {
        "skill-creator": cmd_skill_creator,
        "superpowers": cmd_superpowers,
        "gsd": cmd_gsd,
        "review": cmd_review,
        "context": cmd_context,
        "mem": cmd_mem,
    }

    fn = dispatch.get(args.command)
    if fn:
        fn(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
