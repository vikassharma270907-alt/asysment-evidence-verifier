# Asysment AI Interviewer — Deterministic Evidence Verifier (Track 3)

Offline, zero-dependency, CPU-only **Track 3 (*Asysment AI Interviewer*)** submission for the **IICPC Winter AI Hackathon 2026** (built against the public starter-kit specification; independent project, no affiliation implied).

## Highlights
- **Offline pinned Docker:** `python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`, non-root `USER 10001:10001`, `--network none`, zero external Python packages.
- **Sub-second latency & tiny footprint:** `start` median `208.64 ms` / max `231.6 ms` (limit `600 s`), `max_turn` `<= 2.58 ms` (limit `20 s`), peak RSS `19.83–19.92 MB`, zero GPU/VRAM (see `BENCHMARKS.json`).
- **Grounded evidence only:** Every `verified` / `contradicted` claim cites committed `main` file/line spans, commit SHAs, or build logs validated by the official harness. Unreproducible claims (benchmarks, coverage %) remain **`unverifiable`**.
- **Anti-cheat & fairness:** Zero-width char scrubbing, prompt-injection quarantine (`zero_weight`), 4-gram question-echo stripping (preserving core technical nouns), README-copy cap, negation contradiction check, `CamelCase`/`snake_case`/path symbol verification, and L2-gated `design_reasoning`.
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
- `tests/test_interviewer.py` — 42 unit, security, and adversarial regression tests
- `tests/test_bonus_sourcing.py` — 5 offline tests for the isolated optional `+10` JD-sourcing bonus
- `bonus_sourcing/` — standalone JD-to-GitHub sourcing CLI (strictly isolated outside the Docker image via `.dockerignore`)
- `.dockerignore` — excludes `bonus_sourcing/`, `tests/`, `.github/`, and docs from the offline image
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
- `47/47` unit, security, adversarial, and offline bonus-sourcing tests passing (`unittest discover`).
- `12/12` official harness runs (`6` samples × `2` modes) exit `0`, `0` warnings, peak RSS `19.83–19.92 MB` (`BENCHMARKS.json`).
- `repro` (`candidate_01`, `candidate_06`) identical; shared-JD shuffled `rank` (`6` candidates, `0.111 s`) order-invariant.
- GitHub Actions CI (`actions/checkout@v7.0.1` + `actions/setup-python@v7.1.0`, Node 24-ready) ready to verify on push (prior commit `7c02eef` run `53024563284` passed).
