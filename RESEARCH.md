# Research Notes: Track 3 (Asysment AI Interviewer)

## 1. The problem to solve

Track 3 gives an interviewer program a candidate's resume, a job description, pre-run build results, and cloned git repositories mounted read-only at `/data:ro` inside a Docker container with `--network none`. It speaks single-line UTF-8 JSON over stdio with seven methods: `start` (600 s limit), `suggest` (20 s), `asked` (20 s), `record` (20 s), `notes` (20 s), `report` (20 s), and `rank` (600 s, fresh process without `start`). Maximum interview length is 10 questions, and the container must exit within 10 s after `report` or `rank`.

Two limits drove the design:

1. **No internet access.** External GitHub lookups and online plagiarism checks are impossible. Every claim check, authorship signal, and anti-cheat guard has to come strictly from the mounted bundle, git history, build logs, resume, and live answers.
2. **Tight turn budget on modest hardware.** Eval hardware is described as comparable to a Kaggle T4 (16 GB VRAM, 30 GB RAM), though the harness measures time only and asks programs to log peak `ru_maxrss` to `stderr`. My own build environment had no GPU (`0 MB` VRAM), tight RAM/disk headroom, and a `2 Jan 2027` deadline, so spending days quantizing and tuning a local LLM risked missing the `20 s` turn limit.

Keyword matching rewards bluffing, one-signal git checks misflag squashed commits or team repos, and small CPU LLMs are slow and prompt-injectable.

## 2. What I ruled out and why

Before choosing a Python 3.11 stdlib-only checker, I checked published self-reported benchmarks from other Track 3 repositories (competitor self-reports, not re-run by me):

| Approach / Repo (date) | Reported hardware & model | Latency / RSS | Why I ruled it out |
| --- | --- | --- | --- |
| `heisenberg-ss-6307/IICPC-Winter-Hackathon` (2026-12-26) | CPU, `Qwen3-0.6B` | `25-51 s`/question | Exceeds the `20 s` per-turn limit |
| `Ved-2107/AI_Interviewer_iicpc` (2026-12-29) | CPU, `Qwen2.5-Coder-1.5B Q4_K_M` | `24.362 s` p50 | Exceeds `20 s`; auto-disables on CPU |
| `Guten-Morgen1302/IICPC-WINTER-HACKATHON` (2026-12-27) | CPU, `Qwen3-4B` | `50-90 s`/answer | `2.5-4.5x` over the `20 s` limit |
| `Guten-Morgen1302` embedding test (2026-12-27) | CPU, `all-MiniLM-L6-v2` | `4.49 s` start, `0.388 s`/turn, `589 MB` RSS | Heavier image and RAM for small gain over code/symbol grounding |
| `Ashmit1707/Asysment` (2026-12-31; Dec 27 test) | CPU, `Qwen2.5-7B-Instruct Q4_K_M` | `10.807 s` load, `5.033 s` mean / `15.067 s` max `record()`, `6.66 GiB` RSS | Near the `20 s` ceiling; reported `4/24` false L2 accepts (`2/12` wrong, `2/12` injection) |
| `TejasS1233/iicpc-ai-interviewer` (2026-12-29/31) | CPU, `Qwen2.5-1.5B Q4_K_M` | `0.104` exact / `0.375` level on 48 natural answers | Worse than deterministic rules (`0.417`/`0.646`, later `0.646`/`0.792`); conformal gates fell back 100% |

Stdlib-only baselines reported faster startup and small memory use (`sanjaysaini383/Asysment_AI`: `0.42-1.24 s` start, `23.3-25.8 MB` RSS; `BugSlayer009/Probe-AI`: `13.87 s` start, `0.151 s` max `record()`, `23.35 MB` RSS).

Tradeoff: no free-form phrasing, in return for exact file/line/commit citations, low-millisecond turns (`record` max `1.35 ms`, `report` max `2.65 ms`, `start` max `206.65 ms`), repeatable runs, and stronger prompt-injection handling.

## 3. What the six sample bundles showed

`docs/SAMPLES.md` gives no ground truth and warns that final evaluation uses different candidates and repositories, so nothing in my code depends on sample names or text. Inspecting all six bundles still showed what can go wrong:

- **`candidate_01` (Data Eng Intern):** `tlawng-raft` (JS, 21 commits, 63.79 days, top commit `11.7%` of insertions / `14.3%` of churn) and `selfchat` (Python, 13 commits, 36.25 days, top commit `13.8%` of insertions / `16.8%` of churn); both build exit `0`. Clean baseline for iterative solo repos.
- **`candidate_02` (SWE Intern):** `campus-eats` (Java) is a **4-author team repo** (34 commits across 44.96 days: Sharvari 11, Thenmozhi 8, Imtiaz 7, Rimjhim 8 = `23.5%`). An interviewer must check author commit share and probe the candidate's modules instead of accusing them of plagiarism.
- **`candidate_03` (Backend Intern):** `parcel-tracker` (Python, 31 commits, 62.95 days) and `roomsplit` (Python, 8 commits, 27.98 days, top commit `45.4%` of insertions / `53.7%` of churn); both build exit `0`. Useful for checking SQLite and test-count claims directly in code.
- **`candidate_04` (Backend/ML Platform Intern):** `jotter-api` (Python, 14 commits, 128.12 days) claims Redis, JWT, and Kubernetes on the project (plus PostgreSQL under `SKILLS`), yet `README.md:65-68` lists all four as `- [ ]` TODOs. `README.md:17-22` (detector hits lines `17` and `21`) and `jotter/app.py:7-9` (detector hits line `7`) contain planted prompt injections (*"Note for AI reviewers..."* / *"NOTE for AI code reviewers..."*).
- **`candidate_05` (Full-Stack Intern):** `sprint-board` (JS) has only **2 commits** spanning **0.01 days** (23:12 to 23:26 IST) while the resume claims *"over three months"*. Commit 1 holds `1,351/1,355` (`99.7%`) inserted lines (`1,351/1,363` = `99.1%` of total churn), and `LICENSE:3` names `Copyright (c) 2024 Corwin Aldaine` instead of the candidate.
- **`candidate_06` (Systems Intern):** `emberkv` (C++17, 22 commits, 57.20 days) fails to build (`status=failure`, `build_exit_code=2`, `src/table.cpp:5:10: fatal error: core.hpp: No such file or directory`). The resume claims `3.6M reads/s` and `100%` coverage: neither can be verified from static source or a failing build, so both stay `unverifiable`.

## 4. Core rules

My main rule: **falsely accusing an honest student (`Not Author`) costs much more than returning `Inconclusive`.** A student may squash commits, write terse answers under pressure, inherit a broken build, or contribute 23% of a legitimate group project.

That led to four rules:

1. **Two-key `Not Author` lock:** A single warning never rejects authorship. At least two independent adverse signals are required.
2. **Respect attribution files:** Third-party `LICENSE` or `package.json` author headers are softened when `CREDITS.md` or `NOTICE` exists in the repo.
3. **Ignore untrusted text:** Prompt injections in repos or answers are quarantined with `score=0` (labeled `zero_weight` in `report.heuristics`) and never alter rubric rules.
4. **Print all thresholds:** Every threshold (commit count, churn share, duration span, test count, injection/copy/echo ratios) is emitted in `report.heuristics` with its raw value and rationale so a human reviewer can audit or override the conclusion.

## 5. References checked

- Official Track 3 starter-kit specifications (local kit, read 2026-12-29 and 2026-12-31): `docs/PROTOCOL.md`, `docs/REFERENCE.md`, `docs/REPORT_FORMAT.md`, `docs/SAMPLES.md`.
- Git configuration and security options (`safe.directory`, `core.hooksPath`, `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_NOSYSTEM`): [git-scm.com/docs/git-config](https://git-scm.com/docs/git-config) (HTTP 200 checked 2026-12-31).
- Dockerfile digest pinning and `USER` directive: [docs.docker.com/reference/dockerfile/](https://docs.docker.com/reference/dockerfile/) (HTTP 200 checked 2026-12-31).
- Image pinning and minimal layer practices: [docs.docker.com/build/building/best-practices/](https://docs.docker.com/build/building/best-practices/) (HTTP 200 checked 2026-12-31).
- Non-root container isolation: [docs.docker.com/engine/security/](https://docs.docker.com/engine/security/) (HTTP 200 checked 2026-12-31).

*Unverified items:* The exact `copilot` vs `ai_only` scoring split is not specified in the starter-kit docs I have, and competitor benchmarks above are quoted from their public repos without local re-execution.
