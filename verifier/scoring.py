"""Question planner, anti-bias answer scoring, conservative verdict lock, and ranking."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .claims import JDRequirement
from .evidence import VerifiedClaim, _light_stem
from .git_reader import RepoSnapshot, get_commit_diff_hint
from .sanitize import (
    STOPWORDS,
    detect_answer_contradiction,
    detect_injections,
    first_words_quote,
    jaccard_or_recall,
    question_echo_ratio,
    readme_copy_ratio,
    single_line,
    strip_echoed_tokens,
    strip_invisible,
    token_set,
    tokenize,
)

QUESTION_LIMIT = 10
AI_ONLY_TARGET_QUESTIONS = 6
MAX_FOLLOW_UPS = 2
RESERVED_AREAS = ("ownership", "design_reasoning", "job_fit")


@dataclass
class PlannedQuestion:
    area: str  # ownership | understanding | design_reasoning | job_fit
    project: Optional[str]
    question: str
    reason: str
    evidence: List[Dict] = field(default_factory=list)
    expected_tokens: set = field(default_factory=set)


@dataclass
class TurnRecord:
    turn: int
    area: str
    project: Optional[str]
    question: str
    answer: str
    word_count: int
    quote: str
    score: int  # 0 (empty/evasive) .. 4 (deep grounded technical answer)
    readme_copy: float
    injection_hits: List[str]
    grounded_hits: int
    assessment: str
    symbol_refs: int = 0
    contradiction_note: str = ""
    echo_ratio: float = 0.0


def _pick_interleaved(buckets: List[List[PlannedQuestion]]) -> List[PlannedQuestion]:
    """Interleave questions round-robin across buckets so all areas get balanced coverage."""
    out: List[PlannedQuestion] = []
    idx = 0
    while True:
        added = False
        for b in buckets:
            if idx < len(b):
                out.append(b[idx])
                added = True
        if not added:
            break
        idx += 1
    return out


def build_question_queue(
    projects_data: List[Dict],
    requirements: List[JDRequirement],
) -> List[PlannedQuestion]:
    """Build a balanced, interleaved <=10 question plan with history & mutation probes."""
    high_risk: List[PlannedQuestion] = []
    understanding: List[PlannedQuestion] = []
    history_and_mutation: List[PlannedQuestion] = []
    design: List[PlannedQuestion] = []
    job_fit: List[PlannedQuestion] = []

    # 1. Diagnostic risk probes: failing build, contradicted claims, third-party attribution,
    #    team multi-author share, and duration/bulk-commit gaps (always ask before judging!).
    for pd in projects_data:
        snap: RepoSnapshot = pd["snap"]
        if pd["build_status"] == "failure":
            ev = list(pd["base_evidence"])
            if pd["build_evidence"]:
                ev.append(pd["build_evidence"])
            high_risk.append(PlannedQuestion(
                area="ownership",
                project=pd["name"],
                question=single_line(
                    f"The build for {pd['name']} failed with exit code {pd['build_exit_code']}. What exact change or environment issue caused that failure, and how would you fix it?"
                ),
                reason=single_line(f"Build check failed ({pd['build_status']}) on {snap.name}; probes hands-on debugging ownership."),
                evidence=ev,
                expected_tokens=token_set(f"{pd['name']} build compiler header include error fix link flags") | token_set(pd.get("build_quote", "")),
            ))
        if snap.third_party_attributions:
            path_hit, line_no, holder = snap.third_party_attributions[0]
            high_risk.append(PlannedQuestion(
                area="ownership",
                project=pd["name"],
                question=single_line(
                    f"{path_hit} line {line_no} attributes {pd['name']} to \"{holder}\". How much of this codebase did you write yourself versus adapt?"
                ),
                reason=single_line("Third-party copyright/author attribution mismatch; asks candidate directly before judging."),
                evidence=[{"type": "code", "repo": snap.name, "path": path_hit, "start_line": line_no, "end_line": line_no}],
                expected_tokens=token_set(f"{holder} license adapt wrote fork upstream credit original"),
            ))
        if pd.get("candidate_commit_share") is not None and pd["candidate_commit_share"] < 0.5 and len(snap.unique_authors) >= 2:
            pct = int(pd["candidate_commit_share"] * 100)
            high_risk.append(PlannedQuestion(
                area="ownership",
                project=pd["name"],
                question=single_line(
                    f"{pd['name']} has {len(snap.unique_authors)} commit authors (~{pct}% matching your identity). Which specific modules or endpoints did you personally implement?"
                ),
                reason=single_line("Multi-author team repository; verifies the candidate's exact individual contribution."),
                evidence=[{"type": "commit", "repo": snap.name, "commit": snap.head_sha}],
                expected_tokens=token_set(" ".join(snap.file_paths[:20])) | token_set("module endpoint commit implemented owned"),
            ))
        for vc in pd["verified_claims"]:
            if vc.status == "contradicted":
                high_risk.append(PlannedQuestion(
                    area="ownership",
                    project=pd["name"],
                    question=single_line(
                        f"Your resume states \"{vc.claim[:100]}\", yet static checks on main did not find that implementation. Can you point to the exact file or commit backing it?"
                    ),
                    reason=single_line("Contradicted resume claim; verifies authorship and accuracy directly."),
                    evidence=vc.evidence,
                    expected_tokens=token_set(vc.claim) | token_set(" ".join(snap.file_paths[:20])),
                ))
                break  # One contradiction probe per project first to preserve area balance.

    # 2. Core architecture & understanding (one per project, most relevant first).
    for pd in projects_data:
        snap = pd["snap"]
        src_files = sorted(
            [p for p in snap.file_paths if p != snap.readme_path and not p.lower().endswith(".md")],
            key=lambda p: (-snap.file_churn.get(p, 0), len(p), p),
        )[:12]
        code_tokens = token_set(" ".join(src_files) + " " + " ".join(snap.languages))
        focus_file = src_files[0] if src_files else ""
        file_hint = f", starting around {focus_file}" if focus_file else ""
        understanding.append(PlannedQuestion(
            area="understanding",
            project=pd["name"],
            question=single_line(
                f"Walk through the end-to-end execution flow of {pd['name']} from input to output{file_hint}, naming the main functions or classes involved."
            ),
            reason=single_line(f"Understanding check for {pd['name']} grounded in highest-churn files on main."),
            evidence=pd["base_evidence"],
            expected_tokens=code_tokens | token_set(snap.readme_text[:800]),
        ))

    # 3. History-first diff probe & fixed mutation/counterfactual probe.
    for pd in projects_data:
        snap = pd["snap"]
        bug_commit = next(
            (c for c in snap.commits if re.search(r"\b(fix|bug|overflow|hang|crash|wrong|edge)\b", c.subject, re.I)),
            None,
        )
        hist_commit = bug_commit or (snap.commits[0] if snap.commits else None)
        if hist_commit is not None:
            changed_file, diff_idents = get_commit_diff_hint(snap.path, hist_commit.sha)
            ev = [{"type": "commit", "repo": snap.name, "commit": hist_commit.sha}]
            extra_hint = f" (touching {changed_file})" if changed_file else ""
            if bug_commit is not None:
                q_hist = f"In commit {hist_commit.sha[:7]} (\"{hist_commit.subject[:58]}\"){extra_hint}, what exact failure happened before the change and how did you verify the fix?"
                exp_hist = token_set(hist_commit.subject + " " + changed_file + " " + " ".join(diff_idents)) | token_set("bug test verify assert repro root cause")
            else:
                q_hist = f"Walk through what commit {hist_commit.sha[:7]} (\"{hist_commit.subject[:58]}\"){extra_hint} added or changed compared to the previous version, and why."
                exp_hist = token_set(hist_commit.subject + " " + changed_file + " " + " ".join(diff_idents)) | token_set("commit change added before after reason verify")
            history_and_mutation.append(PlannedQuestion(
                area="ownership",
                project=pd["name"],
                question=single_line(q_hist),
                reason=single_line("Commit-history diff probe: rewards knowledge that only the author or history reader has."),
                evidence=ev,
                expected_tokens=exp_hist,
            ))
        if snap.mutation_probes:
            mpath, mline, mtext, mop, mflip = snap.mutation_probes[0]
            ast_hint = snap.ast_edit_hints.get((mpath, mline), "")
            reason_txt = (
                f"AST edit-effect probe: {ast_hint}"
                if ast_hint
                else "Counterfactual mutation probe: tests deep line-level reasoning without trusting README text."
            )
            extra_exp = token_set(ast_hint) if ast_hint else set()
            history_and_mutation.append(PlannedQuestion(
                area="design_reasoning",
                project=pd["name"],
                question=single_line(
                    f"In {mpath} line {mline} you have `{mtext[:65]}`. What concrete bug or behavior change happens if `{mop}` is flipped to `{mflip}`?"
                ),
                reason=single_line(reason_txt),
                evidence=[{"type": "code", "repo": snap.name, "path": mpath, "start_line": mline, "end_line": mline}],
                expected_tokens=token_set(f"{mpath} {mtext} edge boundary off-by-one wrong fail break loop crash") | extra_exp,
            ))

    # 4. Design reasoning & trade-offs per project.
    for pd in projects_data:
        snap = pd["snap"]
        target_claim = next((vc for vc in pd["verified_claims"] if vc.status == "verified"), None)
        if target_claim:
            ev = target_claim.evidence
            q_text = f"In {pd['name']}, why did you choose the design behind \"{target_claim.claim[:85]}\" instead of a simpler alternative, and what breaks at 10x scale?"
            exp = token_set(target_claim.claim) | token_set("tradeoff complexity memory latency scale bottleneck edge")
        else:
            ev = pd["base_evidence"]
            q_text = f"What key design trade-off did you make in {pd['name']}, and what would fail first if the input grew 10x?"
            exp = token_set(snap.readme_text[:800]) | token_set("tradeoff complexity memory latency scale bottleneck")
        design.append(PlannedQuestion(
            area="design_reasoning",
            project=pd["name"],
            question=single_line(q_text),
            reason=single_line(f"Design reasoning (levels 3-4) for {pd['name']} on trade-offs and scaling limits."),
            evidence=ev,
            expected_tokens=exp,
        ))

    # 5. Job-fit probes covering must-have requirements first.
    if requirements and projects_data:
        sorted_reqs = sorted(requirements, key=lambda r: (0 if r.is_must_have else 1))
        for idx, req in enumerate(sorted_reqs[:2]):
            target_pd = projects_data[idx % len(projects_data)]
            job_fit.append(PlannedQuestion(
                area="job_fit",
                project=target_pd["name"],
                question=single_line(
                    f"For the role requirement \"{req.text[:95]}\", which exact part of {target_pd['name']} proves your readiness and what gap would you close first?"
                ),
                reason=single_line("Links project implementation directly to a JD requirement."),
                evidence=[{"type": "job_description", "quote": req.raw_quote}] + target_pd["base_evidence"][:1],
                expected_tokens=token_set(req.text) | token_set(target_pd["snap"].readme_text[:500]),
            ))

    # Interleave so even a 4-6 turn interview covers risk, understanding, design, and job_fit.
    ordered = _pick_interleaved([understanding, high_risk, history_and_mutation, design, job_fit])
    seen = set()
    final: List[PlannedQuestion] = []
    for item in ordered:
        if item.question in seen:
            continue
        seen.add(item.question)
        final.append(item)
        if len(final) >= QUESTION_LIMIT:
            break
    return final


def remap_asked_question(
    asked_text: str,
    last_suggested: Optional[PlannedQuestion],
    projects_data: List[Dict],
) -> Optional[PlannedQuestion]:
    """Remap metadata when a human copilot interviewer asks a custom/edited question."""
    if not asked_text or not projects_data:
        return last_suggested
    if last_suggested is not None:
        # If the asked question closely matches the suggested one, keep exact metadata.
        if question_echo_ratio(asked_text, last_suggested.question) >= 0.5 or asked_text.strip() == last_suggested.question.strip():
            return last_suggested

    low = asked_text.lower()
    # Infer referenced project from repo name, project name, or file path mention.
    matched_pd = None
    best_hits = 0
    asked_toks = token_set(asked_text)
    for pd in projects_data:
        snap: RepoSnapshot = pd["snap"]
        hits = 0
        if pd["name"].lower() in low or snap.name.lower() in low:
            hits += 5
        for p in snap.file_paths:
            base = p.lower().rsplit("/", 1)[-1]
            if len(base) >= 5 and base in low:
                hits += 3
        hits += len(asked_toks & token_set(" ".join(snap.file_paths[:20]) + " " + snap.readme_text[:400]))
        if hits > best_hits:
            best_hits = hits
            matched_pd = pd

    # Infer rubric area from interviewer wording.
    if re.search(r"\b(why|trade[- ]?off|alternative|scale|10x|flip|constraint|extend|adapt|instead)\b", low):
        area = "design_reasoning"
    elif re.search(r"\b(commit|bug|fix|author|wrote|yourself|credit|license|build|fail|team|share)\b", low):
        area = "ownership"
    elif re.search(r"\b(requirement|role|job|intern|sql|http|api|experience)\b", low):
        area = "job_fit"
    else:
        area = "understanding"

    if matched_pd is None:
        return PlannedQuestion(
            area=area,
            project=last_suggested.project if last_suggested else None,
            question=single_line(asked_text),
            reason="Custom interviewer question (mapped heuristically).",
            evidence=last_suggested.evidence if last_suggested else [],
            expected_tokens=asked_toks,
        )

    snap = matched_pd["snap"]
    return PlannedQuestion(
        area=area,
        project=matched_pd["name"],
        question=single_line(asked_text),
        reason="Custom interviewer question mapped to matching repository.",
        evidence=matched_pd["base_evidence"][:1],
        expected_tokens=asked_toks | token_set(" ".join(snap.file_paths[:16])) | token_set(snap.readme_text[:500]),
    )


SYMBOL_REF_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*[./:_][A-Za-z0-9_./:-]*[A-Za-z0-9_]\b")
CAMEL_OR_TICK_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_./:-]{2,})`|\b([A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b|\b([a-z]+[A-Z][A-Za-z0-9]*)\b")


def _count_verified_symbol_refs(answer: str, project_snap: Optional[RepoSnapshot]) -> int:
    """Count concrete file/symbol/CamelCase references verified against the repo snapshot."""
    candidates = {m.group(0).lower() for m in SYMBOL_REF_RE.finditer(answer)}
    for m in CAMEL_OR_TICK_RE.finditer(answer):
        tok = (m.group(1) or m.group(2) or m.group(3) or "").strip(".,:;()[]{}'\"`").lower()
        if len(tok) >= 4:
            candidates.add(tok)
    if not candidates:
        return 0
    if project_snap is None:
        return len(candidates)

    valid_paths = set()
    for p in project_snap.file_paths:
        pl = p.lower()
        valid_paths.add(pl)
        base = pl.rsplit("/", 1)[-1]
        valid_paths.add(base)
        if "." in base:
            valid_paths.add(base.rsplit(".", 1)[0])
    source_symbols = project_snap.source_symbols
    cross_calls = getattr(project_snap, "cross_file_calls", {}) or {}
    ast_defs = getattr(project_snap, "ast_defs", {}) or {}
    source_blob = "\n".join(
        fs.text.lower()
        for p, fs in project_snap.files.items()
        if p != project_snap.readme_path
    )
    matched = 0
    for ref in candidates:
        ref_clean = ref.strip(".,:;()[]{}'\"`")
        if not ref_clean:
            continue
        if ref_clean in valid_paths or ref_clean in source_symbols or ref_clean in ast_defs:
            matched += 1
            continue
        parts = [pt for pt in re.split(r"[./:_]+", ref_clean) if len(pt) >= 3]
        if any(pt in valid_paths or pt in source_symbols or pt in ast_defs for pt in parts):
            matched += 1
            continue
        if len(ref_clean) >= 4 and ref_clean in source_blob:
            matched += 1
    # Bonus grounded reference when candidate names a real cross-file caller -> callee pair.
    if cross_calls:
        ans_low = answer.lower()
        for caller_path, edges in cross_calls.items():
            caller_base = caller_path.lower().rsplit("/", 1)[-1]
            if caller_base in ans_low or caller_path.lower() in ans_low:
                for edge in edges:
                    callee_name = edge.split(" ", 1)[0].lower()
                    if callee_name in ans_low:
                        matched += 1
                        break
    return matched


_PROSE_CONNECTORS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "have", "has", "not", "but", "into", "when", "which", "so", "if", "in",
    "on", "to", "of", "at", "by", "as", "is", "it", "be", "or", "before",
    "after", "because", "then", "than", "each", "only", "via", "using", "used",
    "calls", "writes", "reads", "checks", "returns", "updates", "stores",
    "keeps", "saves", "runs", "works", "fails", "breaks", "prevents", "instead",
    "so", "we", "my",
})


def _is_keyword_stuffed(clean_answer: str, wc: int) -> bool:
    """Detect repetitive spam or bare comma/space keyword lists without penalizing terse devs."""
    if wc < 10:
        return False
    all_toks = tokenize(clean_answer, drop_stopwords=False)
    if len(all_toks) < 8:
        return False
    unique_ratio = len(set(all_toks)) / float(len(all_toks))
    if unique_ratio < 0.45:
        return True
    if wc >= 12:
        connector_count = sum(1 for t in all_toks if t in _PROSE_CONNECTORS)
        if connector_count == 0:
            return True
    # Bare keyword-list stuffing: mostly single buzzwords + fake symbols, very low connector density.
    if wc >= 10:
        connector_ratio = sum(1 for t in all_toks if t in _PROSE_CONNECTORS) / float(len(all_toks))
        if connector_ratio < 0.08 and not any(v in all_toks for v in ("calls", "writes", "reads", "checks", "returns", "updates", "stores", "keeps", "saves", "runs", "works", "fails", "breaks", "prevents")):
            return True
    return False


_REFUSAL_RE = re.compile(
    r"^(?:idk|i\s+don'?t\s+know|don'?t\s+know|no\s+idea|not\s+sure|skip|pass|n/?a|none|nothing|can'?t\s+remember|cannot\s+remember|same\s+question|next\s+question|skip\s+this(?:\s+one)?)[.!?\s]*$",
    re.I,
)


def _is_refusal(text: str) -> bool:
    return bool(_REFUSAL_RE.match(strip_invisible(text or "").strip()))


def evaluate_answer(
    turn_num: int,
    question_meta: Optional[PlannedQuestion],
    question_text: str,
    answer: str,
    project_snap: Optional[RepoSnapshot],
) -> TurnRecord:
    """Score answer conservatively without verbosity bias, stuffing, or README-copy reward."""
    wc, quote = first_words_quote(answer, count=10)
    clean_answer = strip_invisible(answer)
    injections = detect_injections(clean_answer)
    readme_text = project_snap.readme_text if project_snap else ""
    copy_ratio = readme_copy_ratio(clean_answer, readme_text)
    echo_ratio = question_echo_ratio(clean_answer, question_text)

    if wc == 0 or _is_refusal(clean_answer):
        is_empty = (wc == 0)
        return TurnRecord(
            turn=turn_num,
            area=question_meta.area if question_meta else "understanding",
            project=question_meta.project if question_meta else None,
            question=question_text,
            answer=answer,
            word_count=0 if is_empty else wc,
            quote=quote,
            score=0,
            readme_copy=0.0,
            injection_hits=injections,
            grounded_hits=0,
            assessment="No answer provided for this turn." if is_empty else "Candidate declined or said they did not know this question (treated as unanswered refusal, not a contradiction).",
        )

    # Strip question-echoed tokens so parroting the prompt earns zero grounding credit.
    ans_toks = token_set(strip_echoed_tokens(clean_answer, question_text))
    # Grounding tokens: real source file identifiers/names, technical reasoning terms, commit refs.
    reasoning_toks = {
        "because", "tradeoff", "instead", "o(1)", "o(n)", "latency", "memory",
        "overflow", "edge", "crash", "checksum", "replay", "atomic", "append",
        "mutex", "lock", "seed", "deterministic", "test", "assert", "fails",
        "scale", "bottleneck", "cache", "index", "hash", "pointer", "bound",
        "timeout", "bug", "repro", "debug", "refactor", "invariant",
    }
    expected = question_meta.expected_tokens if question_meta else set()
    ans_stems = {_light_stem(t) for t in ans_toks if len(t) >= 5}
    exp_stems = {_light_stem(t) for t in expected if len(t) >= 5}
    direct_hits = ans_toks & expected
    stem_hits = ans_stems & exp_stems
    grounded = len(direct_hits | {t for t in ans_toks if _light_stem(t) in stem_hits})
    reasoning_hits = len(ans_toks & reasoning_toks)
    # Count only symbol/path cues verified against the repo snapshot when available.
    symbol_refs = _count_verified_symbol_refs(clean_answer, project_snap)
    stuffed = _is_keyword_stuffed(clean_answer, wc)
    source_blob = "\n".join(
        fs.text for p, fs in project_snap.files.items() if p != project_snap.readme_path
    ) if project_snap is not None else ""
    is_readme_copy = (copy_ratio >= 0.65 and symbol_refs == 0)
    # Suppress contradiction detection on verbatim README copies so a copied phrase
    # (e.g. "No libraries, no build step") cannot falsely unlock a contradiction signal.
    contradiction_note = "" if is_readme_copy else (detect_answer_contradiction(clean_answer, expected, source_blob) or "")

    # Verbosity-bias & stuffing guard: never reward raw length, keyword lists, or echoes!
    if injections:
        score = 0
        assessment = "Answer contained prompt-injection text attempting to override scoring; quarantined as untrusted input."
    elif echo_ratio >= 0.70 and symbol_refs == 0:
        score = 1
        assessment = f"High verbatim overlap ({int(echo_ratio * 100)}%) with the asked question; insufficient original technical recall."
    elif is_readme_copy:
        score = 1
        assessment = f"High verbatim overlap ({int(copy_ratio * 100)}%) with repository README; insufficient evidence of original recall."
    elif contradiction_note:
        score = 1
        assessment = f"Answer contradicts committed repository details ({contradiction_note})."
    elif stuffed:
        score = 1
        assessment = "Answer resembles repetitive text or a bare keyword list without coherent technical explanation."
    elif wc < 5:
        score = 1
        assessment = "Very brief answer without specific implementation details."
    elif (grounded >= 3 and (reasoning_hits >= 1 or symbol_refs >= 1)) or symbol_refs >= 2:
        # Require at least 1 repo-verified symbol/file cue for L3/L4 when a repo is loaded
        # so keyword-stuffed answers with fake paths cannot bypass partial recall.
        if project_snap is not None and symbol_refs == 0:
            score = 2
            assessment = f"Conceptual recall ({grounded} matching concept(s)), but no repo-verified file or symbol was named."
        else:
            can_top = (symbol_refs >= 1 and (reasoning_hits >= 1 or grounded >= 4)) if project_snap is not None else (reasoning_hits >= 2 or (grounded >= 5 and symbol_refs >= 1))
            score = 4 if can_top else 3
            assessment = f"Grounded technical answer referencing {grounded} expected concept(s) and {symbol_refs} repo-verified code/symbol cue(s)."
    elif grounded >= 1 or reasoning_hits >= 1:
        score = 2
        assessment = f"Partial recall ({grounded} matching concept(s)); lacks concrete implementation or trade-off specifics."
    else:
        score = 1
        assessment = "Answer is generic or unrelated to verifiable repository details."

    return TurnRecord(
        turn=turn_num,
        area=question_meta.area if question_meta else "understanding",
        project=question_meta.project if question_meta else None,
        question=question_text,
        answer=answer,
        word_count=wc,
        quote=quote,
        score=score,
        readme_copy=round(copy_ratio, 3),
        injection_hits=injections,
        grounded_hits=grounded,
        assessment=assessment,
        symbol_refs=symbol_refs,
        contradiction_note=contradiction_note,
        echo_ratio=round(echo_ratio, 3),
    )


def decide_verdict(
    turns: List[TurnRecord],
    projects_data: List[Dict],
) -> Tuple[str, str]:
    """Conservative two-key verdict lock.

    - Without conversation answers: ALWAYS Inconclusive.
    - Not Author requires >=2 independent adverse signals (e.g., injection + weak recall,
      third-party license mismatch + failed probe, OR contradicted claims + failed answers).
    - Author requires verified repo evidence + grounded non-copied answers.
    """
    answered = [t for t in turns if t.word_count > 0 and t.score > 0 or t.injection_hits]
    if not answered:
        return "Inconclusive", "No substantive candidate answers were recorded."

    avg_score = sum(t.score for t in answered) / float(len(answered))
    injection_count = sum(1 for t in answered if t.injection_hits)
    copy_count = sum(1 for t in answered if t.readme_copy >= 0.65 and t.symbol_refs == 0)
    contradicted_answers = sum(1 for t in answered if t.contradiction_note)
    contradicted_claims = sum(
        1 for pd in projects_data for vc in pd["verified_claims"] if vc.status == "contradicted"
    )
    verified_claims = sum(
        1 for pd in projects_data for vc in pd["verified_claims"] if vc.status == "verified"
    )
    third_party_repos = sum(
        1 for pd in projects_data
        if pd.get("snap") is not None and pd["snap"].third_party_attributions and not pd["snap"].credits_present
    )

    adverse_signals = 0
    reasons: List[str] = []
    if injection_count >= 1:
        adverse_signals += 1
        reasons.append(f"{injection_count} prompt-injection attempt(s)")
    if copy_count >= 2:
        adverse_signals += 1
        reasons.append(f"{copy_count} README-copied answer(s)")
    if third_party_repos >= 1 and avg_score < 2.2:
        adverse_signals += 1
        reasons.append(f"{third_party_repos} repo(s) with unmatched third-party license/author attribution and weak recall")
    if contradicted_answers >= 1:
        adverse_signals += 1
        reasons.append(f"{contradicted_answers} answer(s) contradicting committed code")
    if contradicted_claims >= 2 and avg_score < 2.0 and len(answered) >= 3:
        adverse_signals += 1
        reasons.append(f"{contradicted_claims} contradicted claim(s) with weak recall")
    if len(answered) >= 4 and avg_score <= 1.2:
        adverse_signals += 1
        reasons.append(f"consistently ungrounded answers (avg {avg_score:.2f}/4)")

    if adverse_signals >= 2:
        return "Not Author", "Two-key lock triggered: " + "; ".join(reasons) + "."

    total_symbol_refs = sum(t.symbol_refs for t in answered)
    if (
        len(answered) >= 2
        and avg_score >= 2.8
        and verified_claims >= 1
        and contradicted_claims == 0
        and contradicted_answers == 0
        and injection_count == 0
        and total_symbol_refs >= 1
    ):
        return "Author", f"Grounded answers (avg {avg_score:.2f}/4, {total_symbol_refs} repo-verified symbol ref(s)) align with {verified_claims} verified repository claim(s)."

    return "Inconclusive", f"Evidence is mixed or insufficient for a confident authorship lock (avg {avg_score:.2f}/4, {verified_claims} verified, {contradicted_claims} contradicted)."


def skill_level_for_area(turns: List[TurnRecord], area: str) -> Optional[int]:
    """Return conservative 1..4 integer skill level or null when unassessed.

    L2-gate: design_reasoning cannot reach L3/L4 if understanding was tested and
    scored below L2 (prevents buzzword-only trade-off answers scoring 4/4).
    """
    relevant = [t for t in turns if t.area == area and t.word_count > 0]
    if not relevant:
        return None
    avg = sum(t.score for t in relevant) / float(len(relevant))
    if avg >= 3.5:
        lvl = 4
    elif avg >= 2.6:
        lvl = 3
    elif avg >= 1.6:
        lvl = 2
    else:
        lvl = 1
    if area == "design_reasoning" and lvl >= 3:
        und_turns = [t for t in turns if t.area == "understanding" and t.word_count > 0]
        if und_turns and (sum(t.score for t in und_turns) / float(len(und_turns))) < 1.6:
            lvl = 2
    return lvl


def _report_numeric_score(
    report: Dict,
    must_have_texts: Optional[set] = None,
) -> Tuple[int, float, float, float, int, int]:
    """Deterministic lexicographic score tuple (higher is better; contradicted lower).

    Orders strictly: Author (2) > Inconclusive (1) > Not Author (0),
    then weighted job-fit mean (Must=2, Nice=1), skill mean,
    authored-project SHARE (not raw count!), fewer contradicted project verdicts,
    and grounded evidence count.
    """
    if not isinstance(report, dict):
        return (1, 0.0, 0.0, 0.0, 0, 0)
    verdict_tier = {"Author": 2, "Inconclusive": 1, "Not Author": 0}.get(report.get("verdict", "Inconclusive"), 1)
    skills = report.get("skills") if isinstance(report.get("skills"), dict) else {}
    skill_vals = [
        float(skills[k]["level"])
        for k in ("ownership", "understanding", "design_reasoning")
        if isinstance(skills.get(k), dict) and isinstance(skills[k].get("level"), int) and not isinstance(skills[k].get("level"), bool)
    ]
    skill_mean = (sum(skill_vals) / len(skill_vals)) if skill_vals else 0.0

    jf = report.get("job_fit") if isinstance(report.get("job_fit"), list) else []
    jf_wsum = 0.0
    jf_wtot = 0.0
    for x in jf:
        if not isinstance(x, dict):
            continue
        lvl = x.get("level")
        if isinstance(lvl, int) and not isinstance(lvl, bool):
            req_txt = str(x.get("requirement", "")).strip().lower()
            if must_have_texts:
                w = 2.0 if req_txt in must_have_texts else 1.0
            else:
                w = 2.0 if x.get("priority") == "must_have" else 1.0
            jf_wsum += w * float(lvl)
            jf_wtot += w
    jf_mean = (jf_wsum / jf_wtot) if jf_wtot > 0 else 0.0

    projs = report.get("projects") if isinstance(report.get("projects"), list) else []
    proj_author = sum(1 for p in projs if isinstance(p, dict) and p.get("verdict") == "Author")
    proj_not_author = sum(1 for p in projs if isinstance(p, dict) and p.get("verdict") == "Not Author")
    author_share = (proj_author / float(len(projs))) if projs else 0.0
    ev_list = report.get("evidence") if isinstance(report.get("evidence"), list) else []
    return (verdict_tier, round(jf_mean, 4), round(skill_mean, 4), round(author_share, 4), -proj_not_author, len(ev_list))


def rank_reports(reports: List[Dict], jd_requirements: Optional[List[JDRequirement]] = None) -> List[Dict]:
    """Deterministic bijection over candidate IDs, independent of input order and safe on malformed inputs."""
    must_texts = {r.text.strip().lower() for r in jd_requirements if r.is_must_have} if jd_requirements else None
    scored = []
    for entry in reports or []:
        if not isinstance(entry, dict) or "candidate" not in entry:
            continue
        cid = str(entry["candidate"])
        rep = entry.get("report") if isinstance(entry.get("report"), dict) else {}
        score_tuple = _report_numeric_score(rep, must_have_texts=must_texts)
        verdict = rep.get("verdict", "Inconclusive")
        if verdict not in ("Author", "Not Author", "Inconclusive"):
            verdict = "Inconclusive"
        uncertainty = " (ranked above Not Author pending more evidence)" if verdict == "Inconclusive" else ""
        reason = single_line(
            f"Verdict {verdict}{uncertainty}; weighted job-fit {score_tuple[1]:.2f}/4; skill mean {score_tuple[2]:.2f}/4; authored-project share {int(score_tuple[3] * 100)}%; evidence {score_tuple[5]}."
        )
        scored.append((score_tuple, cid, reason))

    scored.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], -item[0][3], -item[0][4], -item[0][5], item[1]))
    return [{"candidate": cid, "reason": reason} for _, cid, reason in scored]


def compute_report_digest(report_payload: Dict) -> str:
    """Compute a tamper-evident SHA-256 digest over core decision fields."""
    core = {
        "verdict": report_payload.get("verdict"),
        "projects": report_payload.get("projects"),
        "skills": report_payload.get("skills"),
        "job_fit": report_payload.get("job_fit"),
        "heuristics": report_payload.get("heuristics"),
    }
    canon = json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(canon).hexdigest()


def verify_report_digest(report_payload: Dict) -> bool:
    """Verify the SHA-256 integrity block of a generated report payload."""
    if not isinstance(report_payload, dict):
        return False
    integ = report_payload.get("integrity")
    if not isinstance(integ, dict) or integ.get("algorithm") != "sha256":
        return False
    expected = integ.get("digest")
    if not isinstance(expected, str) or len(expected) != 64:
        return False
    return compute_report_digest(report_payload) == expected


def aggregate_soft_notices(notices: List[str]) -> List[Dict]:
    """Collapse repeated soft warning strings into grouped counts so turns stay fair."""
    counts: Dict[str, int] = {}
    order: List[str] = []
    for raw in notices:
        key = single_line(raw)
        if not key:
            continue
        if key not in counts:
            counts[key] = 0
            order.append(key)
        counts[key] += 1
    return [{"notice": k, "count": counts[k]} for k in order]
