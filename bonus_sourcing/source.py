#!/usr/bin/env python3
"""Standalone, isolated JD-to-GitHub candidate sourcing CLI (optional +10 bonus).

Strictly isolated from the offline Track 3 Docker runtime (`--network none`):
- Excluded from the Docker image via `.dockerignore`.
- Never imported by `copilot.py` or `verifier/`.
- Supports deterministic `--offline-fixture <json>` (default-safe for tests/CI)
  and explicit `--live` public GitHub REST API search.

Exit codes:
  0  Success
  1  Invalid arguments / I/O error
  2  Job description refused as too vague (<2 concrete requirements)
  3  GitHub API rate limit or HTTP quota reached in --live mode
"""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Set, Tuple

MAX_INPUT_BYTES = 512 * 1024
MAX_API_BYTES = 2 * 1024 * 1024
API_TIMEOUT_S = 15

BULLET_RE = re.compile(r"^\s*[-*\u2022]\s+(\S.*)$")
SECTION_RE = re.compile(r"^\s*#+\s*(.+?)\s*$")
MUST_HEADER_RE = re.compile(r"\b(?:must[- ]have|required|requirements|minimum|qualifications|mandatory)\b", re.I)
NICE_HEADER_RE = re.compile(r"\b(?:nice[- ]to[- ]have|good[- ]to[- ]have|preferred|bonus|optional|plus)\b", re.I)
WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+#.-]{1,}")

KNOWN_TECH_KEYWORDS = frozenset({
    "python", "javascript", "typescript", "java", "c++", "cpp", "go", "golang",
    "rust", "c#", "sql", "sqlite", "postgres", "postgresql", "mysql", "redis",
    "mongodb", "docker", "kubernetes", "k8s", "linux", "git", "ci/cd", "grpc",
    "rest", "graphql", "fastapi", "flask", "django", "react", "nextjs", "next.js",
    "node", "nodejs", "pytorch", "tensorflow", "cuda", "triton", "llm", "rag",
    "compiler", "systems", "distributed", "networking", "tcp", "udp", "websocket",
    "security", "cryptography", "unittest", "pytest", "junit", "jest", "testing",
    "asyncio", "concurrency", "multithreading", "caching", "indexing", "wal",
    "parser", "lexer", "cli", "api", "backend", "frontend", "database", "ml",
})

VAGUE_PHRASES_RE = re.compile(
    r"\b(?:cool\s+stuff|rockstar|ninja|guru|10x|passionate|hardworking|team\s+player|good\s+vibes|fast\s+learner)\b",
    re.I,
)


def _read_regular_text(path: str, max_bytes: int = MAX_INPUT_BYTES) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("path is not a regular file")
        chunks: List[bytes] = []
        total = 0
        while total < max_bytes:
            buf = os.read(fd, min(65536, max_bytes - total))
            if not buf:
                break
            chunks.append(buf)
            total += len(buf)
        return b"".join(chunks).decode("utf-8", "replace")
    finally:
        os.close(fd)


def _extract_tech_tokens(text: str) -> List[str]:
    found: List[str] = []
    seen: Set[str] = set()
    for m in WORD_RE.finditer(text or ""):
        tok = m.group(0).lower().strip(".")
        if tok in KNOWN_TECH_KEYWORDS and tok not in seen:
            seen.add(tok)
            found.append(tok)
    return found


def parse_jd(jd_text: str) -> Tuple[List[Dict], List[str], Optional[str]]:
    """Return (requirements, tech_keywords, refusal_reason_or_None)."""
    if not jd_text or len(jd_text.strip()) < 25:
        return [], [], "Job description is too short (<25 chars) to extract concrete technical requirements."

    reqs: List[Dict] = []
    is_must = True
    all_tech: List[str] = []
    seen_tech: Set[str] = set()

    for line in jd_text.splitlines():
        hm = SECTION_RE.match(line)
        if hm:
            htxt = hm.group(1)
            if NICE_HEADER_RE.search(htxt):
                is_must = False
            elif MUST_HEADER_RE.search(htxt):
                is_must = True
            continue
        bm = BULLET_RE.match(line)
        if bm:
            txt = bm.group(1).strip()
            line_must = is_must
            if NICE_HEADER_RE.search(txt):
                line_must = False
            elif MUST_HEADER_RE.search(txt):
                line_must = True
            techs = _extract_tech_tokens(txt)
            if techs or len(txt.split()) >= 4:
                reqs.append({
                    "requirement": txt[:240],
                    "priority": "must_have" if line_must else "nice_to_have",
                    "keywords": techs,
                })
                for t in techs:
                    if t not in seen_tech:
                        seen_tech.add(t)
                        all_tech.append(t)

    # Fallback: scan plain prose if no markdown bullets exist.
    if not reqs:
        prose_tech = _extract_tech_tokens(jd_text)
        for t in prose_tech:
            if t not in seen_tech:
                seen_tech.add(t)
                all_tech.append(t)
            reqs.append({
                "requirement": f"Experience with {t}",
                "priority": "must_have",
                "keywords": [t],
            })

    if len(all_tech) < 2 and len(reqs) < 2:
        hint = " Contains only vague buzzwords." if VAGUE_PHRASES_RE.search(jd_text) else ""
        return reqs, all_tech, (
            f"Job description is too vague: found {len(reqs)} requirement(s) and {len(all_tech)} technical keyword(s); need >=2.{hint}"
        )
    if len(all_tech) < 1:
        return reqs, all_tech, (
            "Job description lacks concrete technical stack or skill keywords; refusing to run noisy GitHub searches."
        )
    return reqs, all_tech, None


def build_search_queries(requirements: List[Dict], tech_keywords: List[str], max_queries: int = 3) -> List[str]:
    """Build deterministic GitHub user search queries from must-have tech first."""
    must_kws: List[str] = []
    for r in requirements:
        if r["priority"] == "must_have":
            for k in r["keywords"]:
                if k not in must_kws:
                    must_kws.append(k)
    ordered = must_kws + [k for k in tech_keywords if k not in must_kws]
    queries: List[str] = []
    if len(ordered) >= 2:
        queries.append(f"language:{ordered[0]} {ordered[1]} repos:>1")
    for kw in ordered[:max_queries]:
        q = f"language:{kw} repos:>1" if kw in {"python", "javascript", "typescript", "java", "go", "rust", "c++"} else f"{kw} repos:>1"
        if q not in queries:
            queries.append(q)
        if len(queries) >= max_queries:
            break
    return queries[:max_queries]


def _redact_login(login: str) -> str:
    digest = hashlib.sha256(login.encode("utf-8")).hexdigest()[:8]
    return f"candidate_{digest}"


def _load_denylist(path: Optional[str]) -> Set[str]:
    if not path:
        return set()
    raw = _read_regular_text(path, max_bytes=64 * 1024)
    return {ln.strip().lower() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")}


def _github_get_json(url: str, token: Optional[str]) -> Dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "iicpc-track3-bonus-sourcing/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT_S) as resp:
            data = resp.read(MAX_API_BYTES + 1)
            if len(data) > MAX_API_BYTES:
                raise RuntimeError("GitHub API response exceeded size cap")
            return json.loads(data.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            rem = exc.headers.get("X-RateLimit-Remaining", "")
            raise PermissionError(f"GitHub API rate limited or forbidden (HTTP {exc.code}, remaining={rem or 'unknown'})") from exc
        raise RuntimeError(f"GitHub API HTTP {exc.code}") from exc


def fetch_live_profiles(queries: List[str], max_candidates: int, denylist: Set[str]) -> List[Dict]:
    """Fetch public GitHub users and repos for explicit --live mode only."""
    token = os.environ.get("GITHUB_TOKEN") or None
    seen_logins: Set[str] = set()
    profiles: List[Dict] = []

    for q in queries:
        if len(profiles) >= max_candidates:
            break
        enc = urllib.parse.urlencode({"q": q, "per_page": str(min(10, max_candidates * 2))})
        payload = _github_get_json(f"https://api.github.com/search/users?{enc}", token)
        for item in payload.get("items", []):
            login = str(item.get("login", "")).strip()
            if not login or login.lower() in seen_logins or login.lower() in denylist:
                continue
            seen_logins.add(login.lower())
            repos_raw = _github_get_json(
                f"https://api.github.com/users/{urllib.parse.quote(login)}/repos?sort=updated&per_page=10",
                token,
            )
            repos = repos_raw if isinstance(repos_raw, list) else []
            profiles.append({
                "login": login,
                "profile_url": str(item.get("html_url", f"https://github.com/{login}")),
                "repos": [
                    {
                        "name": str(r.get("name", "")),
                        "url": str(r.get("html_url", "")),
                        "description": str(r.get("description") or ""),
                        "language": str(r.get("language") or ""),
                        "topics": list(r.get("topics") or []),
                        "fork": bool(r.get("fork")),
                        "archived": bool(r.get("archived")),
                    }
                    for r in repos
                    if isinstance(r, dict)
                ],
            })
            if len(profiles) >= max_candidates:
                break
    return profiles


def score_candidates(
    profiles: List[Dict],
    requirements: List[Dict],
    denylist: Set[str],
    redact: bool,
    max_candidates: int,
) -> List[Dict]:
    """Verify public repos against extracted JD requirements (Must=2x, Nice=1x)."""
    results: List[Dict] = []
    for prof in profiles:
        if not isinstance(prof, dict):
            continue
        login = str(prof.get("login", "")).strip()
        if not login or login.lower() in denylist:
            continue
        repos = [
            r for r in (prof.get("repos") or [])
            if isinstance(r, dict) and not r.get("fork") and not r.get("archived")
        ]
        weighted_hits = 0.0
        weighted_total = 0.0
        req_evidence: List[Dict] = []

        for req in requirements:
            w = 2.0 if req["priority"] == "must_have" else 1.0
            kws = set(req.get("keywords") or [])
            if not kws:
                continue
            weighted_total += w
            matched_repo = None
            matched_kws: List[str] = []
            for r in repos:
                blob = " ".join([
                    str(r.get("name", "")),
                    str(r.get("description", "")),
                    str(r.get("language", "")),
                    " ".join(str(t) for t in (r.get("topics") or [])),
                    str(r.get("readme_snippet", "")),
                ]).lower()
                hits = sorted(k for k in kws if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", blob))
                if len(hits) > len(matched_kws):
                    matched_kws = hits
                    matched_repo = r
            if matched_repo and matched_kws:
                frac = len(matched_kws) / float(len(kws))
                weighted_hits += w * frac
                req_evidence.append({
                    "requirement": req["requirement"],
                    "priority": req["priority"],
                    "repo": str(matched_repo.get("name", "")),
                    "url": str(matched_repo.get("url", "")),
                    "matched_keywords": matched_kws,
                })

        score = round((weighted_hits / weighted_total) * 100.0, 1) if weighted_total > 0 else 0.0
        shown_id = _redact_login(login) if redact else login
        shown_url = "redacted" if redact else str(prof.get("profile_url") or f"https://github.com/{login}")
        results.append({
            "candidate": shown_id,
            "profile_url": shown_url,
            "score_pct": score,
            "non_fork_repos_checked": len(repos),
            "matched_requirements": req_evidence,
            "caveat": "Public metadata signal only; run the offline Track 3 interviewer on cloned repos before making authorship claims.",
        })

    results.sort(key=lambda r: (-r["score_pct"], -len(r["matched_requirements"]), r["candidate"]))
    return results[:max_candidates]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Isolated JD-to-GitHub candidate sourcing CLI (optional bonus)")
    ap.add_argument("--jd", required=True, help="Path to job description markdown/text file")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline-fixture", help="JSON file containing candidate profiles/repos (no network)")
    mode.add_argument("--live", action="store_true", help="Query public GitHub REST API (explicit network opt-in)")
    ap.add_argument("--denylist", help="Optional newline-delimited GitHub usernames to exclude")
    ap.add_argument("--redact", action="store_true", help="Hash GitHub logins and omit profile URLs in output")
    ap.add_argument("--max-candidates", type=int, default=5, help="Maximum candidates to return (1..20)")
    ap.add_argument("--out", help="Optional output JSON file (default: stdout)")
    args = ap.parse_args(argv)

    max_c = max(1, min(20, args.max_candidates))
    try:
        jd_text = _read_regular_text(args.jd)
        denylist = _load_denylist(args.denylist)
    except OSError as exc:
        print(json.dumps({"error": f"Failed reading input file: {exc}"}), file=sys.stderr)
        return 1

    reqs, tech_kws, refusal = parse_jd(jd_text)
    if refusal is not None:
        print(json.dumps({"status": "refused", "reason": refusal, "requirements_found": len(reqs), "keywords_found": tech_kws}))
        return 2

    queries = build_search_queries(reqs, tech_kws)
    try:
        if args.offline_fixture:
            fixture = json.loads(_read_regular_text(args.offline_fixture))
            profiles = fixture.get("profiles", []) if isinstance(fixture, dict) else []
            source_mode = "offline_fixture"
        else:
            profiles = fetch_live_profiles(queries, max_c, denylist)
            source_mode = "github_live"
    except PermissionError as exc:
        print(json.dumps({"status": "rate_limited", "reason": str(exc)}), file=sys.stderr)
        return 3
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}), file=sys.stderr)
        return 1

    ranked = score_candidates(profiles, reqs, denylist, redact=args.redact, max_candidates=max_c)
    payload = {
        "status": "ok",
        "mode": source_mode,
        "isolated_from_docker": True,
        "requirements": reqs,
        "queries": queries,
        "candidates": ranked,
    }
    text = json.dumps(payload, indent=2, ensure_ascii=True) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
