# SPDX-License-Identifier: MIT
"""
Local smoke test: invoke the Strands agent on a small subset of golden
questions and print generated vs expected responses side-by-side.

Usage:
    cd backend/lambda/response-generator/tests
    set -a && source ../../../.env && set +a
    python test_local.py
"""
import json
import os
import sys
import textwrap
import datetime

# Fix Windows console unicode encoding
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# --- env defaults (override via .env) ----------------------------------------
os.environ.setdefault("KNOWLEDGE_BASE_ID", "WREQE3H2JK")
os.environ.setdefault("BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-6")
os.environ.setdefault("CRAWLER_BUCKET_NAME",
    "kcmochatbotcrawlerstack-webcrawlercrawlerdatabucke-ubbyqsqf45mm")
os.environ.setdefault("CRAWLER_BUCKET_PREFIX", "test-kb-docs/kb-data-source/")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent import _invoke_agent  # noqa: E402

GOLDEN_FILE = os.path.join(os.path.dirname(__file__), "golden_questions.json")

# Pick a small subset by ID for quick smoke testing (override with CLI args)
DEFAULT_IDS = ["C1.1", "C1.2", "C2.2", "R2.1", "R4.2"]

SEP = "=" * 72
SUBSEP = "-" * 72


def load_golden(ids: list[str]) -> list[dict]:
    with open(GOLDEN_FILE, encoding="utf-8") as f:
        data = json.load(f)
    all_q = data["questions"]
    if ids:
        return [q for q in all_q if q["id"] in ids]
    return all_q


def run_one(q: dict, idx: int, total: int) -> dict:
    qid = q["id"]
    title = q["title"]
    inquiry = q["inquiry"]
    golden = q["golden_response"]

    print(f"\n{SEP}")
    print(f"[{idx}/{total}] {qid} — {title}")
    print(f"{SEP}")
    print(f"INQUIRY:\n{textwrap.fill(inquiry, width=80)}\n")

    result = {"id": qid, "title": title, "golden": golden,
              "generated": None, "error": None, "kb_connected": False}

    try:
        generated = _invoke_agent(
            email_id=f"local-test-{qid}",
            subject=title,
            body=inquiry,
        )
        result["generated"] = generated

        # Simple heuristic: did the agent actually use KB content?
        fail_phrases = [
            "knowledge base is returning error",
            "knowledge base is returning a system error",
            "knowledge base is not returning",
            "returning errors across all",
            "requires manual staff handling",
            "unable to retrieve",
        ]
        lower_gen = generated.lower()
        kb_failed = any(p in lower_gen for p in fail_phrases)
        result["kb_connected"] = not kb_failed

        print(f"GENERATED RESPONSE:")
        print(textwrap.indent(textwrap.fill(generated.strip(), width=76), "  "))
        print(f"\n{SUBSEP}")
        print(f"GOLDEN RESPONSE:")
        print(textwrap.indent(textwrap.fill(golden.strip(), width=76), "  "))
        print(f"\n  KB Connected: {'YES' if not kb_failed else 'NO — agent could not retrieve from KB'}")

    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(f"  ERROR: {result['error']}")

    return result


def main():
    # Accept IDs from CLI args, or use defaults
    ids = sys.argv[1:] if len(sys.argv) > 1 else DEFAULT_IDS
    if ids == ["all"]:
        questions = load_golden([])
    else:
        questions = load_golden(ids)

    if not questions:
        print(f"No matching questions for IDs: {ids}")
        print("Available IDs: pass 'all' to run everything, or specific IDs like C1.1 C2.2")
        sys.exit(1)

    print(f"\nKCMO Agent Local Test")
    print(f"KB ID    : {os.environ['KNOWLEDGE_BASE_ID']}")
    print(f"Model    : {os.environ['BEDROCK_MODEL_ID']}")
    print(f"Questions: {len(questions)}")
    print(f"IDs      : {[q['id'] for q in questions]}")

    results = []
    for i, q in enumerate(questions, 1):
        results.append(run_one(q, i, len(questions)))

    # Summary
    print(f"\n{SEP}")
    print("SUMMARY")
    print(SEP)
    total = len(results)
    kb_ok = sum(1 for r in results if r["kb_connected"])
    errors = sum(1 for r in results if r["error"])
    print(f"  Total:        {total}")
    print(f"  KB Connected: {kb_ok}/{total}")
    print(f"  KB Failed:    {total - kb_ok - errors}/{total}")
    print(f"  Errors:       {errors}/{total}")

    for r in results:
        status = "OK" if r["kb_connected"] else ("ERR" if r["error"] else "KB_FAIL")
        print(f"  [{status:>7}] {r['id']} — {r['title']}")

    # Save results
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    outfile = f"local_test_{ts}.json"
    with open(outfile, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\nResults saved to: {outfile}")


if __name__ == "__main__":
    main()
