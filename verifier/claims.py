"""Resume project/claim parser and job-description requirement extractor."""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .sanitize import has_text, jaccard_or_recall, token_set

BULLET_RE = re.compile(r"[-*\u2022][ \t]+(\S.*)")
HEADING_RE = re.compile(r"(#+)[ \t]+(\S.*)")
TITLE_END_RE = re.compile(r"\s+[-|\u2013\u2014]+(?:\s+|$)")
SECTION_HEADER_RE = re.compile(r"^(PROJECTS|EDUCATION|SKILLS|EXPERIENCE|ACHIEVEMENTS|ACTIVITIES|CERTIFICATIONS|AWARDS|PUBLICATIONS|INTERESTS)\s*$", re.I)


def extract_candidate_identity(resume_text: str) -> List[str]:
    """Extract candidate name, email local-part, and git handle hints from the resume header."""
    hints: List[str] = []
    lines = [ln.strip() for ln in (resume_text or "").split("\n") if ln.strip()]
    if lines:
        name_line = re.sub(r"[|].*$", "", lines[0]).strip()
        if 2 <= len(name_line) <= 60 and not re.search(r"@|http", name_line):
            hints.append(name_line)
            for part in re.findall(r"[A-Za-z]{3,}", name_line):
                hints.append(part.lower())
    header = "\n".join(lines[:4])
    for m in re.finditer(r"([A-Za-z0-9._%+-]+)@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", header):
        hints.append(m.group(0).lower())
        hints.append(m.group(1).lower())
    for m in re.finditer(r"(?:github\.com|gitlab\.com|gitforge\.example)/([A-Za-z0-9_-]{3,})", header, re.I):
        hints.append(m.group(1).lower())
    # Deduplicate preserving order
    seen = set()
    out: List[str] = []
    for h in hints:
        hl = h.lower().strip()
        if len(hl) >= 3 and hl not in seen:
            seen.add(hl)
            out.append(hl)
    return out


_DURATION_WORDS_RE = re.compile(r"\b(?:over\s+|for\s+|across\s+|about\s+)?(\d+|one|two|three|four|five|six|several)?\s*(months?|weeks?)\b", re.I)
_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "several": 2}


def extract_claimed_duration_days(text: str) -> Optional[int]:
    """Return approximate minimum claimed build duration in days (or None)."""
    m = _DURATION_WORDS_RE.search(text or "")
    if not m:
        return None
    raw_n = (m.group(1) or "1").lower()
    n = int(raw_n) if raw_n.isdigit() else _WORD_NUM.get(raw_n, 1)
    unit = m.group(2).lower()
    return n * (30 if unit.startswith("month") else 7)


@dataclass
class ResumeClaim:
    claim_text: str
    raw_quote: str


@dataclass
class ParsedProject:
    name: str
    repo_name: Optional[str]
    repo_url: Optional[str]
    header_line: str = ""
    claims: List[ResumeClaim] = field(default_factory=list)


@dataclass
class JDRequirement:
    text: str
    raw_quote: str
    is_must_have: bool = True


def _bullet_text(line: str) -> Optional[str]:
    m = BULLET_RE.fullmatch(line.strip())
    return m.group(1) if m else None


def _bullet_items(lines: List[str]) -> List[str]:
    items: List[str] = []
    wrapped = False
    for line in lines:
        bt = _bullet_text(line)
        if bt is not None:
            items.append(line.strip())
            wrapped = True
        elif wrapped and line[:1] in (" ", "\t") and has_text(line):
            items[-1] += " " + line.strip()
        else:
            wrapped = False
    return items


def extract_jd_requirements(job_text: str) -> List[JDRequirement]:
    """Extract Requirements section bullets (distinguishing must-have vs nice-to-have)."""
    lines = job_text.split("\n")
    in_req = False
    req_level: Optional[int] = None
    is_must = True
    reqs: List[JDRequirement] = []
    fallback_lines: List[str] = []
    buf: List[Tuple[str, bool]] = []

    def _flush(buffer: List[Tuple[str, bool]]) -> None:
        wrapped = False
        cur_quote = ""
        cur_must = True
        for raw_ln, mflag in buffer:
            bt = _bullet_text(raw_ln)
            if bt is not None:
                if cur_quote:
                    reqs.append(JDRequirement(text=_bullet_text(cur_quote) or cur_quote, raw_quote=cur_quote, is_must_have=cur_must))
                cur_quote = raw_ln.strip()
                cur_must = mflag
                wrapped = True
            elif wrapped and raw_ln[:1] in (" ", "\t") and has_text(raw_ln):
                cur_quote += " " + raw_ln.strip()
            else:
                if cur_quote:
                    reqs.append(JDRequirement(text=_bullet_text(cur_quote) or cur_quote, raw_quote=cur_quote, is_must_have=cur_must))
                    cur_quote = ""
                wrapped = False
        if cur_quote:
            reqs.append(JDRequirement(text=_bullet_text(cur_quote) or cur_quote, raw_quote=cur_quote, is_must_have=cur_must))

    for ln in lines:
        stripped = ln.strip()
        hm = HEADING_RE.fullmatch(stripped)
        if hm is not None:
            lvl = len(hm.group(1))
            title = hm.group(2).strip().lower()
            if in_req and req_level is not None and lvl <= req_level:
                in_req = False
                req_level = None
            if not in_req and title.startswith("requirements"):
                in_req = True
                req_level = lvl
                is_must = True
                continue
        if in_req:
            low = stripped.lower()
            if low.startswith("nice to have") or low.startswith("preferred") or low.startswith("bonus"):
                is_must = False
                continue
            if low.startswith("must have") or low.startswith("required"):
                is_must = True
                continue
            buf.append((ln, is_must))
        else:
            fallback_lines.append(ln)

    _flush(buf)
    if reqs:
        return reqs
    # Fallback when JD has no heading starting with "Requirements".
    return [
        JDRequirement(text=_bullet_text(item) or item, raw_quote=item, is_must_have=True)
        for item in _bullet_items(fallback_lines)
    ]


def match_projects_in_resume(resume_text: str, repos: List[Dict[str, str]]) -> List[ParsedProject]:
    """Match repositories by URL (fallback: repo name), keeping order of appearance."""
    lines = resume_text.split("\n")
    matched: List[ParsedProject] = []
    used_repos = set()

    def _collect_below(idx: int) -> List[ResumeClaim]:
        below: List[str] = []
        for following in lines[idx + 1:]:
            if SECTION_HEADER_RE.fullmatch(following.strip()):
                break
            wrapped = below and following[:1] in (" ", "\t") and has_text(following)
            if _bullet_text(following) is None and not wrapped:
                break
            below.append(following)
        out: List[ResumeClaim] = []
        for item in _bullet_items(below):
            out.append(ResumeClaim(claim_text=_bullet_text(item) or item, raw_quote=item))
        return out

    for repo in repos:
        url = repo.get("url", "")
        rname = repo["name"]
        found = False
        if url:
            pat = re.compile(re.escape(url) + r"(?![\w-])")
            for idx, line in enumerate(lines):
                m = pat.search(line)
                if m is None:
                    continue
                title = line[: m.start()].strip()
                if not title and idx > 0:
                    title = lines[idx - 1].strip()
                name = TITLE_END_RE.split(title)[0].strip(" \t:(") or rname
                matched.append(ParsedProject(name=name, repo_name=rname, repo_url=url, header_line=line.strip(), claims=_collect_below(idx)))
                used_repos.add(rname)
                found = True
                break
        if not found:
            # Fallback: match bare repository name on a project header line.
            pat_name = re.compile(r"\b" + re.escape(rname) + r"\b", re.I)
            for idx, line in enumerate(lines):
                if SECTION_HEADER_RE.fullmatch(line.strip()):
                    continue
                if _bullet_text(line) is not None:
                    continue
                if pat_name.search(line):
                    title = line.strip()
                    name = TITLE_END_RE.split(title)[0].strip(" \t:(") or rname
                    matched.append(ParsedProject(name=name, repo_name=rname, repo_url=url or None, header_line=title, claims=_collect_below(idx)))
                    used_repos.add(rname)
                    found = True
                    break
        if not found:
            matched.append(ParsedProject(name=rname, repo_name=rname, repo_url=url or None, claims=[]))
            used_repos.add(rname)

    # Deduplicate project names cleanly (harness enforces unique project names).
    seen_names: Dict[str, int] = {}
    for proj in matched:
        if proj.name in seen_names:
            proj.name = f"{proj.name} ({proj.repo_name})"
        seen_names[proj.name] = seen_names.get(proj.name, 0) + 1
    return matched


def project_relevance_score(project_text: str, requirements: List[JDRequirement]) -> float:
    """Simple lexical relevance score against JD requirements."""
    if not requirements:
        return 0.5
    doc_toks = token_set(project_text)
    weighted_sum = 0.0
    total_weight = 0.0
    for req in requirements:
        w = 2.0 if req.is_must_have else 1.0
        weighted_sum += w * jaccard_or_recall(token_set(req.text), doc_toks)
        total_weight += w
    return round(weighted_sum / total_weight, 4) if total_weight > 0 else 0.0
