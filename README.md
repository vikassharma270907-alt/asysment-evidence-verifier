# Asysment AI Interviewer — Deterministic Evidence Verifier (Track 3)

Offline, zero-dependency, CPU-only **Track 3 (*Asysment AI Interviewer*)** submission for the **IICPC Winter AI Hackathon 2026** (built against the public starter-kit specification; independent project, no affiliation implied).

## Highlights
- **Offline pinned Docker:** `python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`, non-root `USER 10001:10001`, `--network none`, zero external Python packages.
- **Sub-second latency & tiny footprint:** `start` median `259.1 ms` / max `319.06 ms` (limit `600 s`), `report` max `12.42 ms` / per-turn `<= 1.35 ms` (limit `20 s`), peak RSS `20.22–20.38 MB`, zero GPU/VRAM (see `BENCHMARKS.json`).
- **Grounded evidence only:** Every `verified` / `contradicted` claim cites committed `main` file/line spans, commit SHAs, or build logs validated by the official harness. Unreproducible claims (benchmarks, coverage %) remain **`unverifiable`**.
- **Anti-cheat, AST probing & fairness:** Zero-width/bidi/homoglyph scrubbing, prompt-injection quarantine (`zero_weight`), 4-gram question-echo stripping, compound spelling normalization (`z-score` / `z score`, `write-ahead` / `write ahead`, `tradeoff` / `trade off`), README-copy cap, snake_case-aware negation contradiction check, safe Python `ast` edit-effect & cross-file call-graph indexing (never executes candidate code), `MAX_FOLLOW_UPS=2` budget cap, soft-notice aggregation, and L2-gated `design_reasoning`.
- **Two-key authorship lock & attribution checks:** Flags multi-author commit share, third-party `LICENSE`/`package.json` mismatches (respecting `CREDITS.md`/`NOTICE`), bulk commit churn, and claimed-duration gaps as warnings/probes — never single-signal false accusations.
- **Hardened git sandbox:** Neutralizes repo-local config, hooks, fsmonitor, textconv, external diffs, GPG signature execution (`gpg.program=/bin/true`), parses `Co-authored-by:` commit trailers without double counting, and caps blob/stdout/stderr/stdin sizes.
- **Stateless weighted `rank()` & SHA-256 digest:** Weights `Must-have = 2×` vs `Nice-to-have = 1×` directly from the JD file, uses authored-project share (not raw count), handles malformed inputs safely, and keeps `Inconclusive > Not Author`.

## Documentation
- **[RESEARCH.md](RESEARCH.md)** — constraints, competitor CPU-LLM comparisons, sample-bundle findings, and references.
- **[SOLUTION.md](SOLUTION.md)** — architecture, git hardening, scoring/verdict rules, bugs fixed, and verified benchmarks.
- **[DESIGN.md](DESIGN.md)** — compact architecture diagram and summary metrics.
- **[BENCHMARKS.json](BENCHMARKS.json)** — reproducible latency, RSS, `repro`, `rank`, and 8-persona evaluation output.

## Layout
- `Dockerfile` — double-pinned non-root offline container image
- `copilot.py` — stdio JSON-lines router (`start`, `suggest`, `asked`, `record`, `notes`, `report`, `rank`)
- `verifier/` — `sanitize.py`, `git_reader.py`, `claims.py`, `evidence.py`, `scoring.py`
- `tests/test_interviewer.py` — 46 unit, security, AST, compound, follow-up, and adversarial regression tests
- `tests/test_bonus_sourcing.py` — 6 offline tests for the isolated optional `+10` JD-sourcing bonus
- `tests/test_eval_suite.py` — 3 tests covering the 32-case eval suite, `.dockerignore` isolation, and HTML viewer XSS escaping
- `eval/` — standalone natural-language & adversarial eval suite (`eval_dataset.json`, `run_eval.py`, `results.json`) — excluded from Docker
- `demo_viewer/` — self-contained zero-CDN offline HTML report viewer (`generate_report_html.py`, `report_preview.html`) — excluded from Docker
- `bonus_sourcing/` — standalone JD-to-GitHub sourcing CLI with `--dry-run-queries`, `--min-score`, `--format markdown`, and requirement breakdowns — excluded from Docker
- `DEMO_SCRIPT.md` — 2-minute walkthrough script for optional demo video submission
- `.dockerignore` — excludes `bonus_sourcing/`, `demo_viewer/`, `eval/`, `tests/`, `.github/`, and docs from the offline image
- `BENCHMARKS.json` — reproducible latency, RSS, `repro`, `rank`, and 8-persona eval metrics
- `DESIGN.md` — architecture notes and verified results
- `.github/workflows/ci.yml` — automated tests + `--network none` Docker build/smoke test

## Local Verification
```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v

# Against the official starter kit (all 6 sample candidates):
cd /path/to/starter-kit
python3 -m harness run --cmd "python3 /path/to/iicpc-track3-interviewer/copilot.py" \
  --candidate candidates/candidate_01 --mode copilot --script examples/scripts/demo_script.json
python3 -m harness repro --cmd "python3 /path/to/iicpc-track3-interviewer/copilot.py" \
  --candidate candidates/candidate_06 --script examples/scripts/demo_script.json
```

## Docker Build & Run
```bash
docker build -t submission .
python3 -m harness run --docker-image submission --script examples/scripts/demo_script.json
```

## Verification Status
- `55/55` unit, security, adversarial, AST, eval, viewer, and offline bonus-sourcing tests passing (`unittest discover`, `0.258 s`).
- `32/32` natural-language & adversarial eval suite passing (`100.0%`, `0` false accepts, `0` false rejects, `1.00` injection precision/recall, `5/5` refusal safe, presentation invariant; `eval/results.json`).
- `12/12` official harness runs (`6` samples × `2` modes) exit `0`, `0` warnings, `0` problems, peak RSS `20.22–20.38 MB` (`BENCHMARKS.json`, `2027-01-01T18:45:18Z`).
- `repro` (`candidate_01` `1.003 s`, `candidate_06` `0.813 s`) identical; shared-JD shuffled `rank` (`6` candidates, `0.114 s`) order-invariant.
- Remote GitHub Actions CI run `#8` (`53060767896`, commit `649ca63`, prior to local feature batch) passed `0` annotations; re-verify after pushing the new local changes.
