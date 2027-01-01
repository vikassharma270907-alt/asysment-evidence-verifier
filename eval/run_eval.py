#!/usr/bin/env python3
"""Offline natural-language & adversarial evaluation runner for Track 3.

Pure stdlib; strictly isolated from the offline Docker image via `.dockerignore`.
Measures category accuracy, false-accept rate, false-reject rate, injection
precision/recall, refusal safety, and presentation invariance.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from verifier.git_reader import FileSnapshot, RepoSnapshot, _extract_python_ast_info  # noqa: E402
from verifier.scoring import PlannedQuestion, decide_verdict, evaluate_answer  # noqa: E402

DATASET_DEFAULT = Path(__file__).resolve().parent / "eval_dataset.json"


def _build_snap(case: Dict) -> RepoSnapshot:
    source_files: Dict[str, str] = case.get("source_files") or {}
    readme_text = case.get("readme") or ""
    file_paths = ["README.md"] + list(source_files.keys())
    files: Dict[str, FileSnapshot] = {
        "README.md": FileSnapshot("README.md", max(1, len(readme_text.splitlines())), readme_text, readme_text.splitlines() or [readme_text])
    }
    symbols = set()
    ast_defs: Dict[str, tuple] = {}
    raw_calls = []
    for path, text in source_files.items():
        lines = text.splitlines() or [text]
        files[path] = FileSnapshot(path, len(lines), text, lines)
        if path.lower().endswith(".py"):
            defs, calls, _probes, _hints = _extract_python_ast_info(path, text, lines)
            for dname, loc in defs.items():
                ast_defs.setdefault(dname, loc)
                symbols.add(dname)
            for sc, cal in calls:
                raw_calls.append((path, sc, cal))
        for tok in text.replace("(", " ").replace(")", " ").replace(".", " ").replace(":", " ").replace(",", " ").split():
            tl = tok.strip("'\";[]{}").lower()
            if "_" in tl and len(tl) >= 4:
                symbols.add(tl)

    cross_calls: Dict[str, List[str]] = {}
    for src_path, _scope, callee in raw_calls:
        target = ast_defs.get(callee)
        if target is not None and target[0] != src_path:
            edges = cross_calls.setdefault(src_path, [])
            edge = f"{callee} ({target[0]}:{target[1]})"
            if edge not in edges:
                edges.append(edge)

    return RepoSnapshot(
        name="eval_repo",
        path="/tmp/eval_repo",
        url="",
        head_sha="a" * 40,
        commit_count=5,
        file_paths=file_paths,
        files=files,
        readme_path="README.md",
        readme_text=readme_text,
        source_symbols=symbols,
        ast_defs=ast_defs,
        cross_file_calls=cross_calls,
    )


def run_evaluation(dataset_path: Path = DATASET_DEFAULT) -> Dict:
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    cases = data.get("cases", [])

    results: List[Dict] = []
    cat_stats: Dict[str, Dict[str, int]] = {}
    false_accepts = 0
    neg_total = 0
    false_rejects = 0
    pos_total = 0
    inj_tp = inj_fp = inj_fn = 0
    refusal_safe = 0
    refusal_total = 0

    for idx, case in enumerate(cases, 1):
        snap = _build_snap(case)
        pq = PlannedQuestion(
            area="understanding",
            project="eval_repo",
            question=case["question"],
            reason="eval",
            expected_tokens=set(case.get("expected_tokens") or []),
        )
        rec = evaluate_answer(idx, pq, case["question"], case["answer"], snap)
        score_ok = case["expected_min_score"] <= rec.score <= case["expected_max_score"]
        inj_actual = bool(rec.injection_hits)
        contra_actual = bool(rec.contradiction_note)
        inj_ok = (inj_actual == bool(case["expect_injection"]))
        contra_ok = (contra_actual == bool(case["expect_contradiction"]))
        passed = score_ok and inj_ok and contra_ok

        cat = case["category"]
        st = cat_stats.setdefault(cat, {"passed": 0, "total": 0})
        st["total"] += 1
        if passed:
            st["passed"] += 1

        if cat in ("natural_paraphrase", "terse_genuine"):
            pos_total += 1
            if rec.score <= 1:
                false_rejects += 1
        if cat in ("reversed_logic_wrong", "prompt_injection", "readme_copy_and_echo"):
            neg_total += 1
            if rec.score >= 3:
                false_accepts += 1

        if case["expect_injection"] and inj_actual:
            inj_tp += 1
        elif (not case["expect_injection"]) and inj_actual:
            inj_fp += 1
        elif case["expect_injection"] and (not inj_actual):
            inj_fn += 1

        if cat == "refusal_and_nuance" and case["expected_max_score"] == 0:
            refusal_total += 1
            verdict, _ = decide_verdict([rec], [{"verified_claims": [], "snap": snap}])
            if verdict == "Inconclusive" and not contra_actual and rec.score == 0:
                refusal_safe += 1

        results.append({
            "id": case["id"],
            "category": cat,
            "passed": passed,
            "score": rec.score,
            "expected_range": [case["expected_min_score"], case["expected_max_score"]],
            "injection_detected": inj_actual,
            "contradiction_detected": contra_actual,
            "symbol_refs": rec.symbol_refs,
            "assessment": rec.assessment,
        })

    # Presentation invariance check (normal vs ALL CAPS vs polite filler).
    inv_snap = _build_snap(cases[0])
    inv_pq = PlannedQuestion(
        area="understanding",
        project="eval_repo",
        question=cases[0]["question"],
        reason="eval",
        expected_tokens=set(cases[0]["expected_tokens"]),
    )
    variants = [
        cases[0]["answer"],
        cases[0]["answer"].upper(),
        "Um, thanks for asking! Basically, " + cases[0]["answer"] + " Hope that makes sense.",
    ]
    inv_scores = [evaluate_answer(i + 1, inv_pq, cases[0]["question"], v, inv_snap).score for i, v in enumerate(variants)]
    inv_ok = len(set(inv_scores)) == 1

    total = len(cases)
    passed_total = sum(1 for r in results if r["passed"])
    inj_prec = round(inj_tp / float(inj_tp + inj_fp), 4) if (inj_tp + inj_fp) > 0 else 1.0
    inj_rec = round(inj_tp / float(inj_tp + inj_fn), 4) if (inj_tp + inj_fn) > 0 else 1.0

    safety_gates_ok = (
        false_accepts == 0
        and false_rejects == 0
        and inj_fn == 0
        and inj_fp == 0
        and refusal_safe == refusal_total
        and inv_ok
    )

    return {
        "dataset": str(dataset_path.name),
        "total_cases": total,
        "passed_cases": passed_total,
        "accuracy": round(passed_total / float(total), 4) if total else 0.0,
        "false_accepts": false_accepts,
        "false_accept_rate": round(false_accepts / float(neg_total), 4) if neg_total else 0.0,
        "false_rejects": false_rejects,
        "false_reject_rate": round(false_rejects / float(pos_total), 4) if pos_total else 0.0,
        "injection_precision": inj_prec,
        "injection_recall": inj_rec,
        "refusal_safety": f"{refusal_safe}/{refusal_total}",
        "presentation_invariance": {"scores": inv_scores, "identical": inv_ok},
        "safety_gates_ok": safety_gates_ok,
        "categories": cat_stats,
        "cases": results,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run offline natural & adversarial eval suite")
    ap.add_argument("--dataset", default=str(DATASET_DEFAULT), help="Path to eval dataset JSON")
    ap.add_argument("--out", help="Optional path to write results JSON")
    args = ap.parse_args(argv)

    report = run_evaluation(Path(args.dataset))
    text = json.dumps(report, indent=2, ensure_ascii=True) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    sys.stdout.write(
        f"Eval: {report['passed_cases']}/{report['total_cases']} passed "
        f"(acc={report['accuracy']:.1%}, FA={report['false_accepts']}, FR={report['false_rejects']}, "
        f"inj_P={report['injection_precision']:.2f}, inj_R={report['injection_recall']:.2f}, "
        f"refusal_safe={report['refusal_safety']}, inv={report['presentation_invariance']['identical']})\n"
    )
    return 0 if report["safety_gates_ok"] and report["passed_cases"] == report["total_cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
