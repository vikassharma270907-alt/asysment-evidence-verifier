# Isolated JD-to-GitHub Sourcing CLI (Optional +10 Bonus)

This directory is **strictly isolated** from the offline Track 3 Docker runtime (`--network none`):
- Excluded from the Docker image via `.dockerignore`.
- Never imported by `copilot.py` or `verifier/`.
- Pure Python `3.11` stdlib (`urllib.request` used only with explicit `--live`).

> **Scope note:** The verbatim bonus section of the original Track 3 problem-statement PDF was not stored locally; this standalone CLI implements the standard JD-sourcing pipeline referenced in public hackathon notes (vagueness refusal gate, `must_have`/`nice_to_have` extraction, non-fork public repo verification, denylist/redaction, and rate-limit handling).

## Usage

```bash
# Offline deterministic fixture run (default-safe, zero network):
python3 bonus_sourcing/source.py \
  --jd path/to/job_description.md \
  --offline-fixture bonus_sourcing/sample_fixture.json \
  --redact

# Explicit live GitHub REST API run (optional GITHUB_TOKEN env var supported, never logged):
python3 bonus_sourcing/source.py --jd path/to/job_description.md --live --max-candidates 5
```

## Exit Codes
- `0` — Success (JSON written to `--out` or `stdout`)
- `1` — Invalid args or I/O error
- `2` — Refused vague JD (`<2` concrete requirements/keywords)
- `3` — GitHub API rate limit / HTTP `403` or `429` in `--live` mode
