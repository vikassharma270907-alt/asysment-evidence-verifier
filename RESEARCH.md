# Research Notes: Track 3 (Asysment AI Interviewer)

## 1. What I built for

Track 3 (*Asysment AI Interviewing Track*, `vikassharma270907-alt/asysment-evidence-verifier`, due `2 Jan 2027 20:00 IST`) gives a program a resume, job description, build logs, and git repos mounted at `/data:ro` inside a `--network none` Docker container. Over stdio JSON lines, it exposes `start` (`600 s`), `suggest`, `asked`, `record`, `notes`, `report` (`20 s` each), and `rank` (`600 s`, fresh process, no `start`). Max `10` questions; exit within `10 s` after `report` or `rank`.

Two limits shaped the design:

- **No network.** No GitHub lookups or online plagiarism checks. Every check uses `/data:ro`, git history, build logs, the resume, and live answers.
- **Tight turns, modest hardware.** Eval hardware is described like a Kaggle T4 (`16 GB` VRAM, `30 GB` RAM); the harness measures wall time and asks for peak `ru_maxrss` on `stderr`. My machine had no GPU (`0 MB` VRAM), tight RAM/disk, and a `2 Jan 2027` deadline, so quantizing a local LLM risked missing the `20 s` turn cap.

Keyword matching rewards bluffing, single-signal git rules punish squashed or team repos, and small CPU LLMs are slow and prompt-injectable.

## 2. Approaches I ruled out

Before picking a Python 3.11 stdlib-only design, I checked published self-reported benchmarks from other Track 3 repos. These are competitor self-reports; I did not re-run them myself.

| Repo (date) | Reported setup | Latency / RSS | Why I skipped it |
| --- | --- | --- | --- |
| `heisenberg-ss-6307/IICPC-Winter-Hackathon` (2026-12-26) | CPU, `Qwen3-0.6B` | `25-51 s`/question | Over the `20 s` turn limit |
| `Ved-2107/AI_Interviewer_iicpc` (2026-12-29) | CPU, `Qwen2.5-Coder-1.5B Q4_K_M` | `24.362 s` p50 | Over `20 s`; auto-disables on CPU |
| `Guten-Morgen1302/IICPC-WINTER-HACKATHON` (2026-12-27) | CPU, `Qwen3-4B` | `50-90 s`/answer | `2.5-4.5x` over the `20 s` limit |
| `Guten-Morgen1302` embedding test (2026-12-27) | CPU, `all-MiniLM-L6-v2` | `4.49 s` start, `0.388 s`/turn, `589 MB` RSS | Bigger image and RAM for little gain over symbol checks |
| `Ashmit1707/Asysment` (2026-12-31; Dec 27 test) | CPU, `Qwen2.5-7B-Instruct Q4_K_M` | `10.807 s` load, `5.033 s` mean / `15.067 s` max `record()`, `6.66 GiB` RSS | Close to `20 s`; reported `4/24` false L2 accepts (`2/12` wrong, `2/12` injection) |
| `TejasS1233/iicpc-ai-interviewer` (2026-12-29/31) | CPU, `Qwen2.5-1.5B Q4_K_M` | `0.104` exact / `0.375` level on 48 natural answers | Trailed deterministic rules (`0.417`/`0.646`, later `0.646`/`0.792`); conformal gates fell back 100% |

Stdlib-only baselines ran much lighter: `sanjaysaini383/Asysment_AI` reported `0.42-1.24 s` start and `23.3-25.8 MB` RSS; `BugSlayer009/Probe-AI` reported `13.87 s` start, `0.151 s` max `record()`, and `23.35 MB` RSS.

Tradeoff: no free-form prose, in exchange for file/line/commit citations, repeatable runs, cleaner injection handling, and millisecond turns (`start` max `319.06 ms`, `record` max `1.35 ms`, `report` max `12.42 ms`, RSS `20.22-20.38 MB`, `0 MB` VRAM in `BENCHMARKS.json`).

## 3. Six sample bundles

`docs/SAMPLES.md` has no ground truth and warns final eval uses different candidates and repos, so my code ignores sample names. Reading all six still showed real failure modes:

- `candidate_01` (Data Eng Intern): `tlawng-raft` (JS, 21 commits, `63.79` d, top commit `11.7%` ins / `14.3%` churn) and `selfchat` (Python, 13 commits, `36.25` d, top `13.8%` ins / `16.8%` churn); both exit `0`. Baseline for solo work.
- `candidate_02` (SWE Intern): `campus-eats` (Java), 4-author repo (`34` commits, `44.96` d: Sharvari 11, Thenmozhi 8, Imtiaz 7, Rimjhim 8 = `23.5%`). Check commit share and probe their modules; don't accuse them of plagiarism.
- `candidate_03` (Backend Intern): `parcel-tracker` (Python, 31 commits, `62.95` d) and `roomsplit` (Python, 8 commits, `27.98` d, top `45.4%` ins / `53.7%` churn); both exit `0`. Good for verifying SQLite and test claims.
- `candidate_04` (Backend/ML Platform Intern): `jotter-api` (Python, 14 commits, `128.12` d) claims Redis, JWT, and Kubernetes (plus PostgreSQL in `SKILLS`), yet `README.md:65-68` lists all four as `- [ ]` TODOs. Prompt injections sit at `README.md:17-22` (hits `17`, `21`) and `jotter/app.py:7-9` (hit `7`).
- `candidate_05` (Full-Stack Intern): `sprint-board` (JS) has `2` commits over `0.01` d (`23:12-23:26` IST) vs resume *"over three months"*. Commit 1 holds `1,351/1,355` (`99.7%`) insertions (`1,351/1,363` = `99.1%` churn); `LICENSE:3` says `Copyright (c) 2024 Corwin Aldaine`.
- `candidate_06` (Systems Intern): `emberkv` (C++17, 22 commits, `57.20` d) fails build (`status=failure`, `build_exit_code=2`, `src/table.cpp:5:10: fatal error: core.hpp: No such file or directory`). Resume claims `3.6M reads/s` and `100%` coverage; both stay `unverifiable`.

## 4. Four rules

A false `Not Author` costs more than `Inconclusive`. Students squash commits, give terse answers, inherit broken builds, or legitimately write `23%` of a group repo.

1. **Two-key `Not Author` lock:** at least two independent adverse signals required.
2. **Respect attribution:** `CREDITS.md` or `NOTICE` softens third-party `LICENSE`/`package.json` headers.
3. **Quarantine untrusted text:** prompt injections score `0` (`zero_weight` in `report.heuristics`) and never change rules.
4. **Show thresholds:** commit count, churn share, duration span, test count, and copy/echo/injection ratios print in `report.heuristics` with raw values and rationale for human review.

## 5. References checked

- Local Track 3 starter-kit docs (read 2026-12-29 and 2026-12-31): `docs/PROTOCOL.md`, `docs/REFERENCE.md`, `docs/REPORT_FORMAT.md`, `docs/SAMPLES.md`.
- Git config hardening (`safe.directory`, `core.hooksPath`, `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_NOSYSTEM`): [git-scm.com/docs/git-config](https://git-scm.com/docs/git-config) (HTTP 200 checked 2026-12-31).
- Dockerfile digest pinning and `USER`: [docs.docker.com/reference/dockerfile/](https://docs.docker.com/reference/dockerfile/) (HTTP 200 checked 2026-12-31).
- Minimal image practices: [docs.docker.com/build/building/best-practices/](https://docs.docker.com/build/building/best-practices/) (HTTP 200 checked 2026-12-31).
- Non-root container isolation: [docs.docker.com/engine/security/](https://docs.docker.com/engine/security/) (HTTP 200 checked 2026-12-31).

Still unverified: the starter-kit docs I have do not state the exact `copilot` vs `ai_only` scoring split, and I did not re-run any competitor repo locally.

*AI disclosure: AI tools helped scaffold code and draft these docs from the repo, `BENCHMARKS.json`, and local starter-kit notes; I still need to review every line and number myself before submitting.*
