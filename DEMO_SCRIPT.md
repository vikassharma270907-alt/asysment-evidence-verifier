# 2-Minute Demo Script — Asysment AI Interviewer (Track 3)

**Target length:** ~1:55–2:10 (for optional Google Form field #10)  
**Setup:** Open a terminal in `iicpc-track3-interviewer`, plus `demo_viewer/report_preview.html` in a browser tab.

## 0:00 – 0:20 | The Problem & Architecture
- **Show:** `DESIGN.md` Mermaid diagram (or repo root).
- **Say:** "Hi, I'm Vikas Sharma. For Track 3 — *Asysment AI Interviewer* — I built a deterministic, zero-dependency, CPU-only evidence verifier that runs completely offline inside a pinned non-root Docker image (`USER 10001`, `--network none`, ~20 MB peak RSS, zero GPU/VRAM)."
- **Key point:** "Instead of trusting a small CPU LLM that can hallucinate citations or fall for prompt injections, every `verified` or `contradicted` claim cites an exact committed `main` file/line span, commit SHA, or build log validated by the official harness."

## 0:20 – 0:50 | Hardened Verification, AST Probes & Anti-Cheat
- **Run:**
  ```bash
  PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q
  PYTHONDONTWRITEBYTECODE=1 python3 eval/run_eval.py
  ```
- **Say:** "Here are 55 unit, security, and regression tests plus a 32-case natural-language and adversarial eval suite — 0 false accepts, 0 false rejects, 100% injection precision and recall, and refusal safety across `idk`/`skip`/`pass`."
- **Highlight:** "It reads git safely with neutralized hooks/config/`gpg.program`, parses Python AST without executing code to build cross-file call edges and boundary edit-effect probes, handles hyphen/space compounds like `write-ahead` vs `write ahead`, and caps follow-ups at 2 to protect core rubric areas."

## 0:50 – 1:25 | Live Harness Run & Interactive Report Viewer
- **Show:** `demo_viewer/report_preview.html` (generated from `candidate_04`, with `eval/results.json` and `bonus_sourcing` embedded).
- **Say:** "Across all 6 sample candidates in both `copilot` and `ai_only` modes (12/12 runs), every run exits 0 with zero warnings and sub-3ms per-turn latency. In `candidate_04`, you can see the Redis/JWT/Kubernetes contradictions, quarantined prompt injections from `README.md` and `jotter/app.py`, the L2-gated skill bars, weighted Must-have 2× job fit, and the SHA-256 tamper-evident integrity badge."
- **Highlight:** "This standalone viewer also lets judges drop in any Track 3 `report.json` offline in their browser with zero CDN scripts."

## 1:25 – 1:45 | Isolated Optional Sourcing Bonus
- **Run:**
  ```bash
  python3 bonus_sourcing/source.py --jd path/to/jd.md \
    --offline-fixture bonus_sourcing/sample_fixture.json --format markdown
  ```
- **Say:** "Strictly outside the offline Docker image via `.dockerignore`, I added a standalone JD-to-GitHub sourcing CLI that refuses vague JDs (exit 2), scores non-fork repos with Must/Nice breakdowns, handles `--denylist`, `--redact`, `--min-score`, and `--dry-run-queries`."

## 1:45 – 2:00 | Honest Limitations & Close
- **Say:** "To stay honest on limitations: lexical matching can still miss heavily paraphrased answers outside its aliases, static test scans cannot predict runtime loop counts, and offline mode cannot detect a live proxy friend. Every single decision stays auditable via `heuristics` and SHA-256 report digests. Thanks!"
