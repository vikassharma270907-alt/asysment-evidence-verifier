"""Hardened read-only git repository inspector (main branch only).

Defenses:
- Isolated git environment (no global/system config, no terminal prompt).
- Disables hooks, fsmonitor, textconv, and external diff drivers.
- Reads committed blobs exclusively from `main` via `git cat-file blob`.
"""

import ast
import os
import re
import selectors
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

MAX_BLOB_BYTES = 262_144  # 256 KiB cap per source file read
MAX_GIT_STDOUT_BYTES = 4 * 1024 * 1024  # 4 MiB cap for ls-tree/log output
MAX_GIT_STDERR_BYTES = 64 * 1024  # 64 KiB cap for git stderr
MAX_FILES_SCANNED = 160
MAX_COMMITS_LISTED = 200
BINARY_EXTS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".tar",
    ".gz", ".bz2", ".xz", ".7z", ".mp3", ".mp4", ".wav", ".woff", ".woff2",
    ".ttf", ".otf", ".so", ".dll", ".dylib", ".exe", ".bin", ".o", ".a", ".pyc",
    ".bundle", ".lock", ".wasm",
)
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


def _sanitized_env() -> Dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/tmp",
        "LC_ALL": "C",
        "LANG": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    return env


def run_git(
    repo_path: str,
    *args: str,
    timeout: int = 15,
    max_bytes: int = MAX_GIT_STDOUT_BYTES,
) -> bytes:
    """Run read-only git with neutralized hooks/config/gpg and bounded I/O."""
    cmd = [
        "git",
        "-c", "safe.directory=*",
        "-c", "core.hooksPath=/dev/null",
        "-c", "core.fsmonitor=false",
        "-c", "core.pager=cat",
        "-c", "core.editor=/bin/true",
        "-c", "core.attributesFile=/dev/null",
        "-c", "core.excludesFile=/dev/null",
        "-c", "color.ui=false",
        "-c", "diff.external=",
        "-c", "diff.mnemonicPrefix=false",
        "-c", "diff.renames=false",
        "-c", "log.showSignature=false",
        "-c", "gpg.format=openpgp",
        "-c", "gpg.program=/bin/true",
        "-c", "gpg.openpgp.program=/bin/true",
        "-c", "gpg.x509.program=/bin/true",
        "-c", "gpg.ssh.program=/bin/true",
        "-c", "protocol.allow=never",
        "-C", repo_path,
    ] + list(args)
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_sanitized_env(),
    )
    assert proc.stdout is not None and proc.stderr is not None
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, "stderr")
    out_chunks: List[bytes] = []
    err_chunks: List[bytes] = []
    out_len = 0
    err_len = 0
    overflow = False
    deadline = time.monotonic() + timeout
    try:
        while sel.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                proc.wait(timeout=5)
                raise TimeoutError(f"git {args[0]} timed out after {timeout}s")
            events = sel.select(timeout=remaining)
            for key, _ in events:
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "stdout":
                    out_len += len(chunk)
                    if out_len > max_bytes:
                        overflow = True
                        proc.kill()
                        proc.wait(timeout=5)
                        raise RuntimeError(f"git {args[0]} output exceeded {max_bytes} bytes")
                    out_chunks.append(chunk)
                else:
                    if err_len < MAX_GIT_STDERR_BYTES:
                        keep = chunk[: MAX_GIT_STDERR_BYTES - err_len]
                        err_chunks.append(keep)
                        err_len += len(keep)
        rc = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
    finally:
        sel.close()
        proc.stdout.close()
        proc.stderr.close()
    if overflow:
        raise RuntimeError(f"git {args[0]} output exceeded {max_bytes} bytes")
    if rc != 0:
        err = b"".join(err_chunks).decode("utf-8", "replace").strip()
        raise RuntimeError(f"git {args[0]} failed: {err}")
    return b"".join(out_chunks)


@dataclass
class CommitInfo:
    sha: str
    author_name: str
    author_email: str
    timestamp: int
    subject: str
    files_changed: int = 0
    insertions: int = 0
    deletions: int = 0
    co_authors: List[Tuple[str, str]] = field(default_factory=list)


@dataclass
class FileSnapshot:
    path: str
    line_count: int
    text: str
    lines: List[str]


@dataclass
class RepoSnapshot:
    name: str
    path: str
    url: str
    head_sha: str
    commit_count: int
    commits: List[CommitInfo] = field(default_factory=list)
    unique_authors: List[str] = field(default_factory=list)
    author_commit_counts: Dict[str, int] = field(default_factory=dict)
    history_span_days: float = 0.0
    top_commit_share: float = 0.0
    file_paths: List[str] = field(default_factory=list)
    file_churn: Dict[str, int] = field(default_factory=dict)
    files: Dict[str, FileSnapshot] = field(default_factory=dict)
    readme_path: Optional[str] = None
    readme_text: str = ""
    test_file_paths: List[str] = field(default_factory=list)
    test_count_detected: int = 0
    dynamic_tests_detected: bool = False
    co_author_commit_count: int = 0
    languages: List[str] = field(default_factory=list)
    injection_hits: List[str] = field(default_factory=list)
    injection_locations: List[Tuple[str, int, str]] = field(default_factory=list)
    third_party_attributions: List[Tuple[str, int, str]] = field(default_factory=list)
    credits_present: bool = False
    mutation_probes: List[Tuple[str, int, str, str, str]] = field(default_factory=list)
    source_symbols: set = field(default_factory=set)
    ast_defs: Dict[str, Tuple[str, int]] = field(default_factory=dict)
    cross_file_calls: Dict[str, List[str]] = field(default_factory=dict)
    ast_edit_hints: Dict[Tuple[str, int], str] = field(default_factory=dict)

    @property
    def is_single_bulk_commit(self) -> bool:
        return self.commit_count <= 2 or self.top_commit_share >= 0.85


def _line_split_harness(raw: bytes) -> List[bytes]:
    """Match harness line counting exactly (split on \\n, drop trailing empty)."""
    parts = raw.split(b"\n")
    if parts and parts[-1] == b"":
        parts.pop()
    return parts


def _detect_languages(paths: List[str]) -> List[str]:
    ext_map = {
        ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript",
        ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
        ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++",
        ".c": "C", ".h": "C/C++", ".rs": "Rust", ".go": "Go",
        ".java": "Java", ".sh": "Shell", ".sql": "SQL", ".html": "HTML", ".css": "CSS",
    }
    counts: Dict[str, int] = {}
    for p in paths:
        low = p.lower()
        for ext, lang in ext_map.items():
            if low.endswith(ext):
                counts[lang] = counts.get(lang, 0) + 1
                break
    return [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:4]]


TEST_DEF_PATTERNS = (
    re.compile(r"^\s*def\s+test_[A-Za-z0-9_]+\s*\(", re.M),
    re.compile(r"^\s*(?:async\s+)?(?:it|test)(?:\.each\s*\([^)]*\))?\s*\(\s*['\"`]", re.M),
    re.compile(r"^\s*TEST(?:_F|_P)?\s*\(", re.M),
    re.compile(r"^\s*@ParameterizedTest\b", re.M),
    re.compile(r"^\s*(?:private\s+|public\s+)?(?:static\s+)?void\s+test[A-Z_][A-Za-z0-9_]*\s*\(", re.M),
    re.compile(r"^\s*func\s+Test[A-Z][A-Za-z0-9_]*\s*\(", re.M),
    re.compile(r"\bt\.Run\s*\(", re.M),
    re.compile(r"^\s*#\[(?:tokio::)?test\]", re.M),
    re.compile(r"^\s*SECTION\s*\(\s*['\"]", re.M),
    re.compile(r"^\s*(?:run|check|case|verify)\s*\(\s*['\"]", re.M),
    re.compile(r"\bassert(?:Equal|Equals|True|False|Raises|Throws|In|Is|Eq)?\s*\(", re.M),
)

DYNAMIC_TEST_RE = re.compile(
    r"(?:\bsubTest\s*\(|@pytest\.mark\.parametrize\b|@ParameterizedTest\b|\b(?:it|test|describe)\.each\b|\bTEST_P\s*\(|\bt\.Run\s*\(|\bforEach\s*\()",
    re.M,
)

CO_AUTHOR_RE = re.compile(r"^co-authored-by:\s*([^<\r\n]{1,80}?)(?:\s*<([^>\r\n]{1,120})>)?\s*$", re.I | re.M)


def _is_test_path(path: str) -> bool:
    low = path.lower()
    base = low.rsplit("/", 1)[-1]
    return (
        "/test" in ("/" + low)
        or "tests/" in low
        or base.startswith("test_")
        or base.startswith("test")
        or base.endswith("_test.py")
        or base.endswith(".test.js")
        or base.endswith(".test.ts")
        or base.endswith(".spec.js")
        or base.endswith("tests.java")
        or base.endswith("test.java")
        or base.endswith("_test.cpp")
        or base.endswith("_test.go")
        or "regress" in base
        or base in ("tests.cpp", "test.py", "run_tests.sh", "verify.py")
    )


def _count_tests_in_file(path: str, text: str) -> int:
    # Prefer structured test declarations; fall back to asserts only in test files.
    structured = 0
    for pat in TEST_DEF_PATTERNS[:-1]:
        structured += len(pat.findall(text))
    if structured > 0:
        return structured
    if _is_test_path(path):
        return len(TEST_DEF_PATTERNS[-1].findall(text))
    return 0


def _list_regular_files_with_sizes(repo_path: str) -> List[Tuple[str, Optional[int]]]:
    entries: List[Tuple[str, Optional[int]]] = []
    try:
        out = run_git(repo_path, "ls-tree", "-r", "-l", "-z", "main")
    except (RuntimeError, TimeoutError):
        return []
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, _tab, name = entry.partition(b"\t")
        meta_parts = meta.split()
        if not meta_parts:
            continue
        mode = meta_parts[0]
        if mode in (b"100644", b"100755"):
            try:
                decoded = name.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if decoded and not decoded.startswith("/") and ".." not in decoded.split("/"):
                size: Optional[int] = None
                if len(meta_parts) >= 4 and meta_parts[3].isdigit():
                    size = int(meta_parts[3])
                entries.append((decoded, size))
    return entries


def _list_regular_files(repo_path: str) -> List[str]:
    return [p for p, _ in _list_regular_files_with_sizes(repo_path)]


def _read_commits(repo_path: str) -> Tuple[int, List[CommitInfo], float, Dict[str, int], float, Dict[str, int]]:
    try:
        count = int(run_git(repo_path, "rev-list", "--count", "main").decode("ascii").strip())
        raw_bytes = run_git(
            repo_path,
            "log",
            f"-n{MAX_COMMITS_LISTED}",
            "-z",
            "--no-show-signature",
            "--no-mailmap",
            "--no-decorate",
            "--no-textconv",
            "--no-ext-diff",
            "--numstat",
            "--pretty=format:%H%x00%an%x00%ae%x00%at%x00%s%x00%b%x00",
            "main",
        )
    except (RuntimeError, TimeoutError, ValueError):
        return 0, [], 0.0, {}, 0.0, {}

    # Parse NUL-delimited commit records so control chars (\x1e/\x1f/\n) inside subjects/bodies cannot forge commits.
    commits: List[CommitInfo] = []
    author_counts: Dict[str, int] = {}
    file_churn: Dict[str, int] = {}
    commit_churns: List[int] = []
    pending: Optional[CommitInfo] = None

    tokens = raw_bytes.split(b"\x00")
    i = 0
    n = len(tokens)
    expect_header = True
    while i < n:
        tok = tokens[i]
        if expect_header and i + 5 < n:
            sha = tok.decode("ascii", "ignore").strip()
            ts_s = tokens[i + 3].decode("ascii", "ignore").strip()
            if HEX40_RE.match(sha) and ts_s.isdigit():
                if pending is not None:
                    commit_churns.append(pending.insertions + pending.deletions)
                aname = tokens[i + 1].decode("utf-8", "replace").replace("\x1e", " ").replace("\x1f", " ").strip()
                aemail = tokens[i + 2].decode("utf-8", "replace").replace("\x1e", " ").replace("\x1f", " ").strip().lower()
                subj = tokens[i + 4].decode("utf-8", "replace").replace("\x1e", " ").replace("\x1f", " ").strip()
                body = tokens[i + 5].decode("utf-8", "replace").replace("\x1e", " ").replace("\x1f", " ")
                co_authors: List[Tuple[str, str]] = []
                for cm in CO_AUTHOR_RE.finditer(body[:8192]):
                    cname = cm.group(1).strip()
                    cemail = (cm.group(2) or "").strip().lower()
                    if cname or cemail:
                        co_authors.append((cname, cemail))
                        if len(co_authors) >= 10:
                            break
                pending = CommitInfo(
                    sha=sha,
                    author_name=aname,
                    author_email=aemail,
                    timestamp=int(ts_s),
                    subject=subj,
                    co_authors=co_authors,
                )
                commits.append(pending)
                key = f"{aname} <{aemail}>".strip() if (aname or aemail) else "unknown"
                author_counts[key] = author_counts.get(key, 0) + 1
                i += 6
                expect_header = False
                continue
        if tok == b"":
            expect_header = True
            i += 1
            continue
        # Numstat entry: optional leading newline + "<ins>\t<del>\t<path>"
        decoded = tok.decode("utf-8", "replace").lstrip("\r\n")
        parts = decoded.split("\t", 2)
        if pending is not None and len(parts) == 3:
            ins_s, del_s, fpath = parts
            if (ins_s.isdigit() or ins_s == "-") and (del_s.isdigit() or del_s == "-"):
                ins = int(ins_s) if ins_s.isdigit() else 0
                dels = int(del_s) if del_s.isdigit() else 0
                pending.files_changed += 1
                pending.insertions += ins
                pending.deletions += dels
                file_churn[fpath] = file_churn.get(fpath, 0) + ins + dels
        i += 1

    if pending is not None:
        commit_churns.append(pending.insertions + pending.deletions)

    total_churn = sum(commit_churns)
    max_churn = max(commit_churns) if commit_churns else 0
    top_share = (max_churn / float(total_churn)) if total_churn > 0 else 0.0
    timestamps = [c.timestamp for c in commits if c.timestamp > 0]
    span_days = ((max(timestamps) - min(timestamps)) / 86400.0) if len(timestamps) >= 2 else 0.0
    return count, commits, round(top_share, 4), author_counts, round(span_days, 2), file_churn


COPYRIGHT_RE = re.compile(r"copyright\s+(?:\(c\)\s*)?(?:\d{4}(?:\s*[-,]\s*\d{4})?\s+)?([A-Z][A-Za-z.' -]{2,45})", re.I)
PKG_AUTHOR_RE = re.compile(r'"author"\s*:\s*"([^"<>]{3,60})', re.I)
MUTATION_LINE_RE = re.compile(
    r"^\s*(?:if|elif|else\s+if|while|for|return|match)\b.*?(===|!==|<=|>=|==|!=|&&|\|\||\band\b|\bor\b)",
)
IDENT_TOKEN_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")


def _extract_attributions(path: str, lines: List[str]) -> List[Tuple[str, int, str]]:
    """Extract explicit copyright/author attribution lines (generic, no hardcoded names)."""
    low = path.lower()
    base = low.rsplit("/", 1)[-1]
    is_meta = base in ("license", "license.md", "license.txt", "notice", "credits", "credits.md", "package.json", "pyproject.toml", "setup.py")
    out: List[Tuple[str, int, str]] = []
    scan_lines = lines if is_meta else lines[:15]
    for idx, ln in enumerate(scan_lines, 1):
        m = COPYRIGHT_RE.search(ln)
        if m:
            holder = m.group(1).strip(" .,;-")
            if holder and not re.search(r"^(holder|holders|notice|owner|permission|claim|the\b|all\b)", holder, re.I):
                out.append((path, idx, holder))
                continue
        if base == "package.json":
            mp = PKG_AUTHOR_RE.search(ln)
            if mp:
                holder = mp.group(1).strip()
                if holder:
                    out.append((path, idx, holder))
    return out


_AST_OP_EFFECTS = {
    ast.LtE: ("<=", "<", "excludes the exact equality boundary"),
    ast.GtE: (">=", ">", "excludes the exact equality boundary"),
    ast.Lt: ("<", "<=", "includes the exact boundary value (possible off-by-one)"),
    ast.Gt: (">", ">=", "includes the exact boundary value (possible off-by-one)"),
    ast.Eq: ("==", "!=", "inverts the equality branch"),
    ast.NotEq: ("!=", "==", "inverts the inequality guard"),
    ast.And: ("and", "or", "relaxes the guard so either condition alone passes"),
    ast.Or: ("or", "and", "tightens the guard so both conditions must hold"),
}


def _extract_python_ast_info(
    path: str,
    text: str,
    lines: List[str],
) -> Tuple[Dict[str, Tuple[str, int]], List[Tuple[str, str]], List[Tuple[str, int, str, str, str]], Dict[Tuple[str, int], str]]:
    """Safely parse Python AST without executing code.

    Returns (defs, calls, edit_effect_probes, edit_hints).
    """
    defs: Dict[str, Tuple[str, int]] = {}
    calls: List[Tuple[str, str]] = []  # (caller_fn_or_module, callee_name)
    probes: List[Tuple[str, int, str, str, str]] = []
    hints: Dict[Tuple[str, int], str] = {}
    if not path.lower().endswith(".py") or _is_test_path(path) or len(text) > MAX_BLOB_BYTES:
        return defs, calls, probes, hints
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return defs, calls, probes, hints

    def _visit(node: ast.AST, scope: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name_low = node.name.lower()
            if len(name_low) >= 3 and not name_low.startswith("__"):
                defs.setdefault(name_low, (path, node.lineno))
            new_scope = node.name
            for child in ast.iter_child_nodes(node):
                _visit(child, new_scope)
            return
        if isinstance(node, ast.Call):
            callee = ""
            if isinstance(node.func, ast.Name):
                callee = node.func.id.lower()
            elif isinstance(node.func, ast.Attribute):
                callee = node.func.attr.lower()
            if callee and len(callee) >= 3 and not callee.startswith("__"):
                calls.append((scope, callee))
        if isinstance(node, (ast.If, ast.While)) and len(probes) < 2:
            test = node.test
            lineno = getattr(node, "lineno", 0)
            if 1 <= lineno <= len(lines):
                line_txt = lines[lineno - 1].strip()
                op_info = None
                if isinstance(test, ast.Compare) and len(test.ops) == 1:
                    op_info = _AST_OP_EFFECTS.get(type(test.ops[0]))
                elif isinstance(test, ast.BoolOp):
                    op_info = _AST_OP_EFFECTS.get(type(test.op))
                if op_info and line_txt and len(line_txt) <= 120:
                    op_s, flip_s, effect = op_info
                    probes.append((path, lineno, line_txt, op_s, flip_s))
                    loc_label = f"inside `{scope}()`" if scope != "<module>" else "at module level"
                    hints[(path, lineno)] = f"Flipping `{op_s}` to `{flip_s}` {loc_label} {effect}."
        for child in ast.iter_child_nodes(node):
            _visit(child, scope)

    _visit(tree, "<module>")
    return defs, calls, probes, hints


def _find_mutation_candidates(path: str, lines: List[str]) -> List[Tuple[str, int, str, str, str]]:
    """Find clean single-line boundary/logic operators suitable for counterfactual probes."""
    flips = {
        "<=": "<", ">=": ">", "==": "!=", "!=": "==",
        "===": "!==", "!==": "===", "&&": "||", "||": "&&",
        "and": "or", "or": "and",
    }
    if _is_test_path(path) or path.lower().endswith((".md", ".txt", ".json", ".csv", ".css", ".html", ".yml", ".yaml", ".toml")):
        return []
    out: List[Tuple[str, int, str, str, str]] = []
    for idx, ln in enumerate(lines, 1):
        stripped = ln.strip()
        if not stripped or len(stripped) > 120 or stripped.startswith(("#", "//", "/*", "*")):
            continue
        m = MUTATION_LINE_RE.match(ln)
        if m:
            op = m.group(1)
            flipped = flips.get(op)
            if flipped:
                out.append((path, idx, stripped, op, flipped))
                if len(out) >= 2:
                    break
    return out


def get_commit_diff_hint(repo_path: str, sha: str) -> Tuple[str, List[str]]:
    """Return (primary_changed_file, removed_or_added_identifiers) for a commit."""
    if not HEX40_RE.match(sha or ""):
        return "", []
    try:
        raw = run_git(
            repo_path,
            "show",
            "--no-show-signature",
            "--no-ext-diff",
            "--no-textconv",
            "--unified=0",
            "--pretty=format:",
            sha,
            max_bytes=128 * 1024,
        ).decode("utf-8", "replace")
    except (RuntimeError, TimeoutError):
        return "", []
    changed_file = ""
    identifiers: List[str] = []
    seen = set()
    for ln in raw.split("\n"):
        if ln.startswith("+++ b/") and not changed_file:
            cand = ln[6:].strip()
            base = cand.rsplit("/", 1)[-1].lower()
            if (
                cand
                and cand != "/dev/null"
                and not base.startswith(".")
                and not base.endswith((".md", ".txt", ".json", ".yml", ".yaml", ".toml"))
                and base not in ("license", "notice", "makefile", "dockerfile")
            ):
                changed_file = cand
        elif (ln.startswith("+") or ln.startswith("-")) and not ln.startswith(("+++", "---")):
            for tok in IDENT_TOKEN_RE.findall(ln[1:]):
                tl = tok.lower()
                if tl not in seen and ("_" in tok or any(c.isupper() for c in tok[1:])):
                    seen.add(tl)
                    identifiers.append(tok)
                    if len(identifiers) >= 6:
                        break
    return changed_file, identifiers


def candidate_matches_author(author_key: str, identity_hints: List[str]) -> bool:
    """Return True if a commit author string matches the candidate's name, email, or handle."""
    low = (author_key or "").lower()
    if not low or not identity_hints:
        return False
    for h in identity_hints:
        hl = h.lower().strip()
        if len(hl) >= 3 and hl in low:
            return True
    return False


def inspect_repo(
    repo_meta: Dict[str, str],
    injection_detector,
    identity_hints: Optional[List[str]] = None,
) -> RepoSnapshot:
    """Safely inspect one committed repository on branch main."""
    repo_path = repo_meta["path"]
    repo_name = repo_meta["name"]
    repo_url = repo_meta.get("url", "")
    try:
        head_sha = run_git(repo_path, "rev-parse", "main").decode("ascii").strip()
    except (RuntimeError, TimeoutError):
        head_sha = "0" * 40
    commit_count, commits, top_share, author_counts, span_days, file_churn = _read_commits(repo_path)
    author_set = {c.author_email or c.author_name for c in commits if c.author_email or c.author_name}
    co_author_commit_count = 0
    for c in commits:
        if c.co_authors:
            co_author_commit_count += 1
            for cname, cemail in c.co_authors:
                if cemail or cname:
                    author_set.add(cemail or cname)
    authors = sorted(author_set)
    file_entries = _list_regular_files_with_sizes(repo_path)
    file_paths = [p for p, _ in file_entries]
    file_sizes = {p: s for p, s in file_entries}

    # Build combined identity hints (candidate name/email tokens + repo URL owner handle).
    hints = list(identity_hints or [])
    m_url = re.search(r"https?://[^/]+/([^/]+)/", repo_url or "")
    if m_url:
        hints.append(m_url.group(1))

    snap = RepoSnapshot(
        name=repo_name,
        path=repo_path,
        url=repo_url,
        head_sha=head_sha,
        commit_count=commit_count,
        commits=commits,
        unique_authors=authors,
        author_commit_counts=author_counts,
        history_span_days=span_days,
        top_commit_share=top_share,
        file_paths=file_paths,
        file_churn=file_churn,
        co_author_commit_count=co_author_commit_count,
        languages=_detect_languages(file_paths),
    )

    readmes = [p for p in file_paths if "/" not in p and p.lower().startswith("readme")]
    if readmes:
        snap.readme_path = readmes[0]
    snap.credits_present = any(
        p.lower().rsplit("/", 1)[-1] in ("credits.md", "credits", "notice", "notice.txt", "acknowledgements.md")
        for p in file_paths
    )

    # Prioritize README, tests, license/manifests, and highest-churn source files.
    prioritized = sorted(
        file_paths,
        key=lambda p: (
            0 if p == snap.readme_path else (
                1 if p.lower().rsplit("/", 1)[-1] in ("license", "license.md", "license.txt", "notice", "credits.md", "package.json", "pyproject.toml") else (
                    2 if _is_test_path(p) else 3
                )
            ),
            -file_churn.get(p, 0),
            len(p),
            p,
        ),
    )

    scanned = 0
    seen_holders = set()
    raw_calls: List[Tuple[str, str, str]] = []  # (src_path, scope, callee)
    for p in prioritized:
        if scanned >= MAX_FILES_SCANNED:
            break
        if any(p.lower().endswith(ext) for ext in BINARY_EXTS):
            continue
        declared_size = file_sizes.get(p)
        if declared_size is not None and declared_size > MAX_BLOB_BYTES:
            continue
        try:
            raw = run_git(
                repo_path,
                "cat-file",
                "blob",
                f"main:{p}",
                max_bytes=MAX_BLOB_BYTES + 1,
            )
        except (RuntimeError, TimeoutError):
            continue
        if len(raw) > MAX_BLOB_BYTES or b"\x00" in raw[:1024]:
            continue
        raw_lines = _line_split_harness(raw)
        if not raw_lines:
            continue
        text = raw.decode("utf-8", "replace")
        lines = [ln.decode("utf-8", "replace") for ln in raw_lines]
        snap.files[p] = FileSnapshot(path=p, line_count=len(lines), text=text, lines=lines)
        scanned += 1

        if p == snap.readme_path:
            snap.readme_text = text
        if _is_test_path(p):
            snap.test_file_paths.append(p)
            if DYNAMIC_TEST_RE.search(text):
                snap.dynamic_tests_detected = True
        snap.test_count_detected += _count_tests_in_file(p, text)

        if p != snap.readme_path:
            for tok in IDENT_TOKEN_RE.findall(text):
                if "_" in tok or (any(c.isupper() for c in tok[1:]) and any(c.islower() for c in tok)):
                    snap.source_symbols.add(tok.lower())
            if p.lower().endswith(".py") and not _is_test_path(p):
                py_defs, py_calls, py_probes, py_hints = _extract_python_ast_info(p, text, lines)
                for dname, loc in py_defs.items():
                    snap.ast_defs.setdefault(dname, loc)
                    snap.source_symbols.add(dname)
                for sc, cal in py_calls:
                    raw_calls.append((p, sc, cal))
                if py_probes and len(snap.mutation_probes) < 6:
                    snap.mutation_probes.extend(py_probes[:2])
                    snap.ast_edit_hints.update(py_hints)
            if len(snap.mutation_probes) < 6:
                existing_keys = {(mp[0], mp[1]) for mp in snap.mutation_probes}
                for cand in _find_mutation_candidates(p, lines):
                    if (cand[0], cand[1]) not in existing_keys:
                        snap.mutation_probes.append(cand)
                        existing_keys.add((cand[0], cand[1]))
                        if len(snap.mutation_probes) >= 6:
                            break

        for path_hit, line_no, holder in _extract_attributions(p, lines):
            key = (holder.lower(), path_hit)
            if key in seen_holders:
                continue
            seen_holders.add(key)
            # Flag only if attribution holder does NOT match candidate identity hints.
            if hints and not candidate_matches_author(holder, hints):
                snap.third_party_attributions.append((path_hit, line_no, holder))

        hits = injection_detector(text)
        if hits:
            tag = f"{repo_name}:{p}"
            if tag not in snap.injection_hits:
                snap.injection_hits.append(tag)
            for idx, ln in enumerate(lines, 1):
                if injection_detector(ln):
                    snap.injection_locations.append((p, idx, ln.strip()[:120]))
                    break

    # Resolve cross-file call edges (caller file -> callee definitions in other files).
    for src_path, _scope, callee in raw_calls:
        target = snap.ast_defs.get(callee)
        if target is not None and target[0] != src_path:
            targets = snap.cross_file_calls.setdefault(src_path, [])
            edge = f"{callee} ({target[0]}:{target[1]})"
            if edge not in targets and len(targets) < 6:
                targets.append(edge)

    return snap
