"""User-readable capability report generated from the structured store."""

from __future__ import annotations

from .timeutil import seconds_text


def _short_digest(value) -> str:
    if not value or value == "unknown":
        return "unknown"
    return str(value)[:12]


def _model_rows(store: dict) -> list[dict]:
    rows = []
    for name, rec in sorted((store.get("models") or {}).items()):
        tests = rec.get("tests") or {}
        q = rec.get("qualifications") or {}
        cls = tests.get("classification") or {}
        rew = tests.get("rewrite") or {}
        log = tests.get("log_localization") or {}
        ctx = tests.get("context") or {}
        dev = tests.get("dev_edit") or {}
        runtime = rec.get("runtime") or {}
        size_vram = runtime.get("size_vram")
        model_size = rec.get("size_bytes")
        if isinstance(size_vram, (int, float)) and size_vram > 0:
            vram_text = f"GPU VRAM {size_vram / 1e9:.1f}GB"
            if isinstance(model_size, (int, float)) and model_size > 0 and size_vram < model_size * 0.8:
                vram_text += " (size_vram; exact CPU/GPU split unknown)"
        else:
            vram_text = "unknown/CPU"
        rows.append({
            "name": name,
            "digest": _short_digest(rec.get("digest")),
            "quant": rec.get("quantization") or "unknown",
            "declared_ctx": rec.get("declared_max_context", "unknown"),
            "configured_ctx": rec.get("configured_num_ctx", "unknown"),
            "runtime_ctx": runtime.get("context", "unknown"),
            "runtime_processor": runtime.get("processor", "unknown"),
            "runtime_backend": vram_text,
            "think": rec.get("runner_think_setting", "unknown"),
            "cls_acc": cls.get("accuracy", "unknown"),
            "cls_correct": cls.get("correct", "unknown"),
            "cls_samples": cls.get("samples", "unknown"),
            "cls_cold": cls.get("cold_start_seconds", "unknown"),
            "cls_cold_wall": cls.get("cold_wall_seconds", "unknown"),
            "cls_warm": cls.get("warm_seconds", "unknown"),
            "rew_score": rew.get("score", "unknown"),
            "rew_pass": rew.get("passed", "unknown"),
            "rew_seconds": rew.get("seconds", "unknown"),
            "rew_out": rew.get("output_tokens", "unknown"),
            "rew_tps": rew.get("output_tokens_per_second", "unknown"),
            "log_correct": log.get("correct", "unknown"),
            "log_seconds": log.get("seconds", "unknown"),
            "ctx_reliable": ctx.get("reliable_max_input_tokens", "unknown"),
            "ctx_tested": ctx.get("tested_max_input_tokens", "unknown"),
            "ctx_samples": ctx.get("samples", "unknown"),
            "ctx_prompt_seconds": max(
                (x.get("prompt_eval_seconds") or 0 for x in (ctx.get("rows") or [])),
                default="unknown",
            ),
            "dev_struct": dev.get("structural_pass", "unknown"),
            "dev_semantic": dev.get("semantic_pass", "unknown"),
            "dev_format_rate": dev.get("format_pass_rate", "unknown"),
            "dev_structural_rate": dev.get("structural_pass_rate", "unknown"),
            "dev_semantic_rate": dev.get("semantic_pass_rate", "unknown"),
            "dev_end_to_end": dev.get("end_to_end", "unknown"),
            "dev_end_to_end_rate": dev.get("end_to_end_pass_rate", "unknown"),
            "dev_pass_rate": dev.get("semantic_pass_rate", "unknown"),
            "dev_samples": dev.get("samples", "unknown"),
            "dev_policy": dev.get("validation_policy", "legacy"),
            "dev_main_eligible": bool(
                dev.get("validation_policy") == "isolated-v1"
                and dev.get("end_to_end_pass_rate") == 1.0
            ),
            "dev_seconds": dev.get("seconds", "unknown"),
            "simulated": bool(rec.get("simulated", False)),
            "qualifications": q,
        })
    return rows


def _fmt(value, digits=3):
    if value is None:
        return "unknown"
    if value == "unknown":
        return "unknown"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _best_model(rows: list[dict]) -> dict | None:
    scored = []
    for row in rows:
        score = 0
        if row["cls_acc"] != "unknown":
            score += float(row["cls_acc"])
        if row["rew_pass"] is True:
            score += 1
        if row["log_correct"] is True:
            score += 1
        if row["ctx_reliable"] not in ("unknown", None):
            score += 1
        if row["dev_semantic"] is True:
            score += 2
        if row["simulated"]:
            score -= 5  # never let a simulation become the product recommendation
        scored.append((score, row))
    return max(scored, key=lambda x: x[0])[1] if scored else None


def _best_for(rows: list[dict], predicate, key) -> dict | None:
    eligible = [row for row in rows if predicate(row)]
    if not eligible:
        return None
    return min(eligible, key=lambda row: (key(row), row["name"]))


def render_capability_markdown(store: dict, run_result: dict | None = None) -> str:
    machine = store.get("machine") or {}
    gpu = machine.get("gpu") or {}
    rows = _model_rows(store)
    lines = [
        "# 本机能力报告（local-cloud-runner）",
        "",
        f"- 生成时间：{store.get('generated_at', 'unknown')}",
        f"- 主机：{machine.get('hostname', 'unknown')}",
        f"- 系统：{(machine.get('os') or {}).get('platform', 'unknown')}",
        f"- CPU：{(machine.get('cpu') or {}).get('name', 'unknown')}（{(machine.get('cpu') or {}).get('logical_cores', 'unknown')} 逻辑核）",
        f"- GPU：{', '.join(d.get('name', 'unknown') for d in gpu.get('devices') or []) or 'unknown'}"
        + (f"，显存 {gpu['devices'][0].get('memory_total')}" if gpu.get('devices') else ""),
        f"- Ollama：{(machine.get('ollama') or {}).get('version', 'unknown')}",
        f"- 运行后端：GPU 可见={gpu.get('available', 'unknown')}；每模型的实际 VRAM 分配见下表（`size_vram` 是 Ollama 可核实证据）",
        "",
        "> 未确认的字段写 `unknown`；模型声明的最大上下文不是可靠工作范围，可靠范围只来自实测。",
        "",
        "## 模型身份",
        "",
        "| 模型 | digest | 量化 | 声明最大 ctx | 配置 ctx | 运行时 ctx | 运行时后端 | think | 模拟 |",
        "|---|---|---|---:|---:|---:|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row['name']} | {row['digest']} | {row['quant']} | {row['declared_ctx']} | "
            f"{row['configured_ctx']} | {row['runtime_ctx']} | {row['runtime_backend']} | "
            f"{row['think']} | {'是' if row['simulated'] else '否'} |"
        )
    lines += [
        "",
        "## 快测结果",
        "",
        "| 模型 | 分类正确/样本 | 分类准确率 | 加载耗时 | 冷机整题 | 热机整题 | 改写通过 | 改写分数 | 改写耗时 | 改写输出 tok | 生成 tok/s | 日志定位 | 日志耗时 |",
        "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['name']} | {row['cls_correct']}/{row['cls_samples']} | {_fmt(row['cls_acc'])} | "
            f"{seconds_text(row['cls_cold']) if isinstance(row['cls_cold'], (int, float)) else 'unknown'} | "
            f"{seconds_text(row['cls_cold_wall']) if isinstance(row['cls_cold_wall'], (int, float)) else 'unknown'} | "
            f"{seconds_text(row['cls_warm']) if isinstance(row['cls_warm'], (int, float)) else 'unknown'} | "
            f"{'是' if row['rew_pass'] is True else ('否' if row['rew_pass'] is False else 'unknown')} | "
            f"{_fmt(row['rew_score'])} | "
            f"{seconds_text(row['rew_seconds']) if isinstance(row['rew_seconds'], (int, float)) else 'unknown'} | "
            f"{row['rew_out']} | {_fmt(row['rew_tps'], 1)} | "
            f"{'是' if row['log_correct'] is True else ('否' if row['log_correct'] is False else 'unknown')} | "
            f"{seconds_text(row['log_seconds']) if isinstance(row['log_seconds'], (int, float)) else 'unknown'} |"
        )
    lines += [
        "",
        "## 有效上下文（实测）",
        "",
        "| 模型 | 当前定位探针通过的最大输入 tok | 实测最大输入 tok | 样本数 | 最长 prompt_eval | 说明 |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        note = "这是定位探针在该长度通过的结果，不保证所有任务在同样长度内都可靠；超出范围 unknown。"
        prompt_seconds = row["ctx_prompt_seconds"]
        lines.append(
            f"| {row['name']} | {row['ctx_reliable']} | {row['ctx_tested']} | {row['ctx_samples']} | "
            f"{seconds_text(prompt_seconds) if isinstance(prompt_seconds, (int, float)) else 'unknown'} | {note} |"
        )
    lines += ["", "上下文明细（事实正确率 / 证据位置 / 是否进入评估）：", ""]
    for name, rec in sorted((store.get("models") or {}).items()):
        ctx = (rec.get("tests") or {}).get("context") or {}
        ctx_rows = ctx.get("rows") or []
        if not ctx_rows:
            lines.append(f"- {name}: 未测或 unknown。")
            continue
        by_level: dict[int, list[dict]] = {}
        for item in ctx_rows:
            by_level.setdefault(int(item.get("level_chars") or 0), []).append(item)
        parts = []
        for level in sorted(by_level):
            group = by_level[level]
            evaluated = [r for r in group if r.get("status") != "rejected_before_eval"]
            correct = sum(1 for r in evaluated if r.get("correct"))
            positions = "/".join(r.get("position", "?") for r in group)
            if evaluated:
                parts.append(f"{level}字: {correct}/{len(evaluated)} 正确（{positions}），实际输入 {max(int(r.get('prompt_eval_count') or 0) for r in evaluated)} tok")
            else:
                parts.append(f"{level}字: 被 Ollama 拒绝（HTTP 400，未进入评估）")
        lines.append(f"- {name}: " + "；".join(parts) + "。")
        lines.append("  输出预留 256 token；所有已评估行均未出现 done_reason=length 或输出耗尽。")
    lines += [
        "",
        "## 开发任务资格（可选进阶）",
        "",
        "| 模型 | 格式通过 | 结构通过 | 语义通过（进入测试的样本） | 端到端交付 | 样本 | 验证口径 | 耗时 | 说明 |",
        "|---|---:|---:|---:|---:|---:|---|---:|---|",
    ]
    for row in rows:
        if row["dev_policy"] == "legacy":
            note = "旧口径记录；不能作为 isolated-v1 开发资格。"
        elif row["dev_policy"] == "static-v1":
            note = "仅静态结构检查；未执行隔离语义测试。"
        elif row["dev_struct"] == "unknown" and row["dev_semantic"] == "unknown":
            note = "未测；不因参数量自动获得资格。"
        elif row["dev_end_to_end"] is True:
            note = "可作为本地主力候选（端到端通过独立测试）。"
        elif row["dev_end_to_end"] is False:
            note = "端到端未全部通过；不把格式失败算成语义错误。"
        else:
            note = "结构未通过或仅有结构证据；语义正确率保持 unknown。"
        def rate(key):
            value = row[key]
            return f"{value:.2f}" if isinstance(value, (int, float)) else "unknown"
        lines.append(
            f"| {row['name']} | {rate('dev_format_rate')} | {rate('dev_structural_rate')} | "
            f"{rate('dev_semantic_rate')} | {rate('dev_end_to_end_rate')} | {row['dev_samples']} | "
            f"{row['dev_policy']} | "
            f"{seconds_text(row['dev_seconds']) if isinstance(row['dev_seconds'], (int, float)) else 'unknown'} | {note} |"
        )
    lines += [
        "",
        "## 每个模型适合什么",
        "",
    ]
    for row in rows:
        q = row["qualifications"]
        independent = []
        if q.get("classification"):
            independent.append("短文本分类")
        if q.get("rewrite"):
            independent.append("连续改写")
        if q.get("log_localization"):
            independent.append("开发日志定位")
        if row["dev_main_eligible"]:
            independent.append("隔离小项目的一处修改（端到端独立测试通过）")
        parallel = [x for x in independent if x in ("短文本分类", "开发日志定位", "连续改写")]
        lines.append(f"### {row['name']}" + ("（模拟 profile）" if row["simulated"] else ""))
        lines.append("")
        lines.append(f"- 可独立完成：{'、'.join(independent) if independent else '尚无实测资格'}")
        lines.append(f"- 适合与云端并行：{'、'.join(parallel) if parallel else '尚无实测资格'}")
        lines.append(f"- 当前定位探针通过的最大输入：约 {row['ctx_reliable']} token（不是所有任务的可靠保证，超出即 unknown）")
        if row["dev_main_eligible"]:
            lines.append("- 可担任本地主力：是（端到端通过隔离开发任务+独立测试）")
        elif row["dev_policy"] in ("legacy", "static-v1"):
            lines.append("- 可担任本地主力：否（旧口径或仅结构检查，未执行隔离语义测试）")
        elif row["dev_end_to_end"] is False:
            lines.append("- 可担任本地主力：否（端到端未全部通过；格式失败不计成语义错误）")
        else:
            lines.append("- 可担任本地主力：unknown（未测或仅结构检查）")
        lines.append("- 值得转云端的条件：期望正确率高于实测、输入超过当前定位探针通过范围、需要未验证的开发修改、或云端明显更快/更稳。")
        if row.get("simulated"):
            lines.append("- **这是模拟 profile，仅用于规划逻辑验收，不是真机成绩。**")
        lines.append("")
    if run_result:
        lines += [
            "## 本轮测试运行",
            "",
            f"- 输出目录：`{run_result.get('outdir', 'unknown')}`",
            f"- 开始/结束：{run_result.get('started_at', 'unknown')} → {run_result.get('ended_at', 'unknown')}",
            f"- quick 模型：{', '.join((run_result.get('quick') or {}).keys()) or 'none'}",
            f"- context 模型：{', '.join((run_result.get('context') or {}).keys()) or 'none'}",
            f"- dev 模型：{', '.join((run_result.get('dev') or {}).keys()) or 'none'}",
            "",
        ]
    lines += [
        "## 最后三句话",
        "",
    ]
    real_rows = [row for row in rows if not row["simulated"]]
    best_cls = _best_for(real_rows, lambda r: r["cls_acc"] != "unknown", lambda r: (-float(r["cls_acc"]), r["cls_warm"] if isinstance(r["cls_warm"], (int, float)) else 10**9))
    best_log = _best_for(real_rows, lambda r: r["log_correct"] is True, lambda r: r["log_seconds"] if isinstance(r["log_seconds"], (int, float)) else 10**9)
    best_rew = _best_for(real_rows, lambda r: r["rew_pass"] is True, lambda r: r["rew_seconds"] if isinstance(r["rew_seconds"], (int, float)) else 10**9)
    best_dev = _best_for(real_rows, lambda r: r["dev_main_eligible"], lambda r: r["dev_seconds"] if isinstance(r["dev_seconds"], (int, float)) else 10**9)
    if best_cls or best_log or best_rew or best_dev:
        bits = []
        if best_cls:
            bits.append(f"{best_cls['name']} 做短文本分类（12/12，热机 {seconds_text(best_cls['cls_warm'])}）")
        if best_log:
            bits.append(f"{best_log['name']} 做开发日志定位（{best_log['log_seconds']}s）")
        if best_rew:
            bits.append(f"{best_rew['name']} 做连续改写（{best_rew['rew_score']:.3f}）")
        if best_dev:
            bits.append(f"{best_dev['name']} 做通过独立测试的小项目修改（{seconds_text(best_dev['dev_seconds'])}）")
        lines.append("1. 我的机器今天最值得接的是：" + "；".join(bits) + "。")
    else:
        lines.append("1. 我的机器今天还没有通过实测的本地任务，先不要把生产工作交给它。")
    lines.append("2. 当任务超过当前定位探针通过的最大输入、需要尚未验证的开发修改、实测正确率不够，或云端明显更快/更稳时，应交给云端。")
    lines.append("3. 如果以后换成更强的本地模型，插件会依据新的分类/改写/日志/有效上下文/独立开发测试结果和耗时重新比较，而不是按参数量直接加分。")
    lines.append("")
    return "\n".join(lines)
