"""Deterministic claim verifier mapping resume claims to exact git/code/build proof."""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .claims import ResumeClaim
from .git_reader import FileSnapshot, RepoSnapshot
from .sanitize import has_text, normalize_compounds, read_text_bounded, token_set

MAX_BUILD_LOG_BYTES = 262_144  # 256 KiB bounded head+tail read for build logs

NUM_TESTS_RE = re.compile(r"\b(\d{1,4})\s+(?:unit(?:test)?|integration|regression|automated)?\s*tests?\b", re.I)
PCT_COV_RE = re.compile(r"\b(\d{1,3})\s*%\s*(?:unit\s+)?(?:test\s+)?coverage\b", re.I)
BENCH_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:million|k|thousand|m)?\s*(?:reads|writes|ops|req|requests)/(?:s|sec|second)\b", re.I)
BUGFIX_RE = re.compile(r"\b(?:found\s+and\s+)?fix(?:ed)?\s+(?:a\s+|an\s+)?([A-Za-z0-9_ -]{4,40})", re.I)

# High-signal concept synonyms so plain-English resume claims match real code identifiers.
CONCEPT_ALIASES: Dict[str, Tuple[str, ...]] = {
    "timestep": ("timestep", "dt", "fixed_dt", "step_ms", "1/60", "60"),
    "seeded": ("seed", "seeded", "rng", "mulberry", "lcg", "srand", "random"),
    "canvas": ("canvas", "getcontext", "requestanimationframe", "fillrect"),
    "append-only": ("append", "jsonl", "ndjson", "a+", "o_append", "ios::app"),
    "tombstone": ("tombstone", "deleted", "grave"),
    "wal": ("wal", "write_ahead", "write-ahead", "log_append", "replay", "fsync"),
    "crc": ("crc", "crc32", "checksum"),
    "compaction": ("compact", "compaction", "rewrite"),
    "lru": ("lru", "ordereddict", "list", "splice", "evict", "prev", "next"),
    "fifo": ("fifo", "queue", "deque"),
    "optimal": ("optimal", "belady", "farthest", "opt"),
    "clock": ("clock", "second_chance", "ref_bit", "hand"),
    "markdown": ("markdown", ".md", "export"),
    "pause": ("pause", "paused"),
    "touch": ("touchstart", "touchend", "pointerdown", "touch"),
    "hash": ("hash", "hashtable", "unordered_map", "open_address", "probe", "slot"),
    "rest": ("http", "httpserver", "createserver", "route", "router", "do_get", "do_post", "status", "json"),
    "sqlite": ("sqlite", "sqlite3", "foreign key", "create index", "create table"),
    "schema": ("create table", "foreign key", "primary key", "index"),
    "paise": ("paise", "paisa", "int", "integer", "cents", "amount"),
    "argparse": ("argparse", "argumentparser", "add_argument", "subparsers"),
    "pagination": ("limit", "offset", "page", "paginate"),
    "drag": ("dragstart", "dragover", "drop", "draggable"),
    "optimistic": ("rollback", "revert", "optimistic"),
    "icalendar": ("vevent", "vcalendar", "dtstart", "rrule", "ics"),
    "csv": ("csv", "split", "comma", "reader"),
    "regression": ("diff", "expected", "saved", "compare", "golden"),
    "stdlib": ("http.server", "sqlite3", "argparse", "unittest", "json", "csv", "re"),
    "access": ("access", "status", "latency", "p95", "percentile", "log"),
    "cache": ("cache", "cached", "memo", "memoize", "ttl", "evict", "lru"),
    "retry": ("retry", "backoff", "exponential", "attempt", "max_retries"),
    "concurrency": ("thread", "threading", "async", "await", "mutex", "lock", "semaphore", "worker", "pool", "goroutine", "channel"),
    "auth": ("auth", "oauth", "session", "token", "login", "password", "hash", "hmac", "bcrypt", "scrypt", "argon2"),
    "validation": ("validate", "validator", "schema", "sanitize", "parse", "check"),
    "serialization": ("json", "yaml", "toml", "protobuf", "msgpack", "serialize", "marshal", "encode", "decode"),
    "stream": ("stream", "websocket", "sse", "chunk", "pipe", "generator", "yield"),
    "rate-limit": ("ratelimit", "rate_limit", "throttle", "bucket", "window", "quota"),
    "index": ("index", "btree", "inverted", "lookup", "binary_search", "bisect"),
    "migration": ("migrate", "migration", "alter table", "schema_version", "upgrade"),
    "logging": ("logger", "logging", "trace", "span", "metric", "telemetry", "stderr"),
    "compression": ("compress", "gzip", "zlib", "deflate", "lz4", "rle"),
    "parser": ("parse", "parser", "lexer", "tokenize", "ast", "grammar", "regex"),
    "graph": ("graph", "bfs", "dfs", "dijkstra", "toposort", "adjacency", "edge", "node"),
    "cli": ("cli", "argparse", "flag", "command", "subcommand", "argv", "getopt"),
}


def _light_stem(token: str) -> str:
    """Minimal pure-stdlib suffix stemmer so inflected claims match code tokens."""
    t = (token or "").lower().strip()
    if len(t) < 5:
        return t
    # Strip trailing plural 's' first so 'transactions' and 'transaction' align cleanly.
    if t.endswith("ies") and len(t) >= 6:
        t = t[:-3] + "y"
    elif t.endswith("es") and len(t) >= 6 and t[-3] in ("s", "x", "z", "h"):
        t = t[:-2]
    elif t.endswith("s") and not t.endswith("ss") and len(t) >= 6:
        t = t[:-1]
    for suffix, min_stem in (
        ("ation", 4), ("ition", 4), ("ement", 4), ("ment", 4),
        ("izer", 4), ("ize", 4), ("ise", 4), ("ing", 4),
        ("ers", 4), ("ion", 4), ("ed", 4), ("es", 4),
    ):
        if t.endswith(suffix) and len(t) - len(suffix) >= min_stem:
            return t[:-len(suffix)]
    return t


@dataclass
class VerifiedClaim:
    claim: str
    raw_quote: str
    status: str  # "verified" | "contradicted" | "unverifiable"
    evidence: List[Dict] = field(default_factory=list)
    reason: str = ""


def _find_best_code_span(
    snap: RepoSnapshot,
    keywords: List[str],
    prefer_tests: bool = False,
) -> Optional[Tuple[str, int, int, int]]:
    """Return (path, start_line, end_line, match_score) from committed main files."""
    if not keywords:
        return None
    best: Optional[Tuple[int, int, str, int, int]] = None  # (score, non_readme_bonus, path, s, e)
    expanded = set(keywords)
    for kw in keywords:
        if "-" in kw:
            expanded.add(kw.replace("-", " "))
            expanded.add(kw.replace("-", "_"))
            expanded.add(kw.replace("-", ""))
        stem = _light_stem(kw)
        if len(stem) >= 4:
            expanded.add(stem)
        for group_key, aliases in CONCEPT_ALIASES.items():
            if kw in group_key or group_key in kw or kw in aliases or (len(stem) >= 4 and stem in group_key):
                expanded.update(aliases)

    for path, fsnap in snap.files.items():
        if prefer_tests and path not in snap.test_file_paths:
            continue
        is_readme = (path == snap.readme_path)
        lower_lines = [ln.lower() for ln in fsnap.lines]
        comp_lines = [normalize_compounds(ln) for ln in fsnap.lines]
        hit_lines: List[int] = []
        matched_kws = set()
        for idx, (low_ln, comp_ln) in enumerate(zip(lower_lines, comp_lines), 1):
            line_hits = 0
            for kw in expanded:
                if len(kw) >= 2 and (kw in low_ln or kw in comp_ln):
                    matched_kws.add(kw)
                    line_hits += 1
            if line_hits > 0:
                hit_lines.append(idx)
        if not hit_lines:
            continue
        score = len(matched_kws)
        non_readme = 0 if is_readme else 1
        # Choose tight cluster around the densest/first hit line.
        anchor = hit_lines[0]
        start_line = max(1, anchor - 1)
        end_line = min(fsnap.line_count, anchor + 3)
        # Prefer non-README source files once score >= 2 so docs never shadow real code.
        priority = (1 if (non_readme and score >= 2) else 0, score, non_readme)
        cand = (priority, path, start_line, end_line, score)
        if best is None or cand[0] > best[0]:
            best = cand

    if best is None:
        return None
    return (best[1], best[2], best[3], best[4])


def first_code_evidence(snap: RepoSnapshot) -> Optional[Dict]:
    order = ([snap.readme_path] if snap.readme_path else []) + list(snap.files.keys())
    for p in order:
        if p and p in snap.files and snap.files[p].line_count > 0:
            return {
                "type": "code",
                "repo": snap.name,
                "path": p,
                "start_line": 1,
                "end_line": min(snap.files[p].line_count, 5),
            }
    return None


def build_quote_evidence(build: Optional[Dict]) -> Tuple[Optional[Dict], str]:
    """Build verified quote evidence from build.log (or run_output.txt)."""
    if build is None:
        return None, ""
    repo = build["repo"]
    ev: Dict = {"type": "build", "repo": repo}
    # Prefer informative error/failure lines on failed builds, else first meaningful line.
    log_path = build.get("build_log_path")
    quote = ""
    if log_path:
        try:
            lines = [ln.strip() for ln in read_text_bounded(log_path, max_bytes=MAX_BUILD_LOG_BYTES).split("\n") if has_text(ln)]
            if build.get("status") == "failure":
                err_lines = [ln for ln in lines if re.search(r"error|fail|fatal|undefined|cannot", ln, re.I)]
                quote = (err_lines[0] if err_lines else (lines[-1] if lines else ""))[:140]
            elif lines:
                quote = lines[0][:140]
        except OSError:
            quote = ""
    if quote:
        ev["quote"] = quote
    return ev, quote


def _find_bugfix_commit(snap: RepoSnapshot, hint: str) -> Optional[str]:
    hint_toks = token_set(hint)
    for c in snap.commits:
        subj_low = c.subject.lower()
        if any(w in subj_low for w in ("fix", "bug", "overflow", "hang", "crash", "patch", "resolve")):
            if not hint_toks or (hint_toks & token_set(c.subject)):
                return c.sha
    for c in snap.commits:
        if re.search(r"\b(fix|bug|overflow|hang|crash)\b", c.subject, re.I):
            return c.sha
    return None


def verify_claim(
    claim: ResumeClaim,
    snap: RepoSnapshot,
    build: Optional[Dict],
) -> VerifiedClaim:
    """Verify one resume claim deterministically with strict abstention."""
    text = claim.claim_text
    base_ev: List[Dict] = [{"type": "resume", "quote": claim.raw_quote}]
    build_status = build["status"] if build else "unknown"
    build_ev, _ = build_quote_evidence(build)

    # 0. Major claimed infrastructure/security tech absent from non-doc source/config files.
    major_tech_terms = (
        ("redis", ("redis", "ioredis", "redisson")),
        ("kubernetes", ("kubernetes", "k8s", "helm", "kubectl", "deployment.yaml", "apiversion: apps/v1")),
        ("docker", ("dockerfile", "docker-compose", "compose.yml", "compose.yaml")),
        ("jwt", ("jwt", "jsonwebtoken", "pyjwt", "jose", "bearer ")),
        ("graphql", ("graphql", "apollo", "graphene")),
        ("mongodb", ("mongodb", "mongoose", "pymongo")),
    )
    text_low = text.lower()
    missing_tech: List[str] = []
    if len(snap.files) >= 1:
        code_files = [
            (p, fs)
            for p, fs in snap.files.items()
            if p != snap.readme_path and not p.lower().endswith(".md")
        ]
        code_paths_low = " ".join(p for p, _ in code_files).lower()
        code_text_low = "\n".join(fs.text.lower() for _, fs in code_files)
        for label, needles in major_tech_terms:
            # Skip negated claims like "without Redis" or "no Docker".
            if re.search(r"\b(?:no|without|avoid(?:ed|ing)?|skip(?:ped)?|not\s+using)\s+(?:external\s+)?" + re.escape(label) + r"\b", text_low):
                continue
            if re.search(r"\b" + re.escape(label) + r"\b", text_low):
                if not any(n in code_paths_low or n in code_text_low for n in needles):
                    missing_tech.append(label)
    if missing_tech:
        ev = list(base_ev) + [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}]
        todo_note = ""
        if snap.readme_path and snap.readme_path in snap.files:
            rm_lines = snap.files[snap.readme_path].lines
            for idx, ln in enumerate(rm_lines, 1):
                if re.search(r"^\s*[-*]\s*\[\s*\]", ln) and any(mt in ln.lower() for mt in missing_tech):
                    ev.append({
                        "type": "code",
                        "repo": snap.name,
                        "path": snap.readme_path,
                        "start_line": idx,
                        "end_line": idx,
                    })
                    todo_note = f" Unchecked roadmap item found in {snap.readme_path}:{idx}."
                    break
        return VerifiedClaim(
            claim=text,
            raw_quote=claim.raw_quote,
            status="contradicted",
            evidence=ev,
            reason=f"Claimed technology ({', '.join(missing_tech)}) was not found in non-documentation source/config files on main.{todo_note}",
        )

    # 1. Coverage percentage claims (hard to prove statically without coverage report -> unverifiable).
    if PCT_COV_RE.search(text):
        ev = list(base_ev)
        if build_status == "failure" and build_ev:
            ev.append(build_ev)
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="unverifiable",
                evidence=ev,
                reason="Build fails in evaluation environment, so claimed test coverage cannot be reproduced offline.",
            )
        return VerifiedClaim(
            claim=text,
            raw_quote=claim.raw_quote,
            status="unverifiable",
            evidence=ev,
            reason="Static inspection cannot confirm exact line/branch coverage without a coverage report.",
        )

    # 2. Throughput / benchmark claims (cannot reproduce exact hardware numbers offline).
    if BENCH_RE.search(text):
        ev = list(base_ev)
        if build_status == "failure" and build_ev:
            ev.append(build_ev)
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="unverifiable",
                evidence=ev,
                reason="Build fails in evaluation environment, so benchmark throughput cannot be reproduced offline.",
            )
        return VerifiedClaim(
            claim=text,
            raw_quote=claim.raw_quote,
            status="unverifiable",
            evidence=ev,
            reason="Throughput claims depend on hardware not reproduced during static verification.",
        )

    # 3. Numeric test-count claims (e.g., "30 unit tests", "61 unittest tests").
    m_tests = NUM_TESTS_RE.search(text)
    if m_tests:
        claimed_n = int(m_tests.group(1))
        detected_n = snap.test_count_detected
        test_code = _find_best_code_span(snap, ["test", "assert"], prefer_tests=True)
        ev = list(base_ev)
        if test_code:
            ev.append({
                "type": "code",
                "repo": snap.name,
                "path": test_code[0],
                "start_line": test_code[1],
                "end_line": test_code[2],
            })
        elif snap.head_sha:
            ev.append({"type": "commit", "repo": snap.name, "commit": snap.head_sha})

        if detected_n == 0:
            if "custom test" in text.lower() and snap.test_file_paths:
                return VerifiedClaim(
                    claim=text,
                    raw_quote=claim.raw_quote,
                    status="unverifiable",
                    evidence=ev,
                    reason=f"Test file(s) exist ({snap.test_file_paths[0]}), but custom runner syntax could not be counted statically.",
                )
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="contradicted",
                evidence=ev,
                reason=f"Resume claims {claimed_n} tests, but no test functions were detected on main.",
            )
        if detected_n >= int(claimed_n * 0.7):
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="verified",
                evidence=ev,
                reason=f"Detected {detected_n} test definitions/checks on main (claimed {claimed_n}).",
            )
        dyn_hint = (
            " Dynamic/parameterized test constructs (e.g. subTest, parametrize, it.each, t.Run, TEST_P) were detected."
            if getattr(snap, "dynamic_tests_detected", False)
            else " (may use parameterized or custom runner tests)."
        )
        return VerifiedClaim(
            claim=text,
            raw_quote=claim.raw_quote,
            status="unverifiable",
            evidence=ev,
            reason=f"Static scan found {detected_n} test definitions vs {claimed_n} claimed.{dyn_hint}",
        )

    # 4. Bug-fix claims ("Found and fixed a ...").
    m_fix = BUGFIX_RE.search(text)
    if m_fix:
        sha = _find_bugfix_commit(snap, m_fix.group(1))
        if sha:
            ev = list(base_ev) + [{"type": "commit", "repo": snap.name, "commit": sha}]
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="verified",
                evidence=ev,
                reason=f"Found matching bug-fix commit {sha[:10]} in repository history.",
            )

    # 5. General technical implementation claims matched against source files on main.
    kws = sorted(token_set(text), key=lambda k: (-len(k), k))[:18]
    span = _find_best_code_span(snap, kws, prefer_tests=False)
    if span is not None:
        path, start_line, end_line, score = span
        # Require non-trivial keyword match in committed files (prefer non-README source files).
        if score >= 2 and path != snap.readme_path:
            ev = list(base_ev) + [{
                "type": "code",
                "repo": snap.name,
                "path": path,
                "start_line": start_line,
                "end_line": end_line,
            }]
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="verified",
                evidence=ev,
                reason=f"Implementation signals matched in {path}:{start_line}-{end_line}.",
            )
        if score >= 3 and path == snap.readme_path:
            ev = list(base_ev) + [{
                "type": "code",
                "repo": snap.name,
                "path": path,
                "start_line": start_line,
                "end_line": end_line,
            }]
            return VerifiedClaim(
                claim=text,
                raw_quote=claim.raw_quote,
                status="unverifiable",
                evidence=ev,
                reason="Terms appear only in README, not confirmed in source code.",
            )

    return VerifiedClaim(
        claim=text,
        raw_quote=claim.raw_quote,
        status="unverifiable",
        evidence=base_ev,
        reason="Insufficient direct code or commit evidence on main.",
    )
