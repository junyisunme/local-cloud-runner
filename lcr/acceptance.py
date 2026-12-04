"""Acceptance checks.

The model's own claim of success is never trusted.  These validators read an
independent answer key and check the delivered artifact: ID completeness, label
legality, exact classification accuracy, and keyed facts/conclusions for short
QA.  A format-only repair (fenced JSON, surrounding prose) happens locally and
is recorded as such.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def _try_parse(text: str) -> tuple[Any | None, str | None]:
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, str(exc)


def _balanced_candidates(text: str) -> list[str]:
    """Return balanced [...] / {...} substrings, string-escape aware."""
    candidates: list[str] = []
    for opener, closer in (("[", "]"), ("{", "}")):
        for start, char in enumerate(text):
            if char != opener:
                continue
            depth = 0
            in_string = False
            escaped = False
            for pos in range(start, len(text)):
                ch = text[pos]
                if in_string:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_string = False
                    continue
                if ch == '"':
                    in_string = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        candidates.append(text[start:pos + 1])
                        break
    return candidates


def extract_json(text: str) -> tuple[Any | None, str, str | None]:
    """Extract a JSON value from raw model output.

    Returns (value, cleaned_text, note).  cleaned_text is the exact JSON text
    that was accepted, so callers can preserve it as the repaired artifact.
    """
    raw = (text or "").lstrip("\ufeff").strip()
    if not raw:
        return None, raw, "empty output"
    value, error = _try_parse(raw)
    if value is not None:
        return value, raw, None

    fenced = re.findall(r"```(?:json)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
    for block in fenced:
        block = block.strip()
        value, _ = _try_parse(block)
        if value is not None:
            return value, block, "removed markdown fence"
        for candidate in _balanced_candidates(block):
            value, _ = _try_parse(candidate)
            if value is not None:
                return value, candidate, "removed markdown fence and surrounding prose"

    for candidate in _balanced_candidates(raw):
        value, _ = _try_parse(candidate)
        if value is not None:
            return value, candidate, "removed surrounding prose"
    return None, raw, f"not parseable as JSON: {error}"


def _load_key(task, key_path: str | None) -> tuple[dict | None, str | None]:
    if not key_path:
        return None, None
    path = Path(key_path)
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, f"acceptance key not found: {path}"
    except json.JSONDecodeError as exc:
        return None, f"acceptance key is not valid JSON: {exc}"


def acceptance_preflight(task) -> dict:
    """Check an explicitly configured key before any executor is called.

    A missing key *not configured at all* is not an error: the validator falls
    back to structural checks and marks the task for review.  A configured key
    that is missing/corrupt is a configuration error and must not spend a model
    call.
    """
    key_path = task.acceptance.get("key_path")
    if not key_path:
        return {"ok": True, "configured": False, "error": None}
    path = Path(str(key_path))
    if not path.exists():
        return {"ok": False, "configured": True, "error": f"acceptance key not found: {path}"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "configured": True, "error": f"acceptance key is not valid JSON: {path}: {exc}"}
    if not isinstance(data, dict):
        return {"ok": False, "configured": True, "error": f"acceptance key must be a JSON object: {path}"}
    return {"ok": True, "configured": True, "error": None}


def _base_result(task) -> dict:
    return {
        "task_id": task.id,
        "kind": task.type,
        "passed": False,
        "requires_review": False,
        "score": 0.0,
        "max_score": 1.0,
        "errors": [],
        "details": {},
        "used_cleanup": False,
        "cleanup_note": None,
        "cleaned_output": None,
        "format_error": False,
        "semantic_verified": False,
        "config_error": False,
    }


def validate_classification(task, output: str) -> dict:
    result = _base_result(task)
    key, key_error = _load_key(task, task.acceptance.get("key_path"))
    if key_error:
        result["errors"].append(key_error)
        result["requires_review"] = True
        result["config_error"] = True
        return result
    configured_key = bool(task.acceptance.get("key_path"))
    expected: dict[str, str] = dict((key or {}).get("answers") or {})
    labels: list[str] = list((key or {}).get("labels") or task.delivery.get("labels") or [])
    required_ids = list(task.delivery.get("required_ids") or expected.keys())
    min_accuracy = float(task.delivery.get("min_accuracy", 1.0))
    result["max_score"] = float(len(required_ids))

    value, cleaned, note = extract_json(output)
    result["cleaned_output"] = cleaned
    if note:
        result["used_cleanup"] = True
        result["cleanup_note"] = note
    if not isinstance(value, list):
        result["errors"].append("delivery is not a JSON array")
        result["format_error"] = True
        return result

    actual: dict[str, str] = {}
    duplicates: list[str] = []
    malformed: list[int] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict) or "id" not in item or "label" not in item:
            malformed.append(index)
            continue
        item_id = str(item["id"]).strip()
        label = str(item["label"]).strip()
        if item_id in actual:
            duplicates.append(item_id)
        else:
            actual[item_id] = label
    missing = [task_id for task_id in required_ids if task_id not in actual]
    extra = [task_id for task_id in actual if task_id not in set(required_ids)]
    illegal = {task_id: label for task_id, label in actual.items() if label not in labels}
    id_complete = not missing and not extra and not duplicates and not malformed
    labels_legal = not illegal and all(task_id in actual for task_id in required_ids)
    structural_ok = id_complete and labels_legal

    base_metrics = {
        "required_ids": len(required_ids),
        "delivered_unique_ids": len(actual),
        "id_completeness": round(max(0.0, (len(required_ids) - len(missing) - len(extra)) / len(required_ids)), 4) if required_ids else 0,
        "id_complete": id_complete,
        "labels_legal": labels_legal,
        "missing_ids": missing,
        "extra_ids": extra,
        "duplicate_ids": duplicates,
        "illegal_labels": illegal,
        "malformed_entries": malformed,
        "structural_pass": structural_ok,
        "semantic_verified": configured_key,
    }
    if not configured_key:
        result.update({
            "metrics": base_metrics | {"correct": None, "accuracy": None, "min_accuracy": min_accuracy, "wrong_labels": {}},
            "score": 0.0,
            "passed": bool(structural_ok),
            "requires_review": bool(structural_ok),
            "details": {
                "note": "no answer key configured: structural checks only; semantic accuracy unverified",
            },
        })
        if not structural_ok:
            result["errors"].append("structural checks failed")
        if not id_complete:
            result["errors"].append("ID set is not exactly the required set")
        if not labels_legal:
            result["errors"].append("one or more labels are missing or outside the allowed label set")
        if duplicates:
            result["errors"].append(f"duplicate IDs: {duplicates}")
        return result

    wrong = {
        task_id: {"expected": expected[task_id], "actual": actual[task_id]}
        for task_id in required_ids
        if task_id in actual and task_id in expected and actual[task_id] != expected[task_id]
    }
    correct = sum(1 for task_id in required_ids if actual.get(task_id) == expected.get(task_id))
    accuracy = correct / len(required_ids) if required_ids else 0.0
    result["metrics"] = base_metrics | {
        "correct": correct,
        "accuracy": round(accuracy, 4),
        "min_accuracy": min_accuracy,
        "wrong_labels": wrong,
    }
    result["score"] = float(correct)
    result["passed"] = bool(structural_ok and accuracy >= min_accuracy)
    result["requires_review"] = False
    result["semantic_verified"] = True
    if not id_complete:
        result["errors"].append("ID set is not exactly the required set")
    if not labels_legal:
        result["errors"].append("one or more labels are missing or outside the allowed label set")
    if accuracy < min_accuracy:
        result["errors"].append(f"accuracy {accuracy:.4f} below required {min_accuracy:.4f}")
    if duplicates:
        result["errors"].append(f"duplicate IDs: {duplicates}")
    if wrong:
        result["errors"].append(f"wrong labels: {sorted(wrong)}")
    return result


def validate_qa(task, output: str) -> dict:
    result = _base_result(task)
    key, key_error = _load_key(task, task.acceptance.get("key_path"))
    if key_error:
        result["errors"].append(key_error)
        result["requires_review"] = True
        result["config_error"] = True
        return result
    configured_key = bool(task.acceptance.get("key_path"))
    checks = list((key or {}).get("checks") or [])
    result["max_score"] = float((key or {}).get("max_score", len(checks)))
    min_score = float(task.delivery.get("min_score", result["max_score"]))

    value, cleaned, note = extract_json(output)
    result["cleaned_output"] = cleaned
    if note:
        result["used_cleanup"] = True
        result["cleanup_note"] = note
    if not isinstance(value, dict):
        result["errors"].append("delivery is not a JSON object")
        result["format_error"] = True
        return result

    answers_raw = value.get("answers")
    answer_map: dict[str, str] = {}
    if isinstance(answers_raw, list):
        for item in answers_raw:
            if isinstance(item, dict) and "id" in item:
                answer_map[str(item["id"]).strip()] = str(item.get("answer", ""))
    elif isinstance(answers_raw, dict):
        answer_map = {str(k).strip(): str(v) for k, v in answers_raw.items()}
    else:
        result["errors"].append('delivery must contain "answers" as an array or object')
        result["format_error"] = True
        return result

    required_ids = [str(x) for x in (task.delivery.get("answers") or [])]
    if not configured_key:
        missing = [answer_id for answer_id in required_ids if answer_id not in answer_map]
        empty = [answer_id for answer_id in required_ids if answer_id in answer_map and not answer_map[answer_id].strip()]
        structural_ok = not missing and not empty
        result["metrics"] = {
            "answered_ids": sorted(answer_map),
            "required_ids": required_ids,
            "missing_ids": missing,
            "empty_answers": empty,
            "structural_pass": structural_ok,
            "semantic_verified": False,
            "accuracy": None,
            "score": None,
        }
        result["score"] = 0.0
        result["passed"] = bool(structural_ok)
        result["requires_review"] = bool(structural_ok)
        result["details"] = {
            "note": "no answer key configured: structural checks only; semantic accuracy unverified",
            "answers": answer_map,
        }
        if not structural_ok:
            result["errors"].append("QA structure is incomplete")
            if missing:
                result["errors"].append(f"missing answer IDs: {missing}")
            if empty:
                result["errors"].append(f"empty answers: {empty}")
        return result

    details: dict[str, dict] = {}
    passed_checks = 0
    critical_failures: list[str] = []
    for check in checks:
        check_id = str(check.get("id"))
        text = answer_map.get(check_id, "")
        groups = check.get("required") or []
        group_matches: list[bool] = []
        matched_terms: list[str] = []
        for group in groups:
            alternatives = group if isinstance(group, list) else [group]
            hit = next((str(pattern) for pattern in alternatives if re.search(str(pattern), text, re.IGNORECASE)), None)
            group_matches.append(hit is not None)
            if hit:
                matched_terms.append(hit)
        forbidden_hits = [
            str(pattern) for pattern in (check.get("forbidden") or [])
            if re.search(str(pattern), text, re.IGNORECASE)
        ]
        ok = all(group_matches) and not forbidden_hits
        critical = bool(check.get("critical", False))
        if ok:
            passed_checks += 1
        elif critical:
            critical_failures.append(check_id)
        details[check_id] = {
            "title": check.get("title", check_id),
            "answer": text,
            "required_groups_matched": group_matches,
            "matched_terms": matched_terms,
            "forbidden_hits": forbidden_hits,
            "passed": ok,
            "critical": critical,
            "missing_requirements": [
                check.get("descriptions", [None] * len(groups))[i] if i < len(check.get("descriptions", [])) else f"group {i + 1}"
                for i, matched in enumerate(group_matches) if not matched
            ],
        }
    result["score"] = float(passed_checks)
    result["details"] = {"answers": details, "critical_failures": critical_failures}
    result["passed"] = bool(passed_checks >= min_score and not critical_failures)
    result["semantic_verified"] = True
    result["metrics"] = {
        "checks": len(checks),
        "passed_checks": passed_checks,
        "min_score": min_score,
        "critical_failures": critical_failures,
        "structural_pass": True,
        "semantic_verified": True,
    }
    if critical_failures:
        result["errors"].append(f"critical judgement failed: {critical_failures}")
    if passed_checks < min_score:
        result["errors"].append(f"score {passed_checks}/{len(checks)} below required {min_score:g}")
    return result


def validate_unknown(task, output: str) -> dict:
    result = _base_result(task)
    result["requires_review"] = True
    result["passed"] = bool((output or "").strip())
    result["score"] = 0.0
    result["details"] = {"note": "unknown task type: no independent key; output needs human review"}
    result["metrics"] = {"semantic_verified": False, "structural_pass": result["passed"], "accuracy": None}
    if not result["passed"]:
        result["errors"].append("empty output")
    return result


def validate_dev_edit(task, output: str, config: dict | None = None) -> dict:
    import ast
    import shutil
    import tempfile

    from .isolation import isolated_available, run_tests

    result = _base_result(task)
    value, cleaned, note = extract_json(output)
    result["cleaned_output"] = cleaned
    if note:
        result["used_cleanup"] = True
        result["cleanup_note"] = note
    if not isinstance(value, dict) or not isinstance(value.get("files"), dict):
        result["errors"].append('delivery must be JSON {"files": {"<name>": "<content>"}}')
        result["format_error"] = True
        return result
    files = value["files"]
    target_files = list(task.delivery.get("files") or [])
    if not target_files:
        target_files = [str(name) for name in files]
    structure_only = bool(task.acceptance.get("structure_only", False))
    protected = {str(x).replace("\\", "/") for x in (task.acceptance.get("protected_files") or [])}
    structural = True
    file_results = {}
    written = {}
    base = task.project_path
    if base is None:
        result["errors"].append("dev_edit task has no project directory")
        result["requires_review"] = True
        return result
    root = base.resolve()
    for name in target_files:
        raw_name = str(name).replace("\\", "/").lstrip("/")
        target = (root / raw_name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            result["errors"].append(f"delivery path escapes project directory: {name}")
            structural = False
            file_results[str(name)] = {"present": False, "path_error": "escapes workdir"}
            continue
        normalized = target.relative_to(root).as_posix()
        if normalized in protected or target.name.startswith("test_") or "/tests/" in f"/{normalized}" or normalized.startswith("tests/"):
            result["errors"].append(f"delivery path is protected from overwrite: {name}")
            structural = False
            file_results[str(name)] = {"present": False, "path_error": "protected acceptance file"}
            continue
        content = files.get(name)
        if not isinstance(content, str) or not content.strip():
            structural = False
            file_results[name] = {"present": False, "syntax_ok": False}
            continue
        try:
            ast.parse(content)
            syntax_ok = True
        except SyntaxError as exc:
            syntax_ok = False
            file_results[name] = {"present": True, "syntax_ok": False, "syntax_error": str(exc)}
        required_symbols = task.delivery.get("required_symbols") or []
        symbols_ok = all(str(symbol) in content for symbol in required_symbols)
        structural = structural and syntax_ok and symbols_ok
        file_results[name] = {"present": True, "syntax_ok": syntax_ok, "symbols_ok": symbols_ok}
        written[normalized] = content
    result["details"] = {
        "files": file_results,
        "structure_only": structure_only,
        "validation_policy": ("static-v1" if structure_only else "isolated-v1"),
    }
    result["metrics"] = {
        "structural_pass": structural,
        "semantic_pass": None,
        "structure_only": structure_only,
        "semantic_verified": False,
        "files": target_files,
    }
    if not structural:
        result["errors"].append("structural check failed")
        return result
    if structure_only:
        result["passed"] = True
        result["requires_review"] = True
        result["details"]["note"] = "structure-only run: semantic correctness remains unknown"
        return result

    isolation_ok, isolation_reason = isolated_available(config)
    if not isolation_ok:
        result["passed"] = True
        result["requires_review"] = True
        result["details"]["note"] = (
            "static structure passed; generated code was not executed because "
            f"no isolation backend is available ({isolation_reason}); semantic accuracy unknown"
        )
        return result

    with tempfile.TemporaryDirectory(prefix="lcr-dev-accept-") as tmp:
        tmp_path = Path(tmp)
        work = tmp_path / "project"
        shutil.copytree(base, work)
        for name, content in written.items():
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
        semantic, returncode, stdout, stderr = run_tests(config, work)
        result["metrics"].update({
            "semantic_pass": semantic,
            "tests_returncode": returncode,
            "test_stdout": stdout,
            "test_stderr": stderr,
            "semantic_verified": semantic is not None,
        })
        result["details"]["test_command"] = "isolated backend"
        result["passed"] = bool(semantic is True)
        result["requires_review"] = semantic is None
        if semantic is False:
            result["errors"].append("independent tests failed in isolated environment")
        elif semantic is None:
            result["details"]["note"] = f"isolated execution unavailable: {stderr}"
    return result


def validate_script(task, output: str, exit_code: int | None = None) -> dict:
    result = _base_result(task)
    patterns = task.acceptance.get("stdout_contains") or []
    missing = [str(p) for p in patterns if str(p) not in (output or "")]
    output_ok = bool((output or "").strip()) and not missing
    process_ok = exit_code in (None, 0)
    result["passed"] = bool(process_ok and output_ok)
    result["score"] = 1.0 if result["passed"] else 0.0
    result["metrics"] = {
        "stdout_contains": patterns,
        "missing": missing,
        "output_chars": len(output or ""),
        "exit_code": exit_code,
        "process_ok": process_ok,
        "output_ok": output_ok,
    }
    result["details"] = {"note": "deterministic script process and output check"}
    if not process_ok:
        result["errors"].append(f"script exited with code {exit_code}")
    if not output_ok:
        result["errors"].append("script output did not contain every required marker")
    return result


def validate_log_localization(task, output: str) -> dict:
    result = _base_result(task)
    key, key_error = _load_key(task, task.acceptance.get("key_path"))
    if key_error:
        result["errors"].append(key_error)
        result["requires_review"] = True
        result["config_error"] = True
        return result
    configured_key = bool(task.acceptance.get("key_path"))
    expected = str((key or {}).get("answer") or "").strip()
    value, cleaned, note = extract_json(output)
    result["cleaned_output"] = cleaned
    if note:
        result["used_cleanup"] = True
        result["cleanup_note"] = note
    candidate = ""
    if isinstance(value, dict):
        candidate = str(value.get("culprit") or value.get("answer") or "").strip()
    if not candidate:
        match = re.search(r"E-\d+", output or "")
        candidate = match.group(0) if match else ""
    if not configured_key:
        structural_ok = bool(re.fullmatch(r"E-\d+", candidate))
        result["max_score"] = 1.0
        result["score"] = 0.0
        result["passed"] = structural_ok
        result["requires_review"] = structural_ok
        result["metrics"] = {
            "answer": candidate,
            "structural_pass": structural_ok,
            "semantic_verified": False,
            "accuracy": None,
            "correct": None,
        }
        result["details"] = {"note": "no answer key configured: only structural culprit format checked"}
        if not structural_ok:
            result["errors"].append("culprit is missing or not an E-<digits> identifier")
        return result
    result["score"] = 1.0 if candidate == expected else 0.0
    result["max_score"] = 1.0
    result["passed"] = candidate == expected
    result["requires_review"] = False
    result["semantic_verified"] = True
    result["metrics"] = {"answer": candidate, "expected": expected, "correct": candidate == expected, "semantic_verified": True}
    result["details"] = {"note": "stale errors and cascading errors are documented in the key"}
    if not result["passed"]:
        result["errors"].append(f"root cause {candidate or 'missing'} != {expected}")
    return result


def validate(task, output: str, config: dict | None = None, exit_code: int | None = None) -> dict:
    kind = str(task.acceptance.get("kind") or task.type).lower()
    if kind == "classification":
        return validate_classification(task, output)
    if kind in ("qa", "fact_qa", "short_qa"):
        return validate_qa(task, output)
    if kind == "dev_edit":
        return validate_dev_edit(task, output, config)
    if kind == "log_localization":
        return validate_log_localization(task, output)
    if kind == "script":
        return validate_script(task, output, exit_code)
    if kind == "unknown":
        return validate_unknown(task, output)
    result = _base_result(task)
    result["requires_review"] = True
    result["details"] = {"note": f"no validator for acceptance kind {kind!r}"}
    result["errors"].append(f"unknown acceptance kind: {kind}")
    return result
