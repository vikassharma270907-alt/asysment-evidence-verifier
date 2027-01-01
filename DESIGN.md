# Architecture & Design Notes

```mermaid
flowchart LR
    H["Official Harness<br/>(stdio JSON-lines, /data:ro)"] --> C["copilot.py<br/>EvidenceCopilot"]
    C --> CL["claims.py<br/>Resume, Identity, Duration & JD"]
    C --> GR["git_reader.py<br/>Hardened git main + numstat +<br/>credits + mutation finder"]
    CL --> EV["evidence.py<br/>Code/Commit/Build verifier<br/>+ strict abstention"]
    GR --> EV
    EV --> SC["scoring.py<br/>Interleaved Qs + Custom remap +<br/>Two-Key Lock + Weighted Rank"]
    C --> SA["sanitize.py<br/>Zero-width scrub + Injection quarantine +<br/>4-gram echo/README + Negation check"]
    SA --> SC
    SC -->|"Single-line ASCII JSON<br/>+ SHA-256 report digest"| H
```

## Key Engineering Decisions
1. **Pure stdlib Python 3.11 over small local CPUs LLMs:** Competitors testing 0.6B–4B models on CPU exceeded the 20 s turn limit (24–90 s/turn). Separating deterministic proof extraction from adaptive probing yields exact validated citations and sub-second execution.
2. **Git sandbox hardening:** Reads committed `main` blobs via `git cat-file blob main:<path>` with `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_SYSTEM=/dev/null`, `core.hooksPath=/dev/null`, `core.fsmonitor=false`, `log.showSignature=false`, `gpg.program=/bin/true`, `protocol.allow=never`, `--no-textconv`, `--no-ext-diff`, `selectors`-bounded stdout/stderr, and pre-read `ls-tree -l` blob-size checks. Docker runs as non-root `USER 10001:10001`.
3. **Abstention & two-key `Not Author` lock:** Coverage percentages (`"100% unit test coverage"`) and throughput claims (`"3.6M reads/sec"`) stay `unverifiable` (citing failing builds when applicable). `Not Author` requires >=2 independent adverse signals (and respects `CREDITS.md` / `NOTICE` whole-repo attribution). Squashed single-commit repos, short/nervous answers, and build failures never accuse `Not Author` alone.
4. **Anti-cheat & fluency-blind answer pipeline:**
   - Zero-width/bidi character stripping before regex detection.
   - Indirect & direct prompt-injection quarantine (`zero_weight`, exact file:line citation).
   - 4-gram question-echo stripping (preserves core technical nouns not inside echoed 4-grams).
   - 4-gram README-copy cap (`>=0.65` overlap without repo-verified symbols → `1/4`).
   - Negation-window contradiction check (e.g., `"we do not use sqlite"` vs committed `sqlite3`).
   - Verified `file/path`, `snake_case`, and `CamelCase` symbol cues required for L3/L4; L2 understanding gates L3/L4 `design_reasoning`.
   - Keyword-stuffing rejection calibrated not to penalize terse genuine engineers.
5. **Interleaved question planner & custom `copilot` remapping:** Round-robin interleaves `understanding`, risk diagnostics (failing build, contradicted claim, third-party `LICENSE`/`package.json` mismatch, multi-author commit share), history-first diff probes (skipping dotfiles/docs), single-line mutation/counterfactual probes (`!=→==`, `<=→<`, `and→or`), `design_reasoning`, and `job_fit`. `asked()` remaps custom human interviewer questions to the referenced repo and area.
6. **Stateless weighted `rank()` & tamper-evident digest:** Reads only `job_description` and `reports` (`Must-have = 2×`, `Nice-to-have = 1×`), ranks `Author > Inconclusive > Not Author` (with uncertainty note), uses authored-project **share** (not raw count), handles malformed reports safely, and breaks ties deterministically by `candidate_id`. Every report carries a SHA-256 `integrity.digest` over core decision fields.

## Measured Results (Verified 1 Jan 2027 — Matches `BENCHMARKS.json`)
- **Unit, security, eval, viewer & bonus-sourcing tests:** **55/55 passing** (`0.258 s`, `unittest discover`), including 46 core tests (compound normalization, safe Python AST edit-effect & cross-file call edges, `MAX_FOLLOW_UPS=2`, soft-notice aggregation, `verify_report_digest()`, bidi/homoglyph injection, `git log -z`, `Co-authored-by:`, dynamic tests, symlink/FIFO guard, refusal guards), 6 offline `bonus_sourcing` tests, and 3 eval/viewer tests.
- **Natural & adversarial eval suite (`eval/run_eval.py`):** **32/32 passed** (`100.0%`, `0` false accepts, `0` false rejects, injection precision `1.00` / recall `1.00`, refusal safety `5/5`, presentation invariance `[4, 4, 4]`).
- **Official harness (6 samples × 2 modes = `12/12`):** all exit `0`, **0 problems**, **0 run warnings**.
  - **Peak RSS (logged to `stderr`):** **`20.22–20.38 MB`** (`0` GPU / VRAM).
  - **Latency (`BENCHMARKS.json`):** `start` median **`259.1 ms`** / max **`319.06 ms`** (limit `600,000 ms`); `suggest` median **`0.28 ms`** / max **`0.44 ms`** (limit `20,000 ms`); `asked` max **`0.34 ms`**; `record` max **`1.35 ms`**; `notes` max **`0.46 ms`**; `report` median **`10.59 ms`** / max **`12.42 ms`**.
- **Reproducibility (`harness repro`):** `candidate_01` (`1.003 s`) and `candidate_06` (`0.813 s`) **identical**.
- **Ranking (`harness rank`, 6 candidates, shared JD, reversed order):** **`0.114 s`**, exit `0`, **order-invariant**.
- **Claim audit improvement (baseline → upgraded, `copilot` briefs):**
  - `candidate_01`: `V=4, C=0, U=3` → `V=7, C=0, U=0`
  - `candidate_02`: `V=3, C=0, U=4` → `V=7, C=0, U=0` (+ flagged `23%` / `8/34` multi-author team repo)
  - `candidate_03`: `V=4, C=0, U=3` → `V=7, C=0, U=0`
  - `candidate_04`: `V=2, C=3, U=2` → `V=4, C=3, U=0` (+ caught `README.md:17` & `jotter/app.py` injections + Redis/JWT/K8s contradictions)
  - `candidate_05`: `V=4, C=0, U=3` → `V=7, C=0, U=0` (+ flagged `99%` bulk churn, `0.01d vs ~90d` duration gap, `LICENSE:3` `"Corwin Aldaine"`)
  - `candidate_06`: `V=2, C=2, U=3` → `V=5, C=0, U=2` (`3.6M reads/sec` & `100% coverage` honestly abstained citing build exit `2`)

## Honest Known Limitations
- Pure lexical matching can still miss heavily paraphrased answers using synonyms outside the expanded `CONCEPT_ALIASES` + `_light_stem` rules.
- Static regex test counting detects dynamic/parameterized constructs (`subTest`, `pytest.mark.parametrize`, `@ParameterizedTest`, `it.each`, `TEST_P`, `t.Run`) and honestly marks under-counted claims `unverifiable`, but cannot predict runtime iteration counts.
- Cannot detect a live proxy friend answering on behalf of the candidate or fresh re-commits of unattributed external code without internet access.
- **Verified on real Docker & GitHub Actions CI (prior commit `649ca63`):** exact pinned `Dockerfile` built cleanly on Windows Docker Desktop `29.8.0` (`BUILD_RC=0`, **`26.3 s`**, **`312.3 MiB`** / `327,429,175 B` incl. `git 1:2.47.3-0+deb13u1`). GitHub Actions run `#8` / `53060767896` (`python 3.11.18`, `ubuntu-latest`, `26 s`, `0` annotations) passed unit tests, image build, `--network none` `rank`, and non-root `USER 10001` reading a `/data:ro` git repo. Re-verify CI after pushing this local feature batch (`eval/`, `demo_viewer/`, and `bonus_sourcing/` remain excluded via `.dockerignore`).
