#!/usr/bin/env python3
"""Generate a self-contained, zero-CDN offline HTML report viewer (outside Docker).

Accepts a Track 3 report JSON (or optional eval/sourcing JSON) and embeds it
safely inside a single HTML file with interactive JSON file drop/load support.
"""

import argparse
import html
import json
import sys
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from verifier.scoring import verify_report_digest  # noqa: E402


def _safe_json_for_script(obj: object) -> str:
    """Escape </script> and line separators so untrusted JSON cannot break out of <script>."""
    return (
        json.dumps(obj, ensure_ascii=True)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def build_html(
    report: Dict,
    title: str = "Asysment Track 3 — Evidence Report Viewer",
    eval_summary: Optional[Dict] = None,
    sourcing_summary: Optional[Dict] = None,
) -> str:
    digest_valid = verify_report_digest(report)
    embedded = {
        "report": report,
        "digest_valid": digest_valid,
        "eval": eval_summary,
        "sourcing": sourcing_summary,
    }
    safe_title = html.escape(title, quote=True)
    safe_data = _safe_json_for_script(embedded)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title>
<style>
  :root {{
    --bg: #0f172a; --panel: #111c34; --card: #16233f; --border: #243558;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    --ok: #22c55e; --warn: #f59e0b; --bad: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }}
  .wrap {{ max-width: 1120px; margin: 0 auto; padding: 24px 20px 60px; }}
  header {{ display: flex; flex-wrap: wrap; gap: 16px; align-items: center; justify-content: space-between; margin-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 1.35rem; letter-spacing: -0.01em; }}
  .sub {{ color: var(--muted); font-size: 0.88rem; margin-top: 4px; }}
  .badge {{ display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px; border-radius: 999px; font-weight: 600; font-size: 0.82rem; border: 1px solid var(--border); }}
  .badge.Author {{ background: rgba(34,197,94,.14); color: #86efac; border-color: rgba(34,197,94,.35); }}
  .badge.Inconclusive {{ background: rgba(245,158,11,.14); color: #fcd34d; border-color: rgba(245,158,11,.35); }}
  .badge.NotAuthor {{ background: rgba(239,68,68,.14); color: #fca5a5; border-color: rgba(239,68,68,.35); }}
  .badge.digest-ok {{ background: rgba(56,189,248,.12); color: #7dd3fc; border-color: rgba(56,189,248,.35); }}
  .badge.digest-bad {{ background: rgba(239,68,68,.18); color: #fca5a5; border-color: rgba(239,68,68,.4); }}
  .drop {{ border: 1px dashed var(--border); border-radius: 10px; padding: 10px 14px; background: var(--panel); color: var(--muted); font-size: 0.84rem; display: flex; gap: 10px; align-items: center; }}
  .drop input {{ color: var(--text); font-size: 0.8rem; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 16px 0 22px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }}
  .kpi .label {{ font-size: 0.76rem; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); }}
  .kpi .value {{ font-size: 1.4rem; font-weight: 700; margin-top: 4px; }}
  section {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 16px; }}
  section h2 {{ margin: 0 0 12px; font-size: 1rem; color: #f8fafc; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.86rem; }}
  th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 0.76rem; text-transform: uppercase; letter-spacing: .04em; }}
  code {{ background: rgba(148,163,184,.12); padding: 1px 5px; border-radius: 5px; font-size: 0.82em; }}
  .pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; }}
  .pill.must {{ background: rgba(56,189,248,.16); color: #7dd3fc; }}
  .pill.nice {{ background: rgba(148,163,184,.16); color: #cbd5e1; }}
  .muted {{ color: var(--muted); }}
  .note {{ font-size: 0.82rem; color: var(--muted); margin-top: 8px; }}
  .bar {{ height: 8px; background: #1e293b; border-radius: 999px; overflow: hidden; margin-top: 6px; }}
  .bar > div {{ height: 100%; background: var(--accent); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{safe_title}</h1>
      <div class="sub">Offline single-file viewer &middot; zero external scripts &middot; XSS-escaped DOM rendering</div>
    </div>
    <div style="display:flex; gap:8px; flex-wrap:wrap;" id="badges"></div>
  </header>

  <div class="drop">
    <span>Load another Track 3 <code>report.json</code>:</span>
    <input type="file" id="fileInput" accept=".json,application/json">
  </div>

  <div class="grid" id="kpis"></div>
  <section><h2>Verdict Summary</h2><p id="summaryText" style="margin:0;"></p></section>
  <section><h2>Projects &amp; Evidence</h2><div id="projectsBox"></div></section>
  <section><h2>Skill Levels (L2-gated)</h2><div id="skillsBox"></div></section>
  <section><h2>Job Fit (Must-have 2&times;, Nice-to-have 1&times;)</h2><div id="jobFitBox"></div></section>
  <section><h2>Heuristics &amp; Safety Checks</h2><div id="heuristicsBox"></div></section>
  <section id="evalSection" style="display:none;"><h2>Natural &amp; Adversarial Eval Suite</h2><div id="evalBox"></div></section>
  <section id="sourcingSection" style="display:none;"><h2>Isolated Bonus Sourcing Preview</h2><div id="sourcingBox"></div></section>
</div>

<script>
const BOOT = {safe_data};

function el(tag, attrs, children) {{
  const node = document.createElement(tag);
  if (attrs) {{
    for (const [k, v] of Object.entries(attrs)) {{
      if (k === "className") node.className = v;
      else node.setAttribute(k, v);
    }}
  }}
  for (const child of (children || [])) {{
    if (child === null || child === undefined) continue;
    node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }}
  return node;
}}

function clearAndAppend(id, child) {{
  const host = document.getElementById(id);
  host.innerHTML = "";
  host.appendChild(child);
}}

function verdictClass(v) {{
  if (v === "Author") return "Author";
  if (v === "Not Author") return "NotAuthor";
  return "Inconclusive";
}}

function renderEvidenceTags(evList) {{
  const wrap = el("div");
  for (const ev of (evList || []).slice(0, 6)) {{
    let label = ev.type || "evidence";
    if (ev.type === "code") label = `${{ev.repo}}:${{ev.path}}:${{ev.start_line}}-${{ev.end_line}}`;
    else if (ev.type === "commit") label = `${{ev.repo}}@${{String(ev.commit || "").slice(0, 8)}}`;
    else if (ev.type === "build") label = `${{ev.repo}}:build`;
    else if (ev.type === "answer") label = `turn #${{ev.turn}}`;
    wrap.appendChild(el("code", {{ style: "margin-right:4px; display:inline-block; margin-bottom:2px;" }}, [label]));
  }}
  return wrap;
}}

function render(state) {{
  const rep = state.report || {{}};
  const v = rep.verdict || "Inconclusive";
  const badges = document.getElementById("badges");
  badges.innerHTML = "";
  badges.appendChild(el("span", {{ className: "badge " + verdictClass(v) }}, ["Verdict: " + v]));
  const dig = rep.integrity && rep.integrity.digest ? String(rep.integrity.digest).slice(0, 12) + "..." : "none";
  badges.appendChild(el("span", {{ className: "badge " + (state.digest_valid ? "digest-ok" : "digest-bad") }}, [
    state.digest_valid ? `SHA-256 valid (${{dig}})` : "Digest unverified / modified"
  ]));

  const projs = rep.projects || [];
  const skills = rep.skills || {{}};
  const jf = rep.job_fit || [];
  const heu = rep.heuristics || [];
  const evCount = (rep.evidence || []).length;

  const kpis = document.getElementById("kpis");
  kpis.innerHTML = "";
  const cards = [
    ["Overall Verdict", v],
    ["Projects Checked", String(projs.length)],
    ["Evidence Citations", String(evCount)],
    ["Heuristics Logged", String(heu.length)],
  ];
  for (const [label, val] of cards) {{
    kpis.appendChild(el("div", {{ className: "kpi" }}, [
      el("div", {{ className: "label" }}, [label]),
      el("div", {{ className: "value" }}, [val]),
    ]));
  }}

  document.getElementById("summaryText").textContent = rep.summary || "No summary provided.";

  // Projects table
  const pTbl = el("table");
  pTbl.appendChild(el("thead", null, [el("tr", null, [
    el("th", null, ["Project"]), el("th", null, ["Repo"]), el("th", null, ["Verdict"]), el("th", null, ["Evidence"])
  ])]));
  const pBody = el("tbody");
  for (const p of projs) {{
    pBody.appendChild(el("tr", null, [
      el("td", null, [p.name || "-"]),
      el("td", null, [el("code", null, [p.repo || "-"])]),
      el("td", null, [el("span", {{ className: "badge " + verdictClass(p.verdict) }}, [p.verdict || "Inconclusive"])]),
      el("td", null, [renderEvidenceTags(p.evidence)]),
    ]));
  }}
  pTbl.appendChild(pBody);
  clearAndAppend("projectsBox", pTbl);

  // Skills
  const sGrid = el("div", {{ className: "grid", style: "margin:0;" }});
  for (const key of ["ownership", "understanding", "design_reasoning"]) {{
    const s = skills[key] || {{}};
    const lvl = s.level;
    const pct = typeof lvl === "number" ? (lvl / 4) * 100 : 0;
    sGrid.appendChild(el("div", {{ className: "kpi" }}, [
      el("div", {{ className: "label" }}, [key.replace("_", " ")]),
      el("div", {{ className: "value" }}, [lvl === null || lvl === undefined ? "null (unassessed)" : `${{lvl}} / 4`]),
      el("div", {{ className: "bar" }}, [el("div", {{ style: `width:${{pct}}%;` }})]),
    ]));
  }}
  clearAndAppend("skillsBox", sGrid);

  // Job fit
  const jTbl = el("table");
  jTbl.appendChild(el("thead", null, [el("tr", null, [
    el("th", null, ["Requirement"]), el("th", null, ["Priority"]), el("th", null, ["Level"]), el("th", null, ["Evidence"])
  ])]));
  const jBody = el("tbody");
  for (const item of jf) {{
    const prio = item.priority === "must_have" ? "must" : "nice";
    jBody.appendChild(el("tr", null, [
      el("td", null, [item.requirement || "-"]),
      el("td", null, [el("span", {{ className: "pill " + prio }}, [item.priority || "must_have"])]),
      el("td", null, [item.level === null || item.level === undefined ? "null" : `${{item.level}}/4`]),
      el("td", null, [renderEvidenceTags(item.evidence)]),
    ]));
  }}
  jTbl.appendChild(jBody);
  clearAndAppend("jobFitBox", jTbl);

  // Heuristics
  const hTbl = el("table");
  hTbl.appendChild(el("thead", null, [el("tr", null, [
    el("th", null, ["Check"]), el("th", null, ["Value"]), el("th", null, ["Threshold"]), el("th", null, ["Status"])
  ])]));
  const hBody = el("tbody");
  for (const h of heu) {{
    hBody.appendChild(el("tr", null, [
      el("td", null, [h.name || "-"]),
      el("td", null, [el("code", null, [String(h.raw_value)])]),
      el("td", {{ className: "muted" }}, [String(h.threshold || "")]),
      el("td", null, [String(h.verdict || "")]),
    ]));
  }}
  hTbl.appendChild(hBody);
  clearAndAppend("heuristicsBox", hTbl);

  // Optional eval summary
  if (state.eval) {{
    document.getElementById("evalSection").style.display = "block";
    const ev = state.eval;
    const eg = el("div", {{ className: "grid", style: "margin:0 0 8px;" }}, [
      el("div", {{ className: "kpi" }}, [el("div", {{ className: "label" }}, ["Eval Pass Rate"]), el("div", {{ className: "value" }}, [`${{ev.passed_cases}}/${{ev.total_cases}}`])]),
      el("div", {{ className: "kpi" }}, [el("div", {{ className: "label" }}, ["False Accepts"]), el("div", {{ className: "value" }}, [String(ev.false_accepts)])]),
      el("div", {{ className: "kpi" }}, [el("div", {{ className: "label" }}, ["False Rejects"]), el("div", {{ className: "value" }}, [String(ev.false_rejects)])]),
      el("div", {{ className: "kpi" }}, [el("div", {{ className: "label" }}, ["Injection Recall"]), el("div", {{ className: "value" }}, [`${{Math.round((ev.injection_recall || 0) * 100)}}%`])]),
    ]);
    clearAndAppend("evalBox", eg);
  }}

  // Optional sourcing summary
  if (state.sourcing && Array.isArray(state.sourcing.candidates)) {{
    document.getElementById("sourcingSection").style.display = "block";
    const st = el("table");
    st.appendChild(el("thead", null, [el("tr", null, [
      el("th", null, ["Candidate"]), el("th", null, ["Score"]), el("th", null, ["Explanation"])
    ])]));
    const sb = el("tbody");
    for (const c of state.sourcing.candidates) {{
      sb.appendChild(el("tr", null, [
        el("td", null, [el("code", null, [c.candidate || "-"])]),
        el("td", null, [`${{c.score_pct}}%`]),
        el("td", null, [c.explanation || ""]),
      ]));
    }}
    st.appendChild(sb);
    clearAndAppend("sourcingBox", st);
  }}
}}

document.getElementById("fileInput").addEventListener("change", (evt) => {{
  const file = evt.target.files && evt.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {{
    try {{
      const parsed = JSON.parse(String(reader.result));
      render({{ report: parsed, digest_valid: false, eval: BOOT.eval, sourcing: BOOT.sourcing }});
    }} catch (err) {{
      alert("Invalid JSON file: " + err.message);
    }}
  }};
  reader.readAsText(file);
}});

render(BOOT);
</script>
</body>
</html>
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Generate standalone offline HTML report viewer")
    ap.add_argument("--report", required=True, help="Path to Track 3 report JSON")
    ap.add_argument("--eval", dest="eval_path", help="Optional path to eval/results.json")
    ap.add_argument("--sourcing", dest="sourcing_path", help="Optional path to bonus_sourcing JSON output")
    ap.add_argument("--title", default="Asysment Track 3 — Evidence Report Viewer")
    ap.add_argument("--out", required=True, help="Output HTML file path")
    args = ap.parse_args(argv)

    rep = json.loads(Path(args.report).read_text(encoding="utf-8"))
    ev = json.loads(Path(args.eval_path).read_text(encoding="utf-8")) if args.eval_path else None
    src = json.loads(Path(args.sourcing_path).read_text(encoding="utf-8")) if args.sourcing_path else None
    out_html = build_html(rep, title=args.title, eval_summary=ev, sourcing_summary=src)
    Path(args.out).write_text(out_html, encoding="utf-8")
    print(f"Wrote {args.out} ({len(out_html)} bytes, digest_valid={verify_report_digest(rep)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
