#!/usr/bin/env python3
"""Run the acceptance-target evaluation on the labelled datasets in eval/datasets/.

    python3 eval/run_eval.py                  rules only (free, deterministic) - compares with eval/baseline.json
    python3 eval/run_eval.py --ai             with Claude (needs credentials; spends money and reports the cost)
    python3 eval/run_eval.py --save-baseline  record the current results as the regression baseline
    python3 eval/run_eval.py --json out.json  also write the full report (every error, per dataset)

Exit code 1 when a target is missed or a metric regressed against the baseline.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from metz.evaluation import TARGETS, evaluate  # noqa: E402
from metz.llm import ClaudeClient  # noqa: E402

BASELINE = ROOT / "eval" / "baseline.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ai", action="store_true", help="use Claude (costs money)")
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--json", metavar="FILE")
    ap.add_argument("--dataset", action="append", help="only these dataset folder names")
    args = ap.parse_args()
    llm = None
    if args.ai:
        llm = ClaudeClient()
        if not llm.enabled:
            print(f"AI is not available: {llm.reason}")
            return 2
        print(f"Using {llm.classify_model} - this spends API credit.")
    else:
        os.environ["METZ_DISABLE_AI"] = "1"
    rep = evaluate(llm, args.dataset)

    print(f"\nMETZ evaluation · mode: {rep['mode']} · {len(rep['datasets'])} dataset(s)\n")
    for name, r in rep["datasets"].items():
        c = r["counts"]
        print(f"  {r['name']}")
        print(f"    industry {r['industry']['got']} ({'ok' if r['industry']['ok'] else 'expected ' + str(r['industry']['expected'])})"
              f" · {c['eligible']} eligible lines, {c['correct']} correct · {c['escalated']}/{c['review_items']} uncertain "
              f"lines escalated · {c['auto_proposed']} auto-proposed ({c['auto_correct']} correct) · AI calls {r['ai']['calls']}"
              f" (${r['ai']['cost_usd']:.4f}) · {r['seconds']}s")
        for e in r["errors"][:8]:
            print(f"      ✗ {e['label'][:38]:38} expected {e.get('expected')!s:34} got {e.get('got')} ({e.get('method', '')})")
        if r["coa_missing"]:
            print(f"      chart is missing: {', '.join(map(str, r['coa_missing']))}")
    print("\n  Target                                              Result      Target   ")
    for key, v in rep["verdict"].items():
        val = f"{v['value']}%" if key not in {"financing_as_revenue", "unauthorized_posting"} else str(v["value"])
        tgt = f"{v['op']} {v['target']}{'%' if key not in {'financing_as_revenue', 'unauthorized_posting'} else ''}"
        print(f"  {'PASS' if v['pass'] else 'FAIL'}  {v['label']:46} {val:>10}  {tgt:>8}")
    print(f"\n  Isolation checks: {rep['isolation']['passed']}/{rep['isolation']['total']} · AI cost ${rep['ai_cost_usd']:.4f}")

    status = 0 if rep["passed"] else 1
    if BASELINE.exists() and not args.save_baseline:
        base = json.loads(BASELINE.read_text())
        if base.get("mode") == rep["mode"]:
            worse = []
            for key, (_, op) in TARGETS.items():
                old, new = base["overall"].get(key), rep["overall"][key]
                if old is None:
                    continue
                if (op == ">=" and new < old - 0.05) or (op == "==" and new > old):
                    worse.append(f"{key}: {old} -> {new}")
            print("  Regression vs baseline: " + ("none" if not worse else "REGRESSED - " + "; ".join(worse)))
            status = status or (1 if worse else 0)
    if args.save_baseline:
        BASELINE.write_text(json.dumps({"mode": rep["mode"], "overall": rep["overall"], "generated_at": rep["generated_at"]},
                                       indent=1))
        print(f"  Baseline saved to {BASELINE.relative_to(ROOT)}")
    if args.json:
        Path(args.json).write_text(json.dumps(rep, indent=1, default=str))
        print(f"  Full report written to {args.json}")
    print()
    return status


if __name__ == "__main__":
    sys.exit(main())
