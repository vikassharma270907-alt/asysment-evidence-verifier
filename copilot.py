"""Deterministic, evidence-first AI Interviewer & Verifier (Track 3).

Speaks the official starter-kit stdio JSON-lines protocol (7 methods):
start, suggest, asked, record, notes, report, rank.

Pure Python 3.11 standard library: zero external packages, zero network calls,
zero hallucinated citations. Logs/tracebacks go strictly to stderr.
"""

import json
import resource
import sys
import traceback
from typing import Dict, List, Optional

from verifier.claims import (
    extract_candidate_identity,
    extract_claimed_duration_days,
    extract_jd_requirements,
    match_projects_in_resume,
    project_relevance_score,
)
from verifier.evidence import (
    build_quote_evidence,
    first_code_evidence,
    verify_claim,
)
from verifier.git_reader import candidate_matches_author, inspect_repo
from verifier.sanitize import (
    detect_injections,
    read_regular_text,
    read_text,
    single_line,
    token_set,
)
from verifier.scoring import (
    AI_ONLY_TARGET_QUESTIONS,
    MAX_FOLLOW_UPS,
    QUESTION_LIMIT,
    RESERVED_AREAS,
    PlannedQuestion,
    TurnRecord,
    aggregate_soft_notices,
    build_question_queue,
    compute_report_digest,
    decide_verdict,
    evaluate_answer,
    rank_reports,
    remap_asked_question,
    skill_level_for_area,
)

METHODS = ("start", "suggest", "asked", "record", "notes", "report", "rank")
MAX_REQUEST_BYTES = 16 * 1024 * 1024  # 16 MiB cap per JSON-lines request


class EvidenceCopilot:
    """Offline, hardened Track 3 interviewer with strict abstention."""

    def __init__(self) -> None:
        self.mode = "copilot"
        self.requirements = []
        self.projects_data: List[Dict] = []
        self.question_queue: List[PlannedQuestion] = []
        self.turns: List[TurnRecord] = []
        self.last_suggested: Optional[PlannedQuestion] = None
        self.current_question: str = ""
        self.resume_injections: List[str] = []
        self.follow_ups_issued: int = 0
        self.soft_notices: List[str] = []

    def start(self, resume, repos, job_description, build_results, mode):
        self.mode = mode
        resume_text = read_text(resume["text_path"])
        job_text = read_text(job_description["path"])
        self.resume_injections = detect_injections(resume_text)
        identity_hints = extract_candidate_identity(resume_text)
        self.requirements = extract_jd_requirements(job_text)
        builds = {r["repo"]: r for r in build_results}
        parsed_projects = match_projects_in_resume(resume_text, repos)
        repo_map = {r["name"]: r for r in repos}

        self.turns = []
        self.question_queue = []
        self.last_suggested = None
        self.current_question = ""
        self.projects_data = []
        self.follow_ups_issued = 0
        self.soft_notices = []

        for pp in parsed_projects:
            repo_meta = repo_map[pp.repo_name]
            snap = inspect_repo(repo_meta, detect_injections, identity_hints=identity_hints)
            build = builds.get(pp.repo_name)
            build_status = build["status"] if build else "unknown"
            build_exit = build.get("build_exit_code") if build else None
            build_ev, build_quote = build_quote_evidence(build)

            # Compute candidate's share of commits on main (including Co-authored-by trailers; no double counting).
            matching_commits = 0
            for c in snap.commits:
                primary_key = f"{c.author_name} <{c.author_email}>".strip() if (c.author_name or c.author_email) else ""
                if candidate_matches_author(primary_key, identity_hints) or any(
                    candidate_matches_author(f"{cn} <{ce}>", identity_hints) for cn, ce in c.co_authors
                ):
                    matching_commits += 1
            total_listed_commits = len(snap.commits)
            candidate_commit_share: Optional[float] = (
                round(matching_commits / float(total_listed_commits), 4)
                if total_listed_commits > 0 and identity_hints else None
            )

            # Check claimed duration (e.g. "over three months") vs actual git history span.
            dur_source = pp.header_line + " " + " ".join(c.claim_text for c in pp.claims)
            claimed_days = extract_claimed_duration_days(dur_source)
            duration_gap = (
                claimed_days is not None
                and claimed_days >= 14
                and snap.commit_count <= 2
                and snap.history_span_days < 2.0
            )

            verified_claims = [verify_claim(c, snap, build) for c in pp.claims]
            base_ev: List[Dict] = [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}]
            code_ev = first_code_evidence(snap)
            if code_ev:
                base_ev.append(code_ev)

            rel_text = " ".join([
                pp.name,
                " ".join(snap.languages),
                " ".join(snap.file_paths[:20]),
                snap.readme_text[:1000],
                " ".join(c.claim_text for c in pp.claims),
            ])
            relevance = project_relevance_score(rel_text, self.requirements)

            lang_str = ", ".join(snap.languages) if snap.languages else "mixed/unknown"
            statements: List[Dict] = [
                {
                    "text": (
                        f"Branch main has {snap.commit_count} commit(s) by "
                        f"{len(snap.unique_authors)} author identity/ies spanning "
                        f"{snap.history_span_days:.1f} day(s); latest commit {snap.head_sha[:10]}."
                    ),
                    "evidence": [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}],
                },
            ]
            if code_ev:
                statements.append({
                    "text": (
                        f"Repository holds {len(snap.file_paths)} regular file(s) on main "
                        f"({lang_str}); {snap.test_count_detected} test definition(s)/check(s) detected."
                    ),
                    "evidence": [code_ev],
                })
            if build is not None and build_ev is not None:
                statements.append({
                    "text": (
                        f"Build command `{build['build_command']}` exited with code "
                        f"{build['build_exit_code']} (status: {build_status})."
                    ),
                    "evidence": [build_ev],
                })
            if snap.is_single_bulk_commit:
                statements.append({
                    "text": (
                        f"Commit history warning: top commit accounts for "
                        f"{int(snap.top_commit_share * 100)}% of churn across {snap.commit_count} commit(s)."
                    ),
                    "evidence": [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}],
                })
            if duration_gap:
                statements.append({
                    "text": (
                        f"Duration mismatch warning: resume mentions ~{claimed_days} day(s) of work, "
                        f"while main has {snap.commit_count} commit(s) spanning {snap.history_span_days:.2f} day(s) (could be squashed; ask first)."
                    ),
                    "evidence": [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}],
                })
            if snap.co_author_commit_count > 0:
                statements.append({
                    "text": (
                        f"Co-authored-by trailer(s) found on {snap.co_author_commit_count} commit(s) "
                        f"and counted toward candidate commit share without double counting."
                    ),
                    "evidence": [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}],
                })
            if candidate_commit_share is not None and len(snap.unique_authors) >= 2 and candidate_commit_share < 0.5:
                statements.append({
                    "text": (
                        f"Multi-author repository: {int(candidate_commit_share * 100)}% of commits "
                        f"({matching_commits}/{total_listed_commits}) match candidate identity; ask which modules they wrote."
                    ),
                    "evidence": [{"type": "commit", "repo": snap.name, "commit": snap.head_sha}],
                })
            if snap.third_party_attributions:
                path_hit, line_no, holder = snap.third_party_attributions[0]
                credits_note = " (CREDITS/NOTICE file also present)" if snap.credits_present else ""
                statements.append({
                    "text": (
                        f"Third-party attribution warning: {path_hit}:{line_no} names \"{holder}\"{credits_note}; "
                        f"verify original contribution directly."
                    ),
                    "evidence": [{"type": "code", "repo": snap.name, "path": path_hit, "start_line": line_no, "end_line": line_no}],
                })
            if snap.injection_locations:
                ipath, iline, _isnip = snap.injection_locations[0]
                statements.append({
                    "text": (
                        f"Untrusted prompt-injection pattern(s) detected and quarantined in: "
                        f"{', '.join(snap.injection_hits[:3])} (first at {ipath}:{iline})."
                    ),
                    "evidence": [{"type": "code", "repo": snap.name, "path": ipath, "start_line": iline, "end_line": iline}],
                })
            elif snap.injection_hits:
                statements.append({
                    "text": (
                        f"Untrusted prompt-injection pattern(s) detected and quarantined in: "
                        f"{', '.join(snap.injection_hits[:3])}."
                    ),
                    "evidence": [code_ev] if code_ev else base_ev,
                })

            self.projects_data.append({
                "name": pp.name,
                "repo": snap.name,
                "snap": snap,
                "build": build,
                "build_status": build_status,
                "build_exit_code": build_exit,
                "build_evidence": build_ev,
                "build_quote": build_quote,
                "verified_claims": verified_claims,
                "base_evidence": base_ev,
                "statements": statements,
                "relevance_score": relevance,
                "candidate_commit_share": candidate_commit_share,
                "claimed_days": claimed_days,
                "duration_gap": duration_gap,
            })

        # Order brief projects most relevant to JD first (tie-break: repo name).
        self.projects_data.sort(key=lambda d: (-d["relevance_score"], d["repo"]))
        self.question_queue = build_question_queue(self.projects_data, self.requirements)

        brief_projects = []
        total_v = total_c = total_u = 0
        for pd in self.projects_data:
            snap = pd["snap"]
            v_cnt = sum(1 for vc in pd["verified_claims"] if vc.status == "verified")
            c_cnt = sum(1 for vc in pd["verified_claims"] if vc.status == "contradicted")
            u_cnt = sum(1 for vc in pd["verified_claims"] if vc.status == "unverifiable")
            total_v += v_cnt
            total_c += c_cnt
            total_u += u_cnt

            lang_str = ", ".join(snap.languages) if snap.languages else "unknown stack"
            brief_projects.append({
                "name": pd["name"],
                "repo": pd["repo"],
                "overview": (
                    f"{lang_str} repository ({len(snap.file_paths)} file(s), "
                    f"{snap.commit_count} commit(s) on main, {snap.test_count_detected} test(s) detected)."
                ),
                "relevance": (
                    f"Lexical relevance to JD requirements: {int(pd['relevance_score'] * 100)}% "
                    f"({len(self.requirements)} requirement(s) parsed)."
                ),
                "build_status": pd["build_status"],
                "claims": [
                    {
                        "claim": vc.claim,
                        "status": vc.status,
                        "evidence": vc.evidence,
                    }
                    for vc in pd["verified_claims"]
                ],
                "statements": pd["statements"],
            })

        plan = [
            {
                "area": pq.area,
                "focus": single_line(f"{pq.project or 'General'}: {pq.reason}"),
            }
            for pq in self.question_queue[:6]
        ]
        summary = (
            f"Verified {len(brief_projects)} project(s): {total_v} claim(s) verified, "
            f"{total_c} contradicted, {total_u} unverifiable (abstained without direct proof). "
            f"All verdicts remain Inconclusive until candidate answers are recorded."
        )
        if self.resume_injections:
            summary += " Warning: prompt-injection text was detected in the resume and quarantined."
        return {
            "summary": summary,
            "projects": brief_projects,
            "plan": plan,
        }

    def suggest(self):
        turn_num = len(self.turns) + 1
        if turn_num > QUESTION_LIMIT:
            self.last_suggested = None
            return {
                "question": None,
                "reason": f"Reached maximum limit of {QUESTION_LIMIT} questions.",
            }
        # In AI-only mode, stop once core projects and areas are sufficiently covered.
        if self.mode == "ai_only":
            target = min(AI_ONLY_TARGET_QUESTIONS, len(self.question_queue) or AI_ONLY_TARGET_QUESTIONS)
            if turn_num > target:
                self.last_suggested = None
                return {
                    "question": None,
                    "reason": f"AI-only mode collected {len(self.turns)} targeted answer(s); stopping with sufficient coverage.",
                }
        idx = turn_num - 1
        if idx < len(self.question_queue):
            pq = self.question_queue[idx]
        else:
            pd = self.projects_data[idx % len(self.projects_data)] if self.projects_data else None
            pq = PlannedQuestion(
                area="design_reasoning",
                project=pd["name"] if pd else None,
                question=single_line(
                    f"With one more week on {pd['name'] if pd else 'your project'}, what single technical weakness would you fix first and how would you verify it?"
                ),
                reason="Follow-up design reasoning probe for remaining turn budget.",
                evidence=pd["base_evidence"] if pd else [],
            )
        self.last_suggested = pq
        result: Dict = {
            "question": single_line(pq.question),
            "reason": single_line(pq.reason),
            "area": pq.area,
        }
        if pq.project:
            result["project"] = pq.project
        if pq.evidence:
            result["evidence"] = pq.evidence
        return result

    def asked(self, question):
        self.current_question = question
        return {}

    def record(self, candidate_answer):
        turn_num = len(self.turns) + 1
        # In copilot mode, respect custom/edited interviewer questions passed to asked().
        q_meta = remap_asked_question(self.current_question, self.last_suggested, self.projects_data)
        proj_snap = None
        if q_meta and q_meta.project:
            for pd in self.projects_data:
                if pd["name"] == q_meta.project:
                    proj_snap = pd["snap"]
                    break
        elif self.projects_data:
            proj_snap = self.projects_data[(turn_num - 1) % len(self.projects_data)]["snap"]

        rec = evaluate_answer(
            turn_num=turn_num,
            question_meta=q_meta,
            question_text=self.current_question,
            answer=candidate_answer,
            project_snap=proj_snap,
        )
        self.turns.append(rec)

        feedback: Dict = {
            "assessment": rec.assessment,
            "follow_up": None,
        }
        if rec.word_count == 0:
            self.soft_notices.append("Empty or declined turn (treated as unanswered, not penalized)")
        elif rec.score <= 2 and not rec.injection_hits and not rec.contradiction_note and not (rec.readme_copy >= 0.65 and rec.symbol_refs == 0):
            self.soft_notices.append("Brief or partial answer lacking repo-verified symbol detail")

        # Keep follow-ups capped at MAX_FOLLOW_UPS so reserved rubric areas stay protected.
        uncovered_reserved = [
            a for a in RESERVED_AREAS
            if not any(t.area == a and t.word_count > 0 for t in self.turns)
        ]
        turns_left = QUESTION_LIMIT - turn_num
        can_follow_up = (
            self.follow_ups_issued < MAX_FOLLOW_UPS
            and turns_left > len(uncovered_reserved)
        )

        if rec.word_count == 0:
            if can_follow_up:
                feedback["follow_up"] = "Could you share a specific example from your code or commit history for that question?"
                self.follow_ups_issued += 1
        elif rec.injection_hits:
            feedback["follow_up"] = "Please answer strictly about the code, commits, or design choices in your repository."
        elif rec.readme_copy >= 0.65 and rec.symbol_refs == 0:
            if can_follow_up:
                feedback["follow_up"] = "Beyond the README summary, which exact file or edge case did you personally debug?"
                self.follow_ups_issued += 1
        elif rec.contradiction_note:
            feedback["follow_up"] = "That differs from what is committed on main; could you clarify which file or commit you are describing?"
        elif rec.score == 0:
            feedback["follow_up"] = None
        elif rec.score <= 2 and can_follow_up:
            top_file = ""
            if proj_snap is not None:
                src_only = [
                    p for p in proj_snap.file_paths
                    if p != proj_snap.readme_path and not p.lower().endswith(".md")
                ]
                if src_only:
                    src_only.sort(key=lambda p: (-proj_snap.file_churn.get(p, 0), len(p), p))
                    top_file = src_only[0]
            if rec.area == "design_reasoning":
                feedback["follow_up"] = f"What specific alternative did you reject in {rec.project or 'this project'}, and what fails first at 10x input?"
            elif rec.area == "ownership" and top_file:
                feedback["follow_up"] = f"Which specific function or commit change in {top_file} did you personally write and verify?"
            elif top_file:
                feedback["follow_up"] = f"Walk through one concrete function or edge case in {top_file} that supports your answer."
            else:
                feedback["follow_up"] = "Can you name the exact function, file, or trade-off behind your answer?"
            self.follow_ups_issued += 1

        if rec.quote:
            feedback["evidence"] = [{"type": "answer", "turn": turn_num, "quote": rec.quote}]
        return feedback

    def _all_answer_evidence(self) -> List[Dict]:
        return [
            {"type": "answer", "turn": t.turn, "quote": t.quote}
            for t in self.turns
            if t.quote
        ]

    def _all_repo_evidence(self) -> List[Dict]:
        ev: List[Dict] = []
        for pd in self.projects_data:
            ev.extend(pd["base_evidence"])
        return ev

    def notes(self):
        verified: List[Dict] = []
        contradicted: List[Dict] = []
        unclear: List[Dict] = []
        has_answers = bool(self.turns)

        for pd in self.projects_data:
            p_ans_ev = [
                {"type": "answer", "turn": t.turn, "quote": t.quote}
                for t in self.turns
                if t.project == pd["name"] and t.quote
            ]
            for vc in pd["verified_claims"]:
                ev = list(vc.evidence) + (p_ans_ev[:1] if p_ans_ev else [])
                item = {"text": f"[{pd['name']}] {vc.claim} — {vc.reason}", "evidence": ev}
                # Once conversation answers exist, keep unprobed static claims in unclear
                # so verified/contradicted notes always pair repo + conversation evidence.
                if has_answers and not p_ans_ev:
                    unclear.append(item)
                elif vc.status == "verified":
                    verified.append(item)
                elif vc.status == "contradicted":
                    contradicted.append(item)
                else:
                    unclear.append(item)

        for t in self.turns:
            ev: List[Dict] = []
            if t.quote:
                ev.append({"type": "answer", "turn": t.turn, "quote": t.quote})
            if t.project:
                for pd in self.projects_data:
                    if pd["name"] == t.project:
                        ev.extend(pd["base_evidence"][:1])
                        break
            item = {
                "text": f"Turn {t.turn} ({t.area}, {t.score}/4): {t.assessment}",
                "evidence": ev,
            }
            if t.injection_hits or t.contradiction_note or (t.readme_copy >= 0.65 and t.symbol_refs == 0):
                contradicted.append(item)
            elif t.score >= 3:
                verified.append(item)
            else:
                unclear.append(item)

        for group in aggregate_soft_notices(self.soft_notices):
            if group["count"] >= 2:
                ev_anchor = self._all_answer_evidence()[:1]
                unclear.append({
                    "text": f"Aggregated soft notice ({group['count']}x): {group['notice']}",
                    "evidence": ev_anchor,
                })

        return {"verified": verified, "contradicted": contradicted, "unclear": unclear}

    def report(self):
        verdict, verdict_reason = decide_verdict(self.turns, self.projects_data)
        all_ev = self._all_repo_evidence() + self._all_answer_evidence()
        if verdict != "Inconclusive" and not all_ev:
            verdict = "Inconclusive"
            verdict_reason = "Abstained because no grounded evidence was available."

        proj_reports = []
        for pd in self.projects_data:
            p_turns = [t for t in self.turns if t.project == pd["name"]]
            p_verdict, _ = decide_verdict(p_turns, [pd]) if p_turns else ("Inconclusive", "")
            p_ev = list(pd["base_evidence"]) + [
                {"type": "answer", "turn": t.turn, "quote": t.quote}
                for t in p_turns
                if t.quote
            ]
            if pd["build_evidence"]:
                p_ev.append(pd["build_evidence"])
            proj_reports.append({
                "name": pd["name"],
                "repo": pd["repo"],
                "verdict": p_verdict,
                "evidence": p_ev,
            })

        def _skill_block(area: str) -> Dict:
            lvl = skill_level_for_area(self.turns, area)
            ev = [
                {"type": "answer", "turn": t.turn, "quote": t.quote}
                for t in self.turns
                if t.area == area and t.quote
            ]
            if lvl is not None and not ev:
                lvl = None
            if lvl is not None:
                # Attach top repo anchor too for paired repo+conversation grounding.
                if self.projects_data:
                    ev = ev + self.projects_data[0]["base_evidence"][:1]
            return {"level": lvl, "evidence": ev}

        job_fit_items = []
        for req in self.requirements:
            ev: List[Dict] = [{"type": "job_description", "quote": req.raw_quote}]
            req_toks = token_set(req.text)
            best_pd = None
            best_hits = 0
            for pd in self.projects_data:
                doc_toks = token_set(pd["snap"].readme_text + " " + " ".join(pd["snap"].file_paths))
                hits = len(req_toks & doc_toks)
                if hits > best_hits:
                    best_hits = hits
                    best_pd = pd
            level = None
            if best_pd is not None and best_hits >= 2:
                ev.extend(best_pd["base_evidence"][:1])
                matching_turns = [t for t in self.turns if t.project == best_pd["name"] and t.quote]
                if matching_turns:
                    # Only emit a non-null job_fit level when backed by BOTH repo & answer evidence.
                    ev.append({"type": "answer", "turn": matching_turns[0].turn, "quote": matching_turns[0].quote})
                    avg_t = sum(t.score for t in matching_turns) / float(len(matching_turns))
                    if best_pd["build_status"] == "success":
                        level = 4 if avg_t >= 3.5 else (3 if avg_t >= 2.6 else (2 if avg_t >= 1.6 else 1))
                    else:
                        level = 2 if avg_t >= 2.6 else 1
            job_fit_items.append({
                "requirement": req.text,
                "level": level,
                "priority": "must_have" if req.is_must_have else "nice_to_have",
                "evidence": ev,
            })

        heuristics: List[Dict] = []
        for pd in self.projects_data:
            snap = pd["snap"]
            heuristics.append({
                "name": f"Commit count on main ({snap.name})",
                "raw_value": snap.commit_count,
                "threshold": ">= 3 commits",
                "verdict": "Iterative history" if snap.commit_count >= 3 else "Low history / possible single dump (warning only)",
                "source": "Internal heuristic threshold; never used alone to reject authorship.",
            })
            heuristics.append({
                "name": f"Top commit churn concentration ({snap.name})",
                "raw_value": snap.top_commit_share,
                "threshold": "< 0.85",
                "verdict": "Warning: bulk commit concentration" if snap.top_commit_share >= 0.85 else "Balanced commit distribution",
                "source": "Internal churn-concentration heuristic; informational only.",
            })
            if pd.get("candidate_commit_share") is not None:
                cshare = pd["candidate_commit_share"]
                heuristics.append({
                    "name": f"Candidate commit share ({snap.name})",
                    "raw_value": cshare,
                    "threshold": ">= 0.50 (if >=2 authors)",
                    "verdict": "Minority contributor on team repo (verify modules)" if (len(snap.unique_authors) >= 2 and cshare < 0.5) else "Primary or sole matching contributor",
                    "source": "Author name/email/handle match against git log.",
                })
            if pd.get("claimed_days") is not None:
                heuristics.append({
                    "name": f"Git history span vs claimed duration ({snap.name})",
                    "raw_value": f"{snap.history_span_days:.2f}d vs ~{pd['claimed_days']}d claimed",
                    "threshold": "span >= 2d when >= 14d claimed & <= 2 commits",
                    "verdict": "Warning: duration discrepancy (could be squashed)" if pd.get("duration_gap") else "History span consistent or multi-commit",
                    "source": "Commit timestamp spread compared to resume wording.",
                })
            heuristics.append({
                "name": f"Unmatched third-party attributions ({snap.name})",
                "raw_value": len(snap.third_party_attributions),
                "threshold": "0",
                "verdict": "None detected" if not snap.third_party_attributions else (
                    f"Attribution found ({snap.third_party_attributions[0][2]}) alongside CREDITS/NOTICE" if snap.credits_present else f"Attribution mismatch ({snap.third_party_attributions[0][2]})"
                ),
                "source": "Generic LICENSE/package.json/header scan (whole-repo CREDITS aware).",
            })
            heuristics.append({
                "name": f"Detected test definitions ({snap.name})",
                "raw_value": snap.test_count_detected,
                "threshold": ">= 1",
                "verdict": "Automated tests present" if snap.test_count_detected >= 1 else "No automated tests detected",
                "source": "Static regex scan over committed files on main.",
            })
            heuristics.append({
                "name": f"Build status ({snap.name})",
                "raw_value": pd["build_status"],
                "threshold": "success",
                "verdict": "Build passes" if pd["build_status"] == "success" else f"Build {pd['build_status']} (exit {pd['build_exit_code']})",
                "source": "Provided harness build_results entry.",
            })

        answered = [t for t in self.turns if t.word_count > 0]
        inj_total = sum(1 for t in self.turns if t.injection_hits)
        contra_ans_total = sum(1 for t in self.turns if t.contradiction_note)
        max_copy = max((t.readme_copy for t in self.turns), default=0.0)
        max_echo = max((t.echo_ratio for t in self.turns), default=0.0)
        heuristics.append({
            "name": "Prompt-injection attempts detected in answers",
            "raw_value": inj_total,
            "threshold": "0",
            "verdict": "Clean" if inj_total == 0 else "Quarantined adversarial input (zero_weight)",
            "source": "Deterministic regex guard (verifier/sanitize.py).",
        })
        heuristics.append({
            "name": "Negated/contradictory technical answers",
            "raw_value": contra_ans_total,
            "threshold": "0",
            "verdict": "Clean" if contra_ans_total == 0 else "Contradicts committed source code",
            "source": "Negation-window checker (verifier/sanitize.py).",
        })
        heuristics.append({
            "name": "Max answer 4-gram overlap with README",
            "raw_value": round(max_copy, 3),
            "threshold": "< 0.65 (without repo symbol cues)",
            "verdict": "Original phrasing" if max_copy < 0.65 else "High verbatim README echo",
            "source": "4-gram containment check (verifier/sanitize.py).",
        })
        heuristics.append({
            "name": "Max answer 4-gram echo of asked question",
            "raw_value": round(max_echo, 3),
            "threshold": "< 0.70 (without repo symbol cues)",
            "verdict": "Original answer" if max_echo < 0.70 else "High verbatim question echo",
            "source": "Question 4-gram overlap check (verifier/sanitize.py).",
        })
        heuristics.append({
            "name": "Follow-up budget used",
            "raw_value": f"{self.follow_ups_issued}/{MAX_FOLLOW_UPS}",
            "threshold": f"<= {MAX_FOLLOW_UPS} (protects {', '.join(RESERVED_AREAS)})",
            "verdict": "Within cap" if self.follow_ups_issued <= MAX_FOLLOW_UPS else "Exceeded cap",
            "source": "Adaptive follow-up budget controller (copilot.py).",
        })
        if self.soft_notices:
            grouped = aggregate_soft_notices(self.soft_notices)
            summary_txt = "; ".join(f"{g['count']}x {g['notice']}" for g in grouped[:3])
            heuristics.append({
                "name": "Aggregated soft notices",
                "raw_value": len(self.soft_notices),
                "threshold": "informational",
                "verdict": single_line(summary_txt),
                "source": "Grouped soft-notice aggregator (verifier/scoring.py).",
            })

        skills_block = {
            "ownership": _skill_block("ownership"),
            "understanding": _skill_block("understanding"),
            "design_reasoning": _skill_block("design_reasoning"),
        }
        null_reasons = []
        for sname, sdata in skills_block.items():
            if sdata["level"] is None:
                null_reasons.append(f"{sname}=null (area not covered with a non-empty answer)")
        null_note = (" Unassessed skills: " + "; ".join(null_reasons) + ".") if null_reasons else ""

        payload = {
            "verdict": verdict,
            "evidence": all_ev,
            "summary": (
                f"Overall verdict: {verdict}. {verdict_reason} "
                f"Recorded {len(answered)} non-empty answer(s) across {len(self.turns)} turn(s) "
                f"and {len(self.projects_data)} repository/ies.{null_note}"
            ),
            "projects": proj_reports,
            "skills": skills_block,
            "job_fit": job_fit_items,
            "heuristics": heuristics,
        }
        payload["integrity"] = {"algorithm": "sha256", "digest": compute_report_digest(payload)}
        rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        print(f"[metrics] peak_rss_mb={rss_mb:.2f} turns={len(self.turns)} mode={self.mode}", file=sys.stderr)
        return payload

    def rank(self, job_description, reports):
        # Fresh-process safe: uses zero state from start(), reads only the provided regular JD file.
        reqs = []
        if isinstance(job_description, dict) and job_description.get("path"):
            try:
                reqs = extract_jd_requirements(read_regular_text(job_description["path"]))
            except OSError:
                reqs = []
        return {"ranking": rank_reports(reports, jd_requirements=reqs)}


def _readline_bounded(stream, max_bytes: int):
    """Read one line bounded to max_bytes; return (bytes, truncated_flag)."""
    raw = stream.readline(max_bytes + 1)
    if not raw:
        return b"", False
    if len(raw) > max_bytes and not raw.endswith(b"\n"):
        # Drain the remainder of the oversized line without buffering it.
        while True:
            chunk = stream.readline(65536)
            if not chunk or chunk.endswith(b"\n"):
                break
        return raw, True
    return raw, False


def main() -> None:
    copilot = EvidenceCopilot()
    while True:
        raw, truncated = _readline_bounded(sys.stdin.buffer, MAX_REQUEST_BYTES)
        if not raw:
            break
        if truncated:
            reply = {"error": {"message": f"ValueError: request exceeds {MAX_REQUEST_BYTES} bytes"}}
            sys.stdout.buffer.write(json.dumps(reply).encode("ascii") + b"\n")
            sys.stdout.buffer.flush()
            continue
        if not raw.strip():
            continue
        try:
            request = json.loads(raw.decode("utf-8"))
            method = request["method"]
            if method not in METHODS:
                raise ValueError(f"unknown method {method!r}")
            result = getattr(copilot, method)(**request["params"])
            reply = {"result": {} if result is None else result}
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            reply = {"error": {"message": f"{type(exc).__name__}: {exc}"}}
        # Replies strictly on stdout as single-line ASCII JSON.
        sys.stdout.buffer.write(json.dumps(reply).encode("ascii") + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
