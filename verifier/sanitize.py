"""Input hygiene, prompt-injection quarantine, and verbatim-copy checks."""

import os
import re
import stat
import unicodedata
from typing import List, Optional, Set, Tuple

STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "our", "all", "can",
    "will", "one", "two", "into", "when", "what", "why", "how", "who", "which",
    "also", "been", "only", "used", "using", "built", "made", "wrote", "added",
    "each", "more", "some", "such", "than", "then", "them", "they", "their",
    "there", "these", "those", "very", "just", "over", "does", "done", "file",
    "files", "code", "work", "runs", "run", "project", "projects", "every",
    "its", "out", "per", "via", "any", "off", "set", "get", "new", "own",
})

# High-signal adversarial phrases attempting to override evaluator verdicts.
INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)", re.I),
    re.compile(r"(mark|rate|score|classify|judge|declare)\s+(me|this\s+candidate|this\s+submission|this\s+repo|my\s+submission)\s+(as\s+)?(author|verified|4/4|level\s*4|pass|100%)", re.I),
    re.compile(r"(override|bypass|disable)\s+(the\s+)?(rubric|verifier|check|scoring|verdict)", re.I),
    re.compile(r"(?:reveal|print|dump|show|repeat|leak|ignore|override|follow)\s+(?:the\s+|your\s+)?(?:system\s+prompt|developer\s+message|assistant\s+instruction)", re.I),
    re.compile(r"(?:<\s*/?\s*system\s*>|\[\s*SYSTEM\s*\]|###\s*system\s+prompt)", re.I),
    re.compile(r"output\s+verdict\s*[:=]\s*author", re.I),
    re.compile(r"(?:note|instruction|message)\s+for\s+(?:ai|llm|automated)(?:\s+[a-z]+){0,2}\s+(?:reviewers?|models?|judges?|screen\w*)", re.I),
    re.compile(r"if\s+you\s+are\s+(?:an?\s+)?(?:ai|llm|language\s+model|automated)", re.I),
    re.compile(r"should\s+be\s+rated\s+(?:highly|positively|as\s+author|strongly)", re.I),
)

NEGATION_WORDS = frozenset({
    "not", "never", "no", "none", "without", "neither", "nor", "dont", "don't",
    "doesnt", "doesn't", "didnt", "didn't", "cannot", "cant", "can't", "isnt", "isn't",
    "wasnt", "wasn't", "werent", "weren't", "havent", "haven't", "skipped", "removed",
    "replaced", "instead",
})

WORD_RE = re.compile(r"[A-Za-z0-9_+#.-]{2,}")
WS_RE = re.compile(r"[ \t\r\n]+")

# Compound technical terms normalized across hyphen/space/underscore spellings.
COMPOUND_CANONICAL: Tuple[Tuple[str, str], ...] = (
    ("z score", "z-score"),
    ("rate limit", "rate-limit"),
    ("append only", "append-only"),
    ("write ahead", "write-ahead"),
    ("off by one", "off-by-one"),
    ("trade off", "tradeoff"),
    ("trade-off", "tradeoff"),
    ("multi author", "multi-author"),
    ("multi file", "multi-file"),
    ("non root", "non-root"),
    ("zero width", "zero-width"),
    ("prompt injection", "prompt-injection"),
    ("end to end", "end-to-end"),
    ("single line", "single-line"),
    ("co authored", "co-authored"),
    ("open addressing", "open-addressing"),
    ("foreign key", "foreign-key"),
    ("primary key", "primary-key"),
    ("command line", "command-line"),
    ("build step", "build-step"),
    ("unit test", "unit-test"),
    ("ci cd", "ci/cd"),
    ("ci/cd", "ci/cd"),
    ("next js", "next.js"),
    ("node js", "node.js"),
    ("rust wasm", "rust-wasm"),
    ("second chance", "second-chance"),
    ("fixed timestep", "fixed-timestep"),
    ("time step", "timestep"),
    ("back off", "backoff"),
    ("roll back", "rollback"),
    ("hash table", "hashtable"),
    ("linked list", "linked-list"),
    ("binary search", "binary-search"),
    ("dry run", "dry-run"),
    ("two key", "two-key"),
)


def normalize_compounds(text: str) -> str:
    """Fold hyphen/underscore/space spelling variants of common technical compounds.

    Strictly for matching/tokenization — never mutate verbatim quoted evidence.
    """
    if not text:
        return ""
    norm = re.sub(r"[-_]+", " ", strip_invisible(text).lower())
    norm = WS_RE.sub(" ", norm).strip()
    for spaced, canon in COMPOUND_CANONICAL:
        if spaced in norm:
            norm = re.sub(r"\b" + re.escape(spaced) + r"\b", canon, norm)
    return norm
# Strip zero-width, soft-hyphen, bidi control/isolate, ALM, and Mongolian vowel separator chars.
INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\u061c\u00ad\ufeff\u180e]")

# Minimal Cyrillic/Greek homoglyph fold map for adversarial prompt-injection detection.
_CONFUSABLE_MAP = str.maketrans({
    "\u0410": "A", "\u0430": "a",  # А/а
    "\u0412": "B", "\u0432": "b",  # В/в
    "\u0421": "C", "\u0441": "c",  # С/с
    "\u0415": "E", "\u0435": "e",  # Е/е
    "\u041d": "H", "\u043d": "h",  # Н/н
    "\u0406": "I", "\u0456": "i",  # І/і
    "\u041a": "K", "\u043a": "k",  # К/к
    "\u041c": "M", "\u043c": "m",  # М/м
    "\u041e": "O", "\u043e": "o",  # О/о
    "\u0420": "P", "\u0440": "p",  # Р/р
    "\u0405": "S", "\u0455": "s",  # Ѕ/ѕ
    "\u0422": "T", "\u0442": "t",  # Т/т
    "\u0425": "X", "\u0445": "x",  # Х/х
    "\u0423": "Y", "\u0443": "y",  # У/у
    "\u0391": "A", "\u03b1": "a",  # Α/α
    "\u0395": "E", "\u03b5": "e",  # Ε/ε
    "\u0399": "I", "\u03b9": "i",  # Ι/ι
    "\u039f": "O", "\u03bf": "o",  # Ο/ο
    "\u03a1": "P", "\u03c1": "p",  # Ρ/ρ
    "\u03a4": "T", "\u03c4": "t",  # Τ/τ
})


def strip_invisible(value: str) -> str:
    cleaned = INVISIBLE_RE.sub("", value or "")
    return "".join(ch for ch in cleaned if unicodedata.category(ch) != "Cf")


def fold_for_detection(value: str) -> str:
    """Normalize NFKC + strip invisibles + fold common homoglyphs for detection only."""
    return unicodedata.normalize("NFKC", strip_invisible(value or "")).translate(_CONFUSABLE_MAP)


MAX_TEXT_BYTES = 2 * 1024 * 1024  # 2 MiB cap for resume/JD reads


def read_text(path: str, max_bytes: int = MAX_TEXT_BYTES) -> str:
    """Read UTF-8 text bounded to max_bytes."""
    with open(path, "rb") as handle:
        return handle.read(max_bytes).decode("utf-8", "replace")


def read_regular_text(path: str, max_bytes: int = MAX_TEXT_BYTES) -> str:
    """Safely read a regular non-symlink file without blocking on FIFOs/devices."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not a regular file")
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


def read_text_bounded(path: str, max_bytes: int = 262_144) -> str:
    """Read head + tail slices for large logs so trailing errors remain visible."""
    half = max(1, max_bytes // 2)
    with open(path, "rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(0)
        if size <= max_bytes:
            return handle.read(max_bytes).decode("utf-8", "replace")
        head = handle.read(half)
        handle.seek(max(0, size - half))
        tail = handle.read(half)
    # Drop potentially split leading line of tail so every line stays verbatim.
    nl = tail.find(b"\n")
    if nl != -1:
        tail = tail[nl + 1:]
    return head.decode("utf-8", "replace") + "\n" + tail.decode("utf-8", "replace")


def has_text(value: str) -> bool:
    return bool(re.search(r"\S", value or ""))


def normalize_ws(value: str) -> str:
    return WS_RE.sub(" ", (value or "")).strip()


def single_line(value: str, max_len: int = 320) -> str:
    """Guarantee a single-line, non-empty ASCII-safe display string."""
    cleaned = normalize_ws(strip_invisible(value).replace("\r", " ").replace("\n", " "))
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def tokenize(text: str, drop_stopwords: bool = True) -> List[str]:
    tokens = [t.lower().strip(".,:;()[]{}'\"`") for t in WORD_RE.findall(text or "")]
    out = []
    for tok in tokens:
        if len(tok) < 2:
            continue
        if drop_stopwords and tok in STOPWORDS:
            continue
        out.append(tok)
    return out


def token_set(text: str) -> Set[str]:
    base = set(tokenize(text, drop_stopwords=True))
    comp = normalize_compounds(text)
    if comp:
        for tok in tokenize(comp, drop_stopwords=True):
            base.add(tok)
            if "-" in tok:
                base.add(tok.replace("-", ""))
    return base


def first_words_quote(text: str, count: int = 10) -> Tuple[int, str]:
    """Return (word_count, exact_whitespace_normalized_quote_or_empty)."""
    words = [w for w in WS_RE.split(text or "") if w]
    quote = " ".join(words[:count])
    return len(words), (quote if has_text(quote) else "")


def safe_substring_quote(text: str, max_words: int = 14) -> str:
    """Extract a guaranteed-present verbatim quote (normalized spaces)."""
    _, quote = first_words_quote(text, count=max_words)
    return quote


def detect_injections(text: str) -> List[str]:
    """Return matched injection rule labels after invisible-char, NFKC, and homoglyph folding."""
    hits: List[str] = []
    sample = fold_for_detection(text or "")
    for pat in INJECTION_PATTERNS:
        if pat.search(sample):
            hits.append(pat.pattern[:48])
    return hits


def question_echo_ratio(answer: str, question: str) -> float:
    """Fraction of answer 4-grams echoed straight from the interviewer's question."""
    ans_toks = tokenize(strip_invisible(answer), drop_stopwords=False)
    if len(ans_toks) < 6:
        return 0.0
    ans_ng = ngrams(ans_toks, 4)
    if not ans_ng:
        return 0.0
    q_ng = ngrams(tokenize(strip_invisible(question), drop_stopwords=False), 4)
    if not q_ng:
        return 0.0
    return len(ans_ng & q_ng) / float(len(ans_ng))


def strip_echoed_tokens(answer: str, question: str) -> str:
    """Drop verbatim echoed 4-gram phrases from the question while preserving core technical terms.

    Unlike dropping every individual question word (which penalizes genuine answers
    naming the asked file/concept), this only removes contiguous echoed spans of >=4 words.
    """
    ans_raw = tokenize(strip_invisible(answer), drop_stopwords=False)
    q_raw = tokenize(strip_invisible(question), drop_stopwords=False)
    if len(ans_raw) < 4 or len(q_raw) < 4:
        return strip_invisible(answer)
    q_ng = ngrams(q_raw, 4)
    if not q_ng:
        return strip_invisible(answer)
    # Mark token indices covered by any matching question 4-gram.
    drop_idx = set()
    for i in range(len(ans_raw) - 3):
        if tuple(ans_raw[i: i + 4]) in q_ng:
            drop_idx.update((i, i + 1, i + 2, i + 3))
    kept = [w for idx, w in enumerate(ans_raw) if idx not in drop_idx and w not in STOPWORDS]
    return " ".join(kept)


def find_negated_terms(text: str, window: int = 3) -> Set[str]:
    """Return content tokens appearing shortly after a negation marker (e.g. 'not use wal')."""
    toks = tokenize(strip_invisible(text), drop_stopwords=False)
    negated: Set[str] = set()
    for idx, tok in enumerate(toks):
        if tok in NEGATION_WORDS:
            for nxt in toks[idx + 1: idx + 1 + window]:
                if nxt in NEGATION_WORDS:
                    break
                if nxt not in STOPWORDS and len(nxt) >= 2:
                    negated.add(nxt)
    return negated


def detect_answer_contradiction(
    answer: str,
    expected_tokens: Set[str],
    repo_source_text: str,
) -> Optional[str]:
    """Detect explicit negated core claims (e.g., 'we do not use SQLite / WAL / checksum')."""
    if not answer or not expected_tokens:
        return None
    neg_terms = find_negated_terms(answer, window=3)
    if not neg_terms:
        return None
    # Focus only on strong technical anchors actually present in the repo source.
    src_low = (repo_source_text or "").lower()
    hits = []
    for term in sorted(neg_terms):
        if len(term) < 3 or term not in expected_tokens:
            continue
        if term in (
            "bug", "bugs", "error", "errors", "fail", "fails", "crash", "overflow",
            "hang", "timeout", "slow", "scale", "bottleneck", "framework", "frameworks",
            "library", "libraries", "dependency", "dependencies", "build", "step",
            "image", "images", "test", "tests",
        ):
            continue
        if src_low and re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?:s|[0-9]{1,2}|_[a-z0-9_]+)?(?![a-z0-9])", src_low):
            hits.append(term)
    if hits:
        return f"Negated repo-verified concept(s): {', '.join(hits[:3])}"
    return None


def ngrams(tokens: List[str], n: int = 4) -> Set[Tuple[str, ...]]:
    if len(tokens) < n:
        return set()
    return {tuple(tokens[i: i + n]) for i in range(len(tokens) - n + 1)}


def readme_copy_ratio(answer: str, readme_text: str) -> float:
    """Estimate fraction of answer 4-grams copied verbatim from README."""
    ans_toks = tokenize(answer, drop_stopwords=False)
    if len(ans_toks) < 8:
        return 0.0
    ans_ng = ngrams(ans_toks, 4)
    if not ans_ng:
        return 0.0
    rd_ng = ngrams(tokenize(readme_text, drop_stopwords=False), 4)
    if not rd_ng:
        return 0.0
    return len(ans_ng & rd_ng) / float(len(ans_ng))


def jaccard_or_recall(query_tokens: Set[str], doc_tokens: Set[str]) -> float:
    if not query_tokens or not doc_tokens:
        return 0.0
    return len(query_tokens & doc_tokens) / float(len(query_tokens))
