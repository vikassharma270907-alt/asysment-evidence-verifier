# Solution: Track 3 Interviewer

## 1. Architecture and offline container

The submission uses Python `3.11` stdlib plus `git`, with zero external Python packages and zero GPU requirement. Code is split into a thin JSON-lines router (`copilot.py`, 709 lines) and five modules under `verifier/`:

- `sanitize.py` (288 lines): bounded file reads (`O_NOFOLLOW | O_NONBLOCK | S_ISREG` for `rank()`), invisible/bidi stripping, `NFKC` + homoglyph folding, prompt-injection detection, 4-gram echo/README overlap checks, and negation-window contradiction checks.
- `git_reader.py` (642 lines): hardened read-only git inspector reading committed `main` blobs via `git cat-file blob`, NUL-delimited `git log -z --numstat`, attribution and `Co-authored-by:` scanning, static + dynamic test detection, diff hints, and multi-language mutation finder.
- `claims.py` (244 lines): resume identity hints, claimed duration parsing, JD Must-have vs Nice-to-have extraction, and resume-to-repo project matching.
- `evidence.py` (409 lines): claim verifier matching code/commit/build evidence, expanded `CONCEPT_ALIASES` + light stemming, and strict abstention on throughput and coverage percentages.
- `scoring.py` (696 lines): interleaved question planner, custom human-question remapper, answer evaluator, two-key verdict lock, L2-gated skill levels, stateless weighted `rank()`, and SHA-256 report digest.

The `Dockerfile` double-pins `python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`, installs only `git`, creates system user `appuser` (`10001:10001`), sets `HOME=/tmp`, `PYTHONDONTWRITEBYTECODE=1`, and `PYTHONUNBUFFERED=1`, and runs as non-root `USER 10001:10001`. Request lines on `stdin` are capped at `16 MiB` (`MAX_REQUEST_BYTES`).

## 2. Hardened git reader and claim verification

Untrusted repositories can contain malicious hooks, `fsmonitor` scripts, textconv filters, external diff drivers, GPG programs, oversized blobs, or fake commit-message delimiters. `run_git()` neutralizes these on every call by setting `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_SYSTEM=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_OPTIONAL_LOCKS=0`, and passing `-c safe.directory=*`, `core.hooksPath=/dev/null`, `core.fsmonitor=false`, `core.pager=cat`, `core.editor=/bin/true`, `core.attributesFile=/dev/null`, `core.excludesFile=/dev/null`, `diff.external=`, `log.showSignature=false`, `gpg.program=/bin/true` (plus `openpgp`/`x509`/`ssh`), and `protocol.allow=never`.

Stdout and stderr are drained concurrently via `selectors.DefaultSelector()` with hard caps (`4 MiB` stdout, `64 KiB` stderr, `15 s` timeout). Blobs are capped at `256 KiB` after pre-checking sizes with `git ls-tree -l`, at most `160` files are scanned per repo, and at most `200` commits are listed. Git failures (`RuntimeError`, `TimeoutError`) are caught cleanly instead of crashing `start()`.

To stop fake commit-message delimiters from injecting `CommitInfo` records, `_read_commits()` uses NUL-delimited `git log -z` and validates SHAs against `HEX40_RE` (`^[0-9a-f]{40}$`). Every `verified` or `contradicted` claim must point to committed `main` code, a real commit SHA, or a build log line. Throughput claims (`BENCH_RE`, e.g. `3.6M reads/s`) and coverage percentages (`PCT_COV_RE`, e.g. `100% coverage`) are never guessed from source; they stay `unverifiable`, citing a failing build log when present.

## 3. Question planner, anti-cheat, and scoring

`build_question_queue()` interleaves questions across projects and areas (`understanding`, `ownership`, `design_reasoning`, `job_fit`) via round-robin bucketing. Priority probes ask about risk signals first: failing builds, contradicted claims, unmatched third-party attributions (`LICENSE` or `package.json`), minority commit share on multi-author repos, history-first commit diff probes, and single-line mutation/counterfactual probes (e.g., flipping a condition in committed source). In `copilot` mode up to `10` questions run; in `ai_only` mode the queue targets `6` questions (`AI_ONLY_TARGET_QUESTIONS = 6`). When a human interviewer asks a custom question via `asked()`, `remap_asked_question()` maps it back to the matching repo and skill area.

Each candidate answer passes through `sanitize.py` and `scoring.py` before scoring (`0-4`):

- **Prompt-injection quarantine:** `fold_for_detection()` strips invisible/bidi characters (`U+200B-U+200F`, `U+202A-U+202E`, `U+2060-U+2069`, `U+061C`, `U+00AD`, `U+FEFF`, `U+180E`, and all Unicode `Cf` characters), applies `NFKC`, and folds common Cyrillic/Greek homoglyphs before running `INJECTION_PATTERNS`. Hits are quarantined with `score=0` (labeled `zero_weight` in `report.heuristics`).
- **Whole-answer refusal guard:** Short non-answers (`idk`, `skip`, `pass`, `no idea`) score `0` without triggering a false `Not Author` lock.
- **Echo and README-copy guards:** Verbatim 4-gram overlap with the asked question (`>= 0.70`) or README (`>= 0.65`) without repo-verified symbols caps credit to stop pasted prose from scoring. Only contiguous echoed 4-grams are stripped, so real technical nouns like `sqlite` survive.
- **Negation contradiction check:** Flags answers that negate a term committed in source within a 3-word window (e.g., denying `sqlite` when `sqlite3` is in the repo), suppressed on verbatim README copies so a copied sentence cannot trigger a fake contradiction.
- **Symbol grounding & L2 gate:** `_count_verified_symbol_refs()` validates mentioned file paths, `snake_case`, `CamelCase`, `camelCase`, and backticked identifiers against actual repo contents for top scores. `skill_level_for_area()` caps `design_reasoning` at `L2` if tested `understanding` scored below `L2` (`< 1.6`).

## 4. Verdict lock, weighted `rank()`, and integrity digest

`decide_verdict()` returns `Inconclusive` whenever no substantive answers were recorded. `Not Author` requires **at least two independent adverse signals** among: prompt-injection attempt (`>= 1`), README-copied answers without symbol refs (`>= 2`), unmatched third-party license/author without `CREDITS`/`NOTICE` plus weak recall (`avg < 2.2`), answer contradicting committed code (`>= 1`), contradicted repo claims (`>= 2`) with weak recall (`avg < 2.0`, `>= 3` answers), or consistently ungrounded answers (`>= 4` answers, `avg <= 1.2`). `Author` requires `>= 2` answered turns, `avg >= 2.8`, `>= 1` verified repo claim, `0` contradictions, `0` injections, and `>= 1` repo-verified symbol reference.

`rank()` is stateless: it uses zero state from `start()` and reads only `job_description` (via `read_regular_text()`) and `reports`. It weights JD `must_have` items at `2x` and `nice_to_have` at `1x`, orders strictly `Author (2) > Inconclusive (1) > Not Author (0)`, compares authored-project **share** (not raw project count), prefers fewer contradicted project verdicts and more grounded evidence, and breaks ties by `candidate_id`. Malformed entries degrade safely instead of crashing.

Every report includes `integrity: {"algorithm": "sha256", "digest": ...}` computed over canonical ASCII JSON of `verdict`, `projects`, `skills`, `job_fit`, and `heuristics`. Peak RSS (`ru_maxrss / 1024`) is logged to `stderr` after `report()`.

## 5. Bugs hit and fixed

1. **Terse answers misflagged as keyword stuffing:** Testing compact genuine answers that named real file paths and functions tripped an early `connector_ratio < 0.08` check over `_PROSE_CONNECTORS`. Fixed by factoring in prose/symbol grounding in `_is_keyword_stuffed()`.
2. **README copy falsely triggered contradiction:** In adversarial QA, pasting `tlawng-raft`'s *"No libraries, no build step, no images."* matched generic words (`build`, `step`) as contradicted terms and unlocked a contradiction follow-up instead of the README-copy follow-up. Fixed by checking `readme_copy` first and suppressing negation-contradiction on verbatim README copies.
3. **Unicode bidi isolates and homoglyphs bypassed injection checks:** `U+2066` and Cyrillic lookalikes evaded raw regex matching. Fixed with full `Cf` stripping, `NFKC`, and `_CONFUSABLE_MAP`.
4. **Fake commit-message delimiters and `.gitignore` diff hints:** Switching `_read_commits()` to `git log -z` closed `\x1e/\x1f` subject spoofing, and skipping dotfiles/docs in `get_commit_diff_hint()` stopped probes from citing `.gitignore` instead of source files.

5. **Snake_case negation boundary miss & plural-before-`-ion` stemming (caught by new 32-case eval suite):** `\blru\b` missed `lru_evict` because `_` is a regex word character, and `_light_stem("transactions")` stopped at `"transaction"` instead of matching `_light_stem("transaction") == "transact"`. Fixed both in `verifier/sanitize.py` and `verifier/evidence.py`, bringing the eval suite from `30/32` to `32/32`.

## 6. Verified results

Numbers below come from `BENCHMARKS.json` (generated `2027-01-01T18:45:18Z`, `Python 3.11.2`, Linux `x86_64`), `eval/results.json`, `unittest`, local Docker Desktop `29.8.0`, and prior GitHub Actions run `#8` / `53060767896` (commit `649ca63`, `python 3.11.18`, `ubuntu-latest`):

- **Unit, security, eval, viewer & bonus tests:** `55/55` passing (`0.258 s`, `unittest discover`).
- **Natural & adversarial eval suite (`eval/run_eval.py`):** `32/32` passed (`100.0%`, `0` false accepts, `0` false rejects, injection P/R `1.00`/`1.00`, refusal safety `5/5`, presentation invariance `[4, 4, 4]`).
- **Official harness (`6` samples x `2` modes = `12/12`):** all exit `0`, `0` problems, `0` warnings; peak RSS **`20.22-20.38 MB`**, **`0 MB` VRAM**.
- **Per-method latency:** `start` median `259.1 ms` / max `319.06 ms` (limit `600,000 ms`); `suggest` median `0.28 ms` / max `0.44 ms`; `asked` median `0.22 ms` / max `0.34 ms`; `record` median `0.88 ms` / max `1.35 ms`; `notes` median `0.31 ms` / max `0.46 ms`; `report` median `10.59 ms` / max `12.42 ms`.
- **Reproducibility & ranking:** `repro` identical (`candidate_01` `1.003 s`, `candidate_06` `0.813 s`); shared-JD `rank` on 6 reversed-order candidates `0.114 s`, order-invariant.
- **Synthetic personas:** `8/8` matched (`genuine_author` `[4, 4]` and `terse_author` `[4, 2]` -> `Author`; `squashed`, `shy`, `keyword_bluffer`, `readme_skimmer` -> `Inconclusive`; `injection_plus_bluff` `[0, 1, 1, 1]` and `third_party_plus_weak_recall` `[1, 1, 1, 1]` -> `Not Author`). Presentation invariance across normal, ALL CAPS, and filler/polite variants: `[4, 4, 4]` identical.
- **Docker & CI:** Pinned image built cleanly on local Docker `29.8.0` (`26.3 s`, `312.3 MiB`), and prior GitHub Actions run `#8` (`53060767896`, commit `649ca63`, `0` annotations) passed unit tests, image build, `--network none` `rank`, and non-root `USER 10001` reading a `/data:ro` git repo (`26 s` total). Re-verify CI after pushing this local batch.

| Candidate | Baseline (V/C/U) | Final (V/C/U) | Key generic finding |
| --- | :---: | :---: | --- |
| `candidate_01` | `4/0/3` | `7/0/0` | Canvas/append-only JSONL claims verified in source |
| `candidate_02` | `3/0/4` | `7/0/0` | Java test runner counted + 4-author repo (`23.5%` share; `23%` in statement text) flagged |
| `candidate_03` | `4/0/3` | `7/0/0` | SQLite schema, paise math, and unit tests verified |
| `candidate_04` | `2/3/2` | `4/3/0` | Redis/JWT/K8s contradicted + `README.md:17-22` (hit `17`, `21`) & `jotter/app.py:7-9` (hit `7`) quarantined |
| `candidate_05` | `4/0/3` | `7/0/0` | `99.1%` bulk churn (`99.7%` of insertions), `0.01 d` vs ~3 mo span gap, `LICENSE:3` `Corwin Aldaine` |
| `candidate_06` | `2/2/3` | `5/0/2` | Build exit `2` (`core.hpp`) cited; throughput & coverage kept `unverifiable` |

## 7. Known limitations

- **Hardened `git log -z` with `Co-authored-by:` support:** Parses commit bodies (`%b`) cleanly without control-char spoofing, credits pair-programmed commits toward `candidate_commit_share` without double counting, and flags multi-language mutation probes (`===`/`!==`, `&&`/`||`, `<=`/`>=`, `==`/`!=`, `and`/`or`).
- **Pure lexical matching & dynamic tests:** Expanded `CONCEPT_ALIASES` + `_light_stem` cover common backend/systems terms, and `DYNAMIC_TEST_RE` flags `subTest`, `parametrize`, `@ParameterizedTest`, `it.each`, `TEST_P`, and `t.Run`, but runtime loop counts and heavily paraphrased wording outside those rules still remain limited.
- Without network access, fresh re-commits of unattributed external code or a live proxy person answering off-camera cannot be detected.

AI disclosure: I used AI tools to help draft these docs from the repository code, `BENCHMARKS.json`, and local starter-kit docs, and reviewed the figures and test results against the codebase.
