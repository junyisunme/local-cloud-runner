"""Human-readable plan and execution reports (no external dependencies)."""

from __future__ import annotations

from .timeutil import seconds_text


def _usage_text(usage: dict | None) -> str:
    if usage is None:
        return "unknown"
    def one(value):
        return "unknown" if value is None else f"{value:,.0f}"
    return f"in {one(usage.get('new_input'))} / out {one(usage.get('output'))} / cache {one(usage.get('cache_read'))}"


def _mode_line(mode: dict) -> str:
    est = mode["estimated"]
    return (
        f"wall≈{seconds_text(est['wall_seconds'])}, cloud calls {est['cloud_calls']}, "
        f"proxy {est['quota_proxy'] if est['quota_proxy'] is not None else 'unknown'}, "
        f"cash {est['cash_amount']}"
    )


def render_plan_console(bundle: dict) -> str:
    lines: list[str] = []
    batch = bundle["batch"]
    meta = bundle["meta"]
    lines.append(f"Batch: {batch['id']} — {batch['title']}")
    lines.append(f"Manifest: {batch['manifest']}")
    lines.append(f"Planning cloud calls: {meta['planning_cloud_calls']} (plan does not call paid models)")
    base = bundle["all_cloud_baseline"]
    lines.append(
        f"All-cloud baseline: wall≈{seconds_text(base['estimated']['wall_seconds'])}, "
        f"{_usage_text(base['estimated']['cloud_usage'])}, proxy={base['estimated']['quota_proxy']}"
    )
    if not base["feasible"]:
        lines.append(f"  baseline not deliverable: {'; '.join(base['reasons'])}")
    for name in ("economy", "fast", "balanced"):
        mode = bundle["modes"][name]
        lines.append("")
        lines.append(f"[{name}] {mode['objective']}")
        lines.append(f"  selection: {mode['label']}")
        lines.append(f"  estimate: {_mode_line(mode)}")
        delta = mode["vs_all_cloud"]
        lines.append(
            f"  vs all-cloud: wall {delta['wall_seconds_delta']:+.2f}s, "
            f"proxy {delta['quota_proxy_delta'] if delta['quota_proxy_delta'] is not None else 'unknown'}, "
            f"new_input {delta['new_input_delta'] if delta['new_input_delta'] is not None else 'unknown'}, "
            f"output {delta['output_delta'] if delta['output_delta'] is not None else 'unknown'}, "
            f"cache {delta['cache_read_delta'] if delta['cache_read_delta'] is not None else 'unknown'}"
        )
        for task in mode["tasks"]:
            lines.append(
                f"    - {task['task_id']}: {task['route']} {task['model']} "
                f"start≈{seconds_text(task['start'])} end≈{seconds_text(task['end'])} "
                f"(queue {seconds_text(task['queue_seconds'])}, q={task['quality']:.2f}"
                f"{', review' if task['requires_review'] else ''})"
            )
        lines.append("  evidence:")
        for note in mode["evidence_notes"]:
            lines.append(f"    - {note}")
        if mode.get("unverified_capabilities"):
            lines.append("  unverified / review: " + ", ".join(mode["unverified_capabilities"]))
        if mode.get("trial_available"):
            lines.append("  small unverified trial available:")
            for trial in mode["trial_available"]:
                lines.append(f"    - {trial['command']}")
        lines.append("  unknowns:")
        for note in mode["unknowns"]:
            lines.append(f"    - {note}")
    comp = bundle["comparisons"]
    lines.append("")
    if comp["all_three_same"]:
        lines.append(f"All three modes chose the same plan: {comp['selected_labels']['economy']}")
        lines.append("No difference was forced; candidate deltas remain in the JSON/Markdown plan.")
    else:
        lines.append("Mode selections:")
        for name, label in comp["selected_labels"].items():
            lines.append(f"  {name}: {label}")
        lines.append(f"Fastest estimate: {seconds_text(comp['fastest_wall_seconds'])}; "
                     f"balanced limit: {seconds_text(comp['balanced_limit_seconds'])}.")
    lines.append("")
    lines.append("Candidate plans (best first):")
    for c in bundle["candidates"]:
        state = "feasible" if c["feasible"] else "rejected: " + "; ".join(c["reasons"])
        lines.append(
            f"  - wall={seconds_text(c['wall_seconds'])}, proxy={c['quota_proxy']}, "
            f"cloud_calls={c['cloud_calls']}, q={c['quality_min']:.2f} — {c['label']} [{state}]"
        )
    return "\n".join(lines)


def render_plan_markdown(bundle: dict) -> str:
    batch = bundle["batch"]
    lines = [
        f"# Plan — {batch['id']}",
        "",
        batch["title"],
        "",
        f"- Manifest: `{batch['manifest']}`",
        f"- Planning paid calls: **{bundle['meta']['planning_cloud_calls']}**",
        f"- Cash amount: **unknown** (subscription account; no reliable unit price)",
        f"- Quota proxy weights: {bundle['meta']['quota_proxy_weights']} — a comparison index, not money",
        "",
        "## All-cloud baseline",
        "",
        f"Wall≈{seconds_text(bundle['all_cloud_baseline']['estimated']['wall_seconds'])}, "
        f"{_usage_text(bundle['all_cloud_baseline']['estimated']['cloud_usage'])}, "
        f"proxy={bundle['all_cloud_baseline']['estimated']['quota_proxy']}.",
        "",
    ]
    if not bundle["all_cloud_baseline"]["feasible"]:
        lines.append("**Baseline does not meet the quality gate:** " + "; ".join(bundle["all_cloud_baseline"]["reasons"]))
        lines.append("")
    for name in ("economy", "fast", "balanced"):
        mode = bundle["modes"][name]
        lines += [
            f"## {name}",
            "",
            f"**Objective:** {mode['objective']}",
            "",
            f"**Selection:** `{mode['label']}`  ",
            f"**Estimate:** wall≈{seconds_text(mode['estimated']['wall_seconds'])}, "
            f"cloud calls {mode['estimated']['cloud_calls']}, "
            f"{_usage_text(mode['estimated']['cloud_usage'])}, "
            f"proxy {mode['estimated']['quota_proxy']}, cash **unknown**.",
            "",
            "| Task | Route | Model | Start→end (est.) | Queue | Quality | Cloud usage | Evidence |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for task in mode["tasks"]:
            review = " (review)" if task["requires_review"] else ""
            lines.append(
                f"| {task['task_id']} | {task['route']} | {task['model']} | "
                f"{seconds_text(task['start'])}→{seconds_text(task['end'])} | "
                f"{seconds_text(task['queue_seconds'])} | {task['quality']:.2f}{review} | "
                f"{_usage_text(task['usage'])} | {task['evidence']} |"
            )
        delta = mode["vs_all_cloud"]
        lines += [
            "",
            f"Delta vs all-cloud: wall **{delta['wall_seconds_delta']:+.2f}s**, "
            f"new input **{delta['new_input_delta']}**, output **{delta['output_delta']}**, "
            f"cache read **{delta['cache_read_delta']}**, proxy **{delta['quota_proxy_delta']}**. "
            "Negative usage means less cloud quota; negative wall means faster.",
            "",
            "Unknowns:",
        ]
        lines += [f"- {u}" for u in mode["unknowns"]]
        if mode.get("unverified_capabilities"):
            lines.append("")
            lines.append("Unverified/review capabilities: " + ", ".join(mode["unverified_capabilities"]))
        if mode.get("trial_available"):
            lines.append("")
            lines.append("Small trial option:")
            lines += [f"- `{trial['command']}`" for trial in mode["trial_available"]]
        lines.append("")
    lines += ["## Candidate table", ""]
    lines.append("| Wall (est.) | Proxy | Cloud calls | Quality | Assignment | Status |")
    lines.append("|---|---|---|---|---|---|")
    for c in bundle["candidates"]:
        state = "feasible" if c["feasible"] else "rejected: " + "; ".join(c["reasons"])
        lines.append(
            f"| {seconds_text(c['wall_seconds'])} | {c['quota_proxy']} | {c['cloud_calls']} | "
            f"{c['quality_min']:.2f} | `{c['label']}` | {state} |"
        )
    lines.append("")
    if bundle["comparisons"]["all_three_same"]:
        lines.append("**All three modes selected the same assignment; no difference was forced.**")
        lines.append("")
    return "\n".join(lines)


def render_run_console(result: dict) -> str:
    totals = result["totals"]
    lines = [
        f"Run: {result['batch_id']} / mode={result['mode']}",
        f"Wall: {seconds_text(result['wall_seconds'])} | status: {totals['status_counts']} | exit={result['exit_code']}",
        f"Cloud calls: {totals['cloud_calls']} | cloud usage: {_usage_text(totals['cloud_usage'])} | cash: {totals['cash_amount']}",
        f"Overlap: max {seconds_text(totals['max_overlap_seconds'])} across {result['overlaps']['overlap_pairs']} pair(s)",
        f"Rework: {totals['rework']}",
        "",
        "Tasks:",
    ]
    for task in result["tasks"]:
        q = task.get("quality") or {}
        quality = q.get("accuracy")
        if quality is None and q.get("structural_pass") is True:
            quality = "structural pass; semantic unverified"
        if quality is None:
            quality = q.get("passed_checks", q.get("score", "unknown"))
        lines.append(
            f"  - {task['task_id']}: {task['status']} ({task['planned_route']}→{task['final_route']}) "
            f"wall={seconds_text(task['exec_seconds'])} queue={seconds_text(task['queue_seconds'])} "
            f"quality={quality} cloud_calls={task['cloud_calls']}"
        )
        if task.get("error"):
            lines.append(f"      error: {task['error']}")
    return "\n".join(lines)


def render_run_markdown(result: dict) -> str:
    totals = result["totals"]
    lines = [
        f"# Run — {result['batch_id']} / {result['mode']}",
        "",
        f"- Exit code: **{result['exit_code']}**",
        f"- Wall clock: **{seconds_text(result['wall_seconds'])}**",
        f"- Status counts: {totals['status_counts']}",
        f"- Cloud calls: **{totals['cloud_calls']}**",
        f"- Cloud usage: **{_usage_text(totals['cloud_usage'])}**",
        f"- Cash amount: **unknown**",
        f"- Max overlap: **{seconds_text(totals['max_overlap_seconds'])}** ({result['overlaps']['overlap_pairs']} pair(s))",
        f"- Rework: {totals['rework']}",
        f"- Actual vs planned wall: {result['actual_vs_planned']['wall_seconds_actual']}s vs "
        f"{result['actual_vs_planned']['wall_seconds_planned']}s "
        f"({result['actual_vs_planned']['wall_seconds_delta']:+.3f}s)" if result['actual_vs_planned']['wall_seconds_delta'] is not None else
        f"- Actual vs planned wall: {result['actual_vs_planned']['wall_seconds_actual']}s vs unknown",
        "",
        "## Tasks",
        "",
        "| Task | Planned | Final | Status | Exec | Queue | Load | Cloud calls | Usage | Quality |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for task in result["tasks"]:
        q = task.get("quality") or {}
        if q.get("accuracy") is not None:
            quality = f"acc {q['accuracy']:.3f} ({q.get('correct')}/{q.get('required_ids')})"
        elif q.get("structural_pass") is True:
            quality = "structural pass; semantic unverified"
        elif "passed_checks" in q:
            quality = f"{q['passed_checks']}/{q.get('checks')} checks"
        else:
            quality = "unknown/review"
        lines.append(
            f"| {task['task_id']} | {task['planned_route']} | {task.get('final_route')} | {task['status']} | "
            f"{seconds_text(task['exec_seconds'])} | {seconds_text(task['queue_seconds'])} | "
            f"{seconds_text(task.get('load_seconds'))} | {task['cloud_calls']} | "
            f"{_usage_text((task.get('cloud_usage') or {}))} | {quality} |"
        )
    lines += ["", "## Timeline", "", "| Task | Start | End | Queue | Exec |", "|---|---|---|---|---|"]
    for row in result["timeline"]:
        lines.append(f"| {row['task_id']} | {row['started_at']} | {row['ended_at']} | {row['queue_seconds']}s | {row['exec_seconds']}s |")
    lines += ["", "## Quality details", ""]
    for task in result["tasks"]:
        lines.append(f"### {task['task_id']} — {task['status']}")
        lines.append("")
        fv = task.get("final_validation") or {}
        if fv.get("metrics"):
            lines.append("```json")
            lines.append(json_dumps(fv["metrics"]))
            lines.append("```")
        elif fv.get("details"):
            lines.append("```json")
            lines.append(json_dumps(fv["details"]))
            lines.append("```")
        if task.get("first_failure"):
            ff = task["first_failure"]
            lines.append(f"First failure preserved at `{ff.get('artifact_dir')}`; "
                         f"validation: {ff.get('validation', {}).get('errors')}")
        lines.append("")
    return "\n".join(lines)


def json_dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=2)
