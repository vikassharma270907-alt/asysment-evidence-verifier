# Solution: Track 3 Interviewer

## 1. Layout and offline container

This submission (`vikassharma270907-alt/asysment-evidence-verifier`, commit `d4bdec5` on public `main`) runs on Python `3.11` stdlib plus `git`. No external Python packages, no GPU, and no network access.

Core runtime:

- `copilot.py` (`763`): JSON-lines router, turn loop, follow-up cap.
- `verifier/__init__.py` (`1`).
- `verifier/claims.py` (`244`): identity hints, duration parsing, JD `must_have`/`nice_to_have`, repo matching.
- `verifier/evidence.py` (`419`): committed code/commit/build verifier, `CONCEPT_ALIASES`, light stemming, abstention on throughput/coverage.
- `verifier/git_reader.py` (`743`): hardened git reader, `git log -z --numstat`, `Co-authored-by:` parsing, attribution/test detection, diff hints, mutation finder, non-executing Python `ast` index.
- `verifier/sanitize.py` (`350`): bounded reads (`O_NOFOLLOW | O_NONBLOCK | S_ISREG` in `rank()`), invisible/bidi stripping, `NFKC` + homoglyphs, `normalize_compounds()`, injection checks, 4-gram echo/README overlap, negation contradictions.
- `verifier/scoring.py` (`746`): question planner, remapping, scoring, `MAX_FOLLOW_UPS=2`, `aggregate_soft_notices()`, two-key verdict lock, L2 gate, stateless `rank()`, SHA-256 digest, `verify_report_digest()`.

Outside Docker via `.dockerignore`:

- `eval/run_eval.py` (`215`): 32-case natural/adversarial eval.
- `bonus_sourcing/source.py` (`463`): optional sourcing CLI (`--dry-run-queries`, `--min-score`, `--format markdown`, requirement breakdowns).
- `demo_viewer/generate_report_html.py` (`339`): zero-CDN, XSS-escaped HTML viewer.
- `tests/`: `test_interviewer.py` (`614`), `test_bonus_sourcing.py` (`126`), `test_eval_suite.py` (`51`).

`Dockerfile` pins `python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`, installs only `git`, runs as `appuser` (`USER 10001:10001`) with `HOME=/tmp`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`. `stdin` caps at `16 MiB` (`MAX_REQUEST_BYTES`).

## 2. Hardened git reader, AST index, and claim checks

Untrusted repos can ship malicious hooks, `fsmonitor` scripts, textconv filters, external diff drivers, GPG programs, huge blobs, or spoofed commit messages. Every `run_git()` call clears config with `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_SYSTEM=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, and `GIT_OPTIONAL_LOCKS=0`, plus `-c` overrides for `safe.directory=*`, `core.hooksPath=/dev/null`, `core.fsmonitor=false`, `core.pager=cat`, `core.editor=/bin/true`, `core.attributesFile=/dev/null`, `core.excludesFile=/dev/null`, `diff.external=`, `log.showSignature=false`, `gpg.program=/bin/true` (plus `openpgp`, `x509`, `ssh`), and `protocol.allow=never`.

`selectors.DefaultSelector()` drains stdout and stderr together under hard limits (`4 MiB` stdout, `64 KiB` stderr, `15 s` timeout). Blobs cap at `256 KiB` after `git ls-tree -l` size checks, with at most `160` files and `200` commits scanned per repo. Git failures raise caught errors instead of crashing `start()`.

`_read_commits()` uses `git log -z` with `HEX40_RE` (`^[0-9a-f]{40}$`) to stop spoofed delimiters. Commit bodies (`%b`) feed `Co-authored-by:` parsing toward `candidate_commit_share` without double counting. For Python files, non-executing `ast` parsing builds `ast_defs`, `cross_file_calls`, and `ast_edit_hints` (boundary/logic flips) without running candidate code.

Claims marked `verified` or `contradicted` must cite committed `main` code, a real SHA, or a build log. Throughput (`BENCH_RE`, e.g., `3.6M reads/s`) and coverage (`PCT_COV_RE`, e.g., `100% coverage`) stay `unverifiable`, citing failing build logs when present.

## 3. Question planning, anti-cheat, and scoring

`build_question_queue()` spreads questions across projects and rubric areas (`understanding`, `ownership`, `design_reasoning`, `job_fit`) via round-robin bucketing. Priority probes target risk first: failing builds, contradicted claims, unmatched third-party attributions (`LICENSE` or `package.json`), minority commit share on team repos, commit-diff probes, and single-line mutation questions (e.g., flipping a condition in committed code). `copilot` mode runs up to `10` questions; `ai_only` targets `6` (`AI_ONLY_TARGET_QUESTIONS = 6`). Follow-ups stay capped at `MAX_FOLLOW_UPS=2` so `ownership`, `design_reasoning`, and `job_fit` always keep room. When a human asks a custom question through `asked()`, `remap_asked_question()` maps it back to the matching repo and area.

Each answer runs through `sanitize.py` and `scoring.py` (`0-4`):

- `normalize_compounds()` folds spelling variants (`z-score`/`z score`, `rate-limit`/`rate_limit`, `write-ahead`/`write ahead`, `tradeoff`/`trade off`).
- `fold_for_detection()` strips invisible/bidi chars (`U+200B-U+200F`, `U+202A-U+202E`, `U+2060-U+2069`, `U+061C`, `U+00AD`, `U+FEFF`, `U+180E`, all Unicode `Cf`), applies `NFKC`, and folds Cyrillic/Greek homoglyphs before `INJECTION_PATTERNS`. Hits score `0` (`zero_weight`).
- Refusal guard: `idk`, `skip`, `pass`, `no idea` score `0` without tripping `Not Author`.
- Echo/README-copy guards: verbatim 4-gram overlap with the question (`>= 0.70`) or README (`>= 0.65`) without verified symbols caps credit; only contiguous 4-grams are stripped, keeping terms like `sqlite`.
- Negation check: flags denying a committed term within 3 words, suppressed on verbatim README copies.
- Symbol grounding & L2 gate: `_count_verified_symbol_refs()` checks paths, `snake_case`, `CamelCase`, `camelCase`, backticks, `ast_defs`, and `cross_file_calls`; `skill_level_for_area()` caps `design_reasoning` at `L2` if `understanding < 1.6`.
- `aggregate_soft_notices()` groups repeated soft notices instead of spamming report lists.

## 4. Verdict lock, stateless `rank()`, and integrity

`decide_verdict()` returns `Inconclusive` with no substantive answers. `Not Author` needs at least two adverse signals: prompt injection (`>= 1`), README-copied answers without symbol refs (`>= 2`), unmatched third-party license/author without `CREDITS`/`NOTICE` plus `avg < 2.2`, code-contradicting answer (`>= 1`), contradicted repo claims (`>= 2`) with `avg < 2.0` (`>= 3` answers), or ungrounded answers (`>= 4` answers, `avg <= 1.2`). `Author` needs `>= 2` answers, `avg >= 2.8`, `>= 1` verified claim, `0` contradictions, `0` injections, and `>= 1` verified symbol ref.

`rank()` holds zero state from `start()` and reads only `job_description` (via `read_regular_text()`) and `reports`. It weights `must_have` at `2x` and `nice_to_have` at `1x`, orders `Author (2) > Inconclusive (1) > Not Author (0)`, compares authored-project share instead of raw count, prefers fewer contradicted verdicts and more grounded evidence, and breaks ties by `candidate_id`. Malformed entries degrade safely.

Each report carries `integrity: {"algorithm": "sha256", "digest": ...}` over canonical ASCII JSON of `verdict`, `projects`, `skills`, `job_fit`, and `heuristics`. `verify_report_digest()` recomputes and checks that digest (used by the offline HTML viewer too). Peak RSS (`ru_maxrss / 1024`) logs to `stderr` after `report()`.

## 5. Five bugs I hit and fixed

1. **Terse answers flagged as keyword stuffing.** Genuine short answers naming real files and functions tripped an early `connector_ratio < 0.08` check over `_PROSE_CONNECTORS`. I updated `_is_keyword_stuffed()` to account for prose and symbol grounding.
2. **README copy turned into a contradiction.** Pasting `tlawng-raft`'s *"No libraries, no build step, no images."* matched generic words (`build`, `step`) as contradicted terms. Checking `readme_copy` first and suppressing negation-contradiction on verbatim README copies stopped that.
3. **Bidi isolates and homoglyphs bypassed regexes.** `U+2066` and Cyrillic lookalikes slipped past raw matching until I added full `Cf` stripping, `NFKC`, and `_CONFUSABLE_MAP`.
4. **Fake commit delimiters and `.gitignore` diff hints.** Switching `_read_commits()` to `git log -z` closed `\x1e/\x1f` spoofing. Skipping dotfiles and docs in `get_commit_diff_hint()` kept diff probes on real source files.
5. **Regex boundary miss and stemming mismatch (`30/32` -> `32/32`).** On the first run of `eval/run_eval.py`, `\blru\b` missed `lru_evict` because `_` counts as a word character, and `_light_stem("transactions")` stopped at `"transaction"` instead of matching `_light_stem("transaction") == "transact"`. Fixing both in `verifier/sanitize.py` and `verifier/evidence.py` brought the 32-case suite from `30/32` to `32/32`.

## 6. Verified results (`1 Jan 2027`)

From `BENCHMARKS.json` (generated `2027-01-01T18:45:18Z`, `Python 3.11.2`, Linux `x86_64`), GitHub Actions CI run `#16`, and a prior local Docker build:

- **Tests:** `55/55` passed in `0.258 s` (unit, security, AST, eval, viewer, and bonus sourcing).
- **Eval suite (`eval/run_eval.py`, `32` cases):** `32/32` (`100.0%`), `0` false accepts, `0` false rejects, injection precision `1.00` / recall `1.00`, refusal safety `5/5`, presentation invariance `[4, 4, 4]`.
- **Official harness (`6` samples x `2` modes = `12/12`):** all exit `0`, `0` problems, `0` warnings, peak RSS `20.22-20.38 MB`, `0 MB` VRAM.
- **Latency:** `start` median `259.1 ms` / max `319.06 ms` (limit `600,000 ms`); `suggest` median `0.28 ms` / max `0.44 ms`; `asked` median `0.22 ms` / max `0.34 ms`; `record` median `0.88 ms` / max `1.35 ms`; `notes` median `0.31 ms` / max `0.46 ms`; `report` median `10.59 ms` / max `12.42 ms`.
- **Reproducibility & ranking:** `candidate_01` (`1.003 s`) and `candidate_06` (`0.813 s`) matched identically; shared-JD `6`-candidate reversed-order `rank` ran in `0.114 s` with `order_invariant: true`, `rc=[0, 0]`.
- **Synthetic personas:** `8/8` matched (`genuine_author`, `terse_author` -> `Author`; `squashed`, `shy`, `keyword_bluffer`, `readme_skimmer` -> `Inconclusive`; `injection_plus_bluff`, `third_party_plus_weak_recall` -> `Not Author`).
- **Docker & CI:** Prior local Docker Desktop `29.8.0` build finished in `26.3 s` (`312.3 MiB`). Commit `d4bdec5` passed GitHub Actions CI run `#16` (`53183665006`) in `21 s` with `0` annotations: tests, pinned offline Docker build, `--network none` `rank`, and non-root `USER 10001` reading `/data:ro`.

| Candidate | Baseline (V/C/U) | Final (V/C/U) | Finding |
| --- | :---: | :---: | --- |
| `candidate_01` | `4/0/3` | `7/0/0` | Canvas/append-only JSONL claims verified in source |
| `candidate_02` | `3/0/4` | `7/0/0` | Java test runner counted; 4-author share (`23.5%`) flagged |
| `candidate_03` | `4/0/3` | `7/0/0` | SQLite schema, paise math, and unit tests verified |
| `candidate_04` | `2/3/2` | `4/3/0` | Redis/JWT/K8s contradicted; `README.md:17-22` (hits `17`, `21`) and `jotter/app.py:7-9` (hit `7`) quarantined |
| `candidate_05` | `4/0/3` | `7/0/0` | `99.1%` bulk churn (`99.7%` insertions), `0.01 d` vs ~3 mo span, `LICENSE:3` `Corwin Aldaine` |
| `candidate_06` | `2/2/3` | `5/0/2` | Build exit `2` (`core.hpp`) cited; throughput and coverage kept `unverifiable` |

## 7. Known limits

- `CONCEPT_ALIASES` and `_light_stem` cover common backend and systems wording, and `DYNAMIC_TEST_RE` spots `subTest`, `parametrize`, `@ParameterizedTest`, `it.each`, `TEST_P`, and `t.Run`. Heavily paraphrased answers and runtime loop counts still sit outside static matching.
- Multi-language mutation probes flag `===`/`!==`, `&&`/`||`, `<=`/`>=`, `==`/`!=`, and `and`/`or`, while deep `ast` hints only cover Python files.
- With no network, fresh re-commits of unattributed external code or an off-camera helper answering for the candidate cannot be detected.

*AI disclosure: AI tools helped scaffold code and draft these docs from the repo and `BENCHMARKS.json`; I still need to review the final text, code, and numbers myself before submitting.*
