"""Task manifest parsing and validation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


class ManifestError(ValueError):
    pass


@dataclass
class Task:
    id: str
    type: str
    title: str
    instruction: str
    material_path: Path | None
    material_text: str | None
    delivery: dict
    acceptance: dict
    dependencies: list[str] = field(default_factory=list)
    items: int = 1
    local_allowed: bool = True
    min_quality: float | None = None
    mock_output: str | None = None
    project_path: Path | None = None
    script_path: Path | None = None
    script_args: list[str] = field(default_factory=list)
    script_inputs: list[Path] = field(default_factory=list)

    @property
    def material_label(self) -> str:
        if self.project_path is not None:
            return str(self.project_path)
        if self.material_path is not None:
            return str(self.material_path)
        if self.script_path is not None:
            return str(self.script_path)
        return "inline"

    def material_size_bytes(self) -> int | None:
        if self.project_path is not None:
            total = 0
            for path in self.project_path.rglob("*"):
                if path.is_file():
                    total += path.stat().st_size
            return total
        if self.material_path is not None:
            try:
                return self.material_path.stat().st_size
            except OSError:
                return None
        if self.material_text is not None:
            return len(self.material_text.encode("utf-8"))
        return None

    def read_material(self) -> str:
        """Read by the local/cloud executor only, never by the planner."""
        if self.material_path is not None:
            return self.material_path.read_text(encoding="utf-8")
        return self.material_text or ""


@dataclass
class Manifest:
    path: Path
    batch_id: str
    title: str
    description: str
    tasks: list[Task]
    raw: dict

    @property
    def by_id(self) -> dict[str, Task]:
        return {task.id: task for task in self.tasks}

    def topo_order(self) -> list[Task]:
        by_id = self.by_id
        state: dict[str, int] = {}
        ordered: list[Task] = []

        def visit(task: Task) -> None:
            mark = state.get(task.id, 0)
            if mark == 1:
                raise ManifestError(f"dependency cycle at task {task.id}")
            if mark == 2:
                return
            state[task.id] = 1
            for dep in task.dependencies:
                visit(by_id[dep])
            state[task.id] = 2
            ordered.append(task)

        for task in self.tasks:
            visit(task)
        return ordered


def _as_path(base: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (base / p).resolve()


def _normalise_material(base: Path, raw: object, task_id: str) -> tuple[Path | None, str | None]:
    if raw is None:
        return None, None
    if isinstance(raw, str):
        return _as_path(base, raw), None
    if isinstance(raw, dict):
        if "path" in raw and raw["path"]:
            path = _as_path(base, str(raw["path"]))
            return path, None
        if "text" in raw:
            return None, str(raw["text"])
    raise ManifestError(f"task {task_id}: material must be a path string or {{path|text}}")


def load_manifest(path: str | Path) -> Manifest:
    path = Path(path).resolve()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ManifestError(f"manifest not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not valid UTF-8 JSON: {exc}") from exc

    tasks_raw = raw.get("tasks")
    if not isinstance(tasks_raw, list) or not tasks_raw:
        raise ManifestError("manifest must contain a non-empty tasks array")
    base = path.parent
    tasks: list[Task] = []
    ids: set[str] = set()
    for index, item in enumerate(tasks_raw):
        if not isinstance(item, dict):
            raise ManifestError(f"task #{index} must be an object")
        task_id = str(item.get("id", "")).strip()
        if not task_id:
            raise ManifestError(f"task #{index} has no id")
        if task_id in ids:
            raise ManifestError(f"duplicate task id: {task_id}")
        ids.add(task_id)
        task_type = str(item.get("type", "")).strip()
        if not task_type:
            raise ManifestError(f"task {task_id}: missing type")
        delivery = item.get("delivery") or {}
        acceptance = item.get("acceptance") or {}
        if not isinstance(delivery, dict) or not isinstance(acceptance, dict):
            raise ManifestError(f"task {task_id}: delivery/acceptance must be objects")
        if "key_path" in acceptance and acceptance["key_path"]:
            acceptance["key_path"] = str(_as_path(base, str(acceptance["key_path"])))
        material_path, material_text = _normalise_material(base, item.get("material"), task_id)
        items = int((item.get("size") or {}).get("items", 1))
        if items < 1:
            raise ManifestError(f"task {task_id}: size.items must be >= 1")
        dependencies = item.get("dependencies") or []
        if not isinstance(dependencies, list) or not all(isinstance(x, str) for x in dependencies):
            raise ManifestError(f"task {task_id}: dependencies must be a string array")
        project_path = None
        if item.get("project"):
            project_path = _as_path(base, str(item["project"]))
            if not project_path.is_dir():
                raise ManifestError(f"task {task_id}: project directory not found: {project_path}")
        script_path = None
        script_args: list[str] = []
        script_inputs: list[Path] = []
        if item.get("script"):
            script = item["script"]
            if isinstance(script, str):
                script = {"path": script}
            if not isinstance(script, dict) or not script.get("path"):
                raise ManifestError(f"task {task_id}: script must be a path or object with path")
            script_path = _as_path(base, str(script["path"]))
            script_args = [str(x) for x in (script.get("args") or [])]
            script_inputs = [_as_path(base, str(x)) for x in (script.get("inputs") or [])]
        tasks.append(Task(
            id=task_id,
            type=task_type,
            title=str(item.get("title") or task_id),
            instruction=str(item.get("instruction") or "").strip(),
            material_path=material_path,
            material_text=material_text,
            delivery=delivery,
            acceptance=acceptance,
            dependencies=list(dict.fromkeys(dependencies)),
            items=items,
            local_allowed=bool(item.get("local_allowed", True)),
            min_quality=float(item["min_quality"]) if "min_quality" in item else None,
            mock_output=item.get("mock_output"),
            project_path=project_path,
            script_path=script_path,
            script_args=script_args,
            script_inputs=script_inputs,
        ))

    by_id = {task.id: task for task in tasks}
    for task in tasks:
        for dep in task.dependencies:
            if dep not in by_id:
                raise ManifestError(f"task {task.id}: unknown dependency {dep}")
    manifest = Manifest(
        path=path,
        batch_id=str(raw.get("batch_id") or path.stem),
        title=str(raw.get("title") or path.stem),
        description=str(raw.get("description") or ""),
        tasks=tasks,
        raw=raw,
    )
    manifest.topo_order()  # raises on cycles
    return manifest
