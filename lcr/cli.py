"""CLI entry point: plan and run are deliberately separate."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .capability import (
    DEFAULT_STORE,
    add_simulated_profile,
    discover_and_save,
    load_store,
    new_store,
    save_store,
)
from .capability_report import render_capability_markdown
from .config import PROJECT_ROOT, load_config
from .doctor import doctor
from .executors import MockExecutor, ScriptExecutor
from .export import export_to
from .manifest import ManifestError, load_manifest
from .planner import build_plan_bundle
from .plan_store import persist_bundle
from .probes import (
    BANK,
    load_json,
    run_all,
    run_dev_suite,
    score_classification,
    score_log,
    score_rewrite,
    seed_priors,
)
from .services import (
    cloud_available,
    cloud_service_id,
    local_endpoint_health,
    local_service_id,
    make_cloud_executor,
    make_local_executor,
    make_probe,
)
from .reporting import render_plan_console, render_plan_markdown, render_run_console, render_run_markdown
from .scheduler import Scheduler
from .timeutil import parse_duration


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_json(path: Path, obj) -> None:
    _write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _run_dir(base: Path, batch_id: str, mode: str) -> Path:
    path = base / f"{batch_id}-{mode}-{_stamp()}"
    if path.exists():
        path = base / f"{batch_id}-{mode}-{_stamp()}-{datetime.now().microsecond}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_plan(outdir: Path, bundle: dict) -> None:
    _write_json(outdir / "plan.json", bundle)
    _write(outdir / "plan.md", render_plan_markdown(bundle))


def _load_capabilities(args) -> dict | None:
    path = Path(args.capabilities) if getattr(args, "capabilities", None) else DEFAULT_STORE
    store = load_store(path)
    if store is None and getattr(args, "capabilities", None):
        raise FileNotFoundError(f"capability store not found: {path}")
    return store


def _public_result(result: dict, outdir: Path) -> dict:
    return {
        "schema_version": result["schema_version"],
        "batch_id": result["batch_id"],
        "mode": result["mode"],
        "status": ("ok" if result["exit_code"] == 0 else ("needs_review" if result["exit_code"] == 3 else "failed")),
        "exit_code": result["exit_code"],
        "wall_seconds": result["wall_seconds"],
        "status_counts": result["totals"]["status_counts"],
        "cloud_calls": result["totals"]["cloud_calls"],
        "cloud_usage": result["totals"]["cloud_usage"],
        "local_usage": result["totals"]["local_usage"],
        "cash_amount": result["totals"]["cash_amount"],
        "max_overlap_seconds": result["totals"]["max_overlap_seconds"],
        "rework": result["totals"]["rework"],
        "planning_cloud_calls": result.get("planning_cloud_calls", 0),
        "remote_state_unknown": any(t.get("remote_state_unknown") for t in result["tasks"]),
        "plan_selection": result["plan"].get("selection"),
        "plan_id": result["plan"].get("plan_id"),
        "tasks": [
            {
                "id": t["task_id"],
                "type": t["type"],
                "status": t["status"],
                "planned_route": t["planned_route"],
                "final_route": t["final_route"],
                "quality": t.get("quality") or {},
                "validation_errors": (t.get("final_validation") or {}).get("errors") or [],
                "remote_state_unknown": bool(t.get("remote_state_unknown")),
                "config_error": bool(t.get("config_error")),
                "output_path": t.get("final_output_path"),
                "stdout_path": t.get("stdout_path"),
                "stderr_path": t.get("stderr_path"),
                "exit_code": t.get("exit_code"),
                "http_status": t.get("http_status"),
                "http_reason": t.get("http_reason"),
                "cloud_calls": t["cloud_calls"],
                "local_calls": t.get("local_calls"),
                "attempts": len(t.get("attempts") or []),
                "cloud_usage": t.get("cloud_usage"),
                "local_usage": t.get("local_usage"),
                "error": t.get("error"),
                "artifact_dir": t["artifact_dir"],
            }
            for t in result["tasks"]
        ],
        "artifacts": {
            "run_dir": str(outdir),
            "result_json": str(outdir / "result.json"),
            "result_md": str(outdir / "result.md"),
            "plan_json": str(outdir / "plan.json"),
            "plan_md": str(outdir / "plan.md"),
        },
    }


def cmd_plan(args) -> int:
    config = load_config(args.config)
    if args.local_model:
        config["local"]["default_model"] = args.local_model
    if args.cloud_concurrency is not None:
        config["scheduler"]["cloud_concurrency"] = int(args.cloud_concurrency)
        config["cloud"]["max_concurrency"] = int(args.cloud_concurrency)
    manifest = load_manifest(args.manifest)
    capability_store = _load_capabilities(args)
    extra_wait = parse_duration(args.extra_wait)
    economy_cap = parse_duration(args.economy_max_extra_wait)
    if args.mode in ("economy", "fast") and extra_wait is not None:
        print("note: --extra-wait applies to balanced; ignoring it for this mode", file=sys.stderr)
    bundle = build_plan_bundle(
        manifest, config,
        extra_wait=extra_wait,
        economy_max_extra_wait=economy_cap,
        local_model=args.local_model,
        capability_store=capability_store,
        allow_cloud=not bool(getattr(args, "local_only", False)),
    )
    persist_bundle(
        bundle, manifest, config, capability_store,
        local_only=bool(getattr(args, "local_only", False)),
        extra_wait=extra_wait,
    )
    outdir = Path(args.out) if args.out else PROJECT_ROOT / "runs" / "plans" / f"{manifest.batch_id}-{_stamp()}"
    _write_plan(outdir, bundle)
    if args.json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    else:
        print(render_plan_console(bundle))
        print()
        print(f"Saved: {outdir / 'plan.json'} and {outdir / 'plan.md'}")
    return 0


def cmd_run(args) -> int:
    config = load_config(args.config)
    if args.local_model:
        config["local"]["default_model"] = args.local_model
    if args.cloud_concurrency is not None:
        config["scheduler"]["cloud_concurrency"] = int(args.cloud_concurrency)
        config["cloud"]["max_concurrency"] = int(args.cloud_concurrency)
    manifest = load_manifest(args.manifest)
    capability_store = _load_capabilities(args)
    if args.mode == "all":
        raise SystemExit("run needs one mode: --mode economy|fast|balanced")
    extra_wait = parse_duration(args.extra_wait)
    economy_cap = parse_duration(args.economy_max_extra_wait)
    bundle = build_plan_bundle(
        manifest, config,
        extra_wait=extra_wait,
        economy_max_extra_wait=economy_cap,
        local_model=args.local_model,
        capability_store=capability_store,
        allow_cloud=not bool(getattr(args, "local_only", False)),
    )
    persist_bundle(
        bundle, manifest, config, capability_store,
        local_only=bool(getattr(args, "local_only", False)),
        extra_wait=extra_wait,
    )
    plan = bundle["modes"][args.mode]
    outdir = Path(args.out) if args.out else _run_dir(PROJECT_ROOT / "runs", manifest.batch_id, args.mode)
    outdir.mkdir(parents=True, exist_ok=True)
    _write_plan(outdir, bundle)

    if args.engine == "mock":
        timings_path = Path(args.mock_timings) if args.mock_timings else PROJECT_ROOT / "fixtures" / "mock" / "timings.json"
        timings = json.loads(timings_path.read_text(encoding="utf-8"))
        local = MockExecutor(config, timings, "local")
        cloud = MockExecutor(config, timings, "cloud")
        script = ScriptExecutor(config)
        engine_label = "mock"
    else:
        local = make_local_executor(config, args.local_model)
        cloud = None if args.local_only else make_cloud_executor(config)
        script = ScriptExecutor(config)
        engine_label = "real"

    scheduler = Scheduler(manifest, plan, config, local, cloud, outdir, script_executor=script)
    result = scheduler.run()
    result["engine"] = engine_label
    _write_json(outdir / "result.json", result)
    _write(outdir / "result.md", render_run_markdown(result))
    public = _public_result(result, outdir)
    _write_json(outdir / "result.public.json", public)
    if args.json:
        print(json.dumps(public, ensure_ascii=False, indent=2))
    else:
        print(render_run_console(result))
        print()
        print(f"Saved: {outdir / 'result.json'}")
        print(f"Public JSON: {outdir / 'result.public.json'}")
    return int(result["exit_code"])


def _models_arg(value: str | None, store: dict) -> list[str]:
    if value:
        return [x.strip() for x in value.split(",") if x.strip()]
    return sorted((store.get("models") or {}).keys())


def cmd_capability_discover(args) -> int:
    config = load_config(args.config)
    store, path = discover_and_save(config, args.out or DEFAULT_STORE)
    seed_priors(store, config)
    save_store(store, args.out or DEFAULT_STORE)
    if args.json:
        print(json.dumps(store, ensure_ascii=False, indent=2))
    else:
        print(f"Discovered {len(store.get('models') or {})} model(s); saved {path}")
        for name, record in sorted((store.get("models") or {}).items()):
            print(f"  {name}: digest={str(record.get('digest'))[:12]} quant={record.get('quantization')} "
                  f"ctx(configured)={record.get('configured_num_ctx')} declared={record.get('declared_max_context')}")
    return 0


def cmd_capability_test(args) -> int:
    config = load_config(args.config)
    store_path = Path(args.capabilities) if args.capabilities else DEFAULT_STORE
    store = load_store(store_path)
    if store is None or args.rediscover:
        store, _ = discover_and_save(config, store_path)
    seed_priors(store, config)
    models = _models_arg(args.models, store)
    if not models:
        raise ValueError("no discovered models; run `lcr capability discover` first")
    outdir = Path(args.out) if args.out else PROJECT_ROOT / "runs" / "capability" / _stamp()
    result = run_all(
        config, store, models, outdir,
        quick=not bool(args.no_quick),
        context=bool(args.context),
        dev=bool(args.dev),
        structure_only=bool(args.structure_only),
    )
    save_store(store, store_path)
    _write_json(outdir / "result.json", result)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Capability test finished for {len(models)} model(s)")
        print(f"  store: {store_path}")
        print(f"  raw:   {outdir}")
        for model in models:
            rec = (store.get("models") or {}).get(model) or {}
            q = rec.get("qualifications") or {}
            print(f"  {model}: classification={q.get('classification')} rewrite={q.get('rewrite')} "
                  f"log={q.get('log_localization')} context={q.get('long_context_input_tokens')} "
                  f"dev={q.get('dev_edit_semantic')}")
    return 0


def cmd_capability_report(args) -> int:
    store_path = Path(args.capabilities) if args.capabilities else DEFAULT_STORE
    store = load_store(store_path)
    if store is None:
        raise FileNotFoundError(f"capability store not found: {store_path}; run `lcr capability discover`")
    run_result = None
    if args.run_result:
        run_result = json.loads(Path(args.run_result).read_text(encoding="utf-8"))
    report = render_capability_markdown(store, run_result)
    out = Path(args.out) if args.out else PROJECT_ROOT / "reports" / "capability_report.md"
    _write(out, report)
    _write_json(out.with_suffix(".json"), store)
    if args.json:
        print(json.dumps(store, ensure_ascii=False, indent=2))
    else:
        print(report)
        print(f"\nSaved: {out}")
        print(f"Structured: {out.with_suffix('.json')}")
    return 0


def cmd_capability_show(args) -> int:
    store_path = Path(args.capabilities) if args.capabilities else DEFAULT_STORE
    store = load_store(store_path)
    if store is None:
        raise FileNotFoundError(f"capability store not found: {store_path}; run `lcr capability discover`")
    print(json.dumps(store, ensure_ascii=False, indent=2))
    return 0


def cmd_capability_simulate(args) -> int:
    source_path = Path(args.capabilities) if args.capabilities else DEFAULT_STORE
    store = load_store(source_path) or new_store(load_config(args.config))
    add_simulated_profile(store, args.model)
    out = Path(args.out) if args.out else PROJECT_ROOT / "state" / "capabilities.sim.json"
    save_store(store, out)
    print(f"Added simulated profile {args.model}; saved {out}")
    print("This is planning-logic simulation only; it is not a real model measurement.")
    return 0


def cmd_capability_trial(args) -> int:
    config = load_config(args.config)
    models = [x.strip() for x in args.models.split(",") if x.strip()]
    if not models:
        raise ValueError("--models is required")
    bank_file = {
        "classification": BANK / "classification.json",
        "rewrite": BANK / "rewrite.json",
        "log_localization": BANK / "dev_log.json",
    }.get(args.type)
    if bank_file is None:
        raise ValueError("trial supports classification, rewrite, log_localization")
    bank = load_json(bank_file)
    out = {"type": args.type, "models": {}}
    for model in models:
        probe = make_probe(config, model)
        if args.type == "classification":
            items = bank["items"][:3]
            prompt = bank["instruction"] + "\n\n材料：\n" + json.dumps(items, ensure_ascii=False, indent=2)
            result = probe.chat(prompt, num_predict=256, keep_alive="10m")
            score = score_classification(result["content"], {"answers": {k: bank["answers"][k] for k in [i["id"] for i in items]},
                                                             "labels": bank["labels"]})
        elif args.type == "rewrite":
            prompt = bank["instruction"] + "\n\n材料：\n" + bank["source"]
            result = probe.chat(prompt, num_predict=600, keep_alive="10m")
            score = score_rewrite(result["content"], bank)
        else:
            prompt = bank["instruction"] + "\n\n日志：\n" + bank["log"]
            result = probe.chat(prompt, num_predict=160, keep_alive="10m")
            score = score_log(result["content"], bank)
        out["models"][model] = {
            "score": score,
            "seconds": result["wall_seconds"],
            "usage": result["usage"],
            "output": result["content"][:1000],
            "error": result["error"],
        }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_doctor(args) -> int:
    config = load_config(args.config)
    result = doctor(config, model_call=bool(args.model_call))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"local-cloud-runner doctor: {result['status']}  ({result['local_service']} / {result['cloud_service']})")
        for check in result["checks"]:
            print(f"  [{check['status']}] {check['name']}: {check['detail']}")
            if check.get("fix") and check["status"] in ("fail", "warn"):
                print(f"        fix: {check['fix']}")
    return 0 if result["status"] != "fail" else 1


def cmd_export(args) -> int:
    config = load_config(args.config)
    run_result = None
    if args.run_result:
        run_result = json.loads(Path(args.run_result).read_text(encoding="utf-8"))
    out = Path(args.out) if args.out else PROJECT_ROOT / "reports" / "test-result.json"
    path = export_to(out, config, run_result)
    if args.json:
        print(json.dumps(json.loads(path.read_text(encoding="utf-8")), ensure_ascii=False, indent=2))
    else:
        print(f"Wrote redacted test result: {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lcr", description="Plan/run a batch across a local Ollama model and a DSH headless cloud route.")
    parser.add_argument("--version", action="version", version=f"local-cloud-runner {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--manifest", required=True, help="task manifest JSON")
    common.add_argument("--config", default=None, help="config JSON (default: configs/default.json)")
    common.add_argument("--local-model", default=None, help="override local model, e.g. qwen3.5:9b")
    common.add_argument("--cloud-concurrency", type=int, default=None, help="override cloud concurrency")
    common.add_argument("--extra-wait", default=None, help="balanced tolerance, e.g. 30s or 2m")
    common.add_argument("--economy-max-extra-wait", default=None, help="optional economy cap over the fastest plan")
    common.add_argument("--out", default=None, help="output directory")
    common.add_argument("--json", action="store_true", help="print JSON")
    common.add_argument("--capabilities", default=None, help="capability store JSON (default: state/capabilities.json)")
    common.add_argument("--local-only", action="store_true", help="never use cloud, including failure escalation")

    plan = sub.add_parser("plan", parents=[common], help="show plans; never calls a paid model")
    plan.add_argument("--mode", choices=["all", "economy", "fast", "balanced"], default="all")
    plan.set_defaults(func=cmd_plan)

    run = sub.add_parser("run", parents=[common], help="execute exactly one selected plan")
    run.add_argument("--mode", choices=["all", "economy", "fast", "balanced"], default="balanced")
    run.add_argument("--engine", choices=["real", "mock"], default="real")
    run.add_argument("--mock-timings", default=None, help="mock timing JSON (used with --engine mock)")
    run.set_defaults(func=cmd_run)

    cap = sub.add_parser("capability", help="discover, test and report local model capabilities")
    cap_sub = cap.add_subparsers(dest="capability_command", required=True)

    cap_disc = cap_sub.add_parser("discover", help="discover Ollama models and hardware; no model calls")
    cap_disc.add_argument("--config", default=None)
    cap_disc.add_argument("--out", default=None)
    cap_disc.add_argument("--json", action="store_true")
    cap_disc.set_defaults(func=cmd_capability_discover)

    cap_test = cap_sub.add_parser("test", help="run the shared capability bank against local models")
    cap_test.add_argument("--config", default=None)
    cap_test.add_argument("--capabilities", default=None)
    cap_test.add_argument("--models", default=None, help="comma-separated model names; default all discovered")
    cap_test.add_argument("--context", action="store_true", help="also run effective-context probes")
    cap_test.add_argument("--dev", action="store_true", help="also run the isolated dev-edit probe")
    cap_test.add_argument("--no-quick", action="store_true", help="skip classification/rewrite/log quick probes")
    cap_test.add_argument("--structure-only", action="store_true", help="dev probe: structure check only; never raises semantic accuracy")
    cap_test.add_argument("--rediscover", action="store_true")
    cap_test.add_argument("--out", default=None)
    cap_test.add_argument("--json", action="store_true")
    cap_test.set_defaults(func=cmd_capability_test)

    cap_report = cap_sub.add_parser("report", help="render the user-readable capability report")
    cap_report.add_argument("--capabilities", default=None)
    cap_report.add_argument("--run-result", default=None)
    cap_report.add_argument("--out", default=None)
    cap_report.add_argument("--json", action="store_true")
    cap_report.set_defaults(func=cmd_capability_report)

    cap_show = cap_sub.add_parser("show", help="print the agent-queryable structured record")
    cap_show.add_argument("--capabilities", default=None)
    cap_show.set_defaults(func=cmd_capability_show)

    cap_sim = cap_sub.add_parser("simulate", help="add a clearly-labelled simulated high-capability profile")
    cap_sim.add_argument("--config", default=None)
    cap_sim.add_argument("--capabilities", default=None)
    cap_sim.add_argument("--model", default="sim-32b")
    cap_sim.add_argument("--out", default=None)
    cap_sim.set_defaults(func=cmd_capability_simulate)

    cap_trial = cap_sub.add_parser("trial", help="one small unverified-capability sample; does not write the store")
    cap_trial.add_argument("--config", default=None)
    cap_trial.add_argument("--models", required=True)
    cap_trial.add_argument("--type", choices=["classification", "rewrite", "log_localization"], default="classification")
    cap_trial.set_defaults(func=cmd_capability_trial)

    doc = sub.add_parser("doctor", help="check tool service, local endpoint, capability record and cloud executor")
    doc.add_argument("--config", default=None)
    doc.add_argument("--model-call", action="store_true", help="also send a tiny local model call")
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(func=cmd_doctor)

    exp = sub.add_parser("export", help="write a redacted, reproducible test-result JSON")
    exp.add_argument("--config", default=None)
    exp.add_argument("--run-result", default=None)
    exp.add_argument("--out", default=None)
    exp.add_argument("--json", action="store_true")
    exp.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ManifestError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
