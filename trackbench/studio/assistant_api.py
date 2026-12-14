"""A project-scoped local operation port. Remote replies are proposals until applied."""

from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs
from uuid import uuid4

from .ai_connection import Connection, Preferences, atomic_write
from .jobs import RequestError
from .library import project_name
from .project_api import submit_plants
from .recipe import compile_recipe


SKILL_DIR = Path(__file__).parent / "data" / "skills" / "trackworm"
TEXT_TYPES = {".md", ".txt", ".json", ".geojson", ".csv"}
ARTIFACTS = {"artifacts/metadata.json": "metadata", "artifacts/attribution.txt": "attribution"}
SCENE_FIELDS = ("road_profile", "road_material", "ground_material", "vegetation_count",
                "vegetation_density", "vegetation_distribution", "drive_mode", "network_length_m",
                "route_lengths_m", "drive_width_min_m", "road_widths", "driving_width_range_m", "bridge_assets",
                "roadside_assets", "districts", "deck_audit", "vertical_fit", "terrain_grade_target", "mesh_faces", "mode", "cross_section", "session_type")


def _scene_summary(scene):
    result = {k: v for k, v in scene.items() if k in SCENE_FIELDS}
    sections = scene.get("width_sections") or []
    if sections:
        result["width_examples"] = sections[:20]
    comparison = scene.get("elevation_comparison")
    if comparison:
        result["elevation_comparison"] = {
            k: comparison[k] for k in ("reference", "mesh_samples", "ascent_m", "descent_m",
                                       "grade_percent", "max_ground_difference_m", "survey_input_count")
            if k in comparison
        }
    return result


def skill():
    return {
        key: (SKILL_DIR / name).read_text(encoding="utf-8")
        for key, name in (("skill", "SKILL.md"), ("prompt", "system-prompt.md"))
    }


def _text(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\0" in value:
        raise ValueError(f"{label}须为 1–{maximum:,} 个字符。")
    return value


def _workdir(library, ident):
    folder = library.output / ident / "workspace"
    if folder.resolve() != folder:
        raise ValueError("工程工作文件夹已被移动。")
    return folder


def _file(library, ident, key, *, write=False):
    _text(key, "工程文件名", 120)
    if not write and key in ARTIFACTS:
        return library.file(ident, ARTIFACTS[key])
    prefix, sep, name = key.partition("/")
    item = PureWindowsPath(name)
    if (
        prefix != "work"
        or not sep
        or not re.fullmatch(r"[\w\-][\w .\-]{0,95}", name)
        or name.endswith((" ", "."))
        or item.is_reserved()
        or item.suffix.lower() not in TEXT_TYPES
    ):
        raise ValueError("工作文件请使用 work/文件名，支持 Markdown、文本、JSON、GeoJSON 和 CSV。")
    path = _workdir(library, ident) / name
    if path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError("工作文件路径无效。")
    return path


def _files(library, ident):
    folder = _workdir(library, ident)
    candidates = list(ARTIFACTS)
    if folder.is_dir():
        candidates.extend("work/" + p.name for p in folder.iterdir() if p.suffix.lower() in TEXT_TYPES)
    found = []
    for key in sorted(candidates):
        try:
            path = _file(library, ident, key)
            found.append({"path": key, "size": path.stat().st_size})
        except (ValueError, OSError):
            continue
    return found


def _excerpt(path, key, limit):
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    return {"path": key, "excerpt": raw[:limit].decode("utf-8-sig", errors="replace"), "truncated": len(raw) > limit}


def _changed_fields(old, new, prefix=""):
    changes = []
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        name = prefix + key
        if key == "settings" and isinstance(after, dict):
            changes.extend(_changed_fields(before if isinstance(before, dict) else {}, after, name + "."))
        elif before != after:
            changes.append({"field": name, "before": before, "after": after})
    return changes


def _job_summary(job):
    return {**{k: job[k] for k in ("id", "status", "progress", "stage", "error", "queue_position") if k in job},
            "files": [f["name"] for f in job.get("files", [])]}


def _draft_response(text):
    text = text.strip()
    fence = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", text, re.DOTALL | re.IGNORECASE)
    try:
        data = json.loads(fence[1] if fence else text)
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise RequestError(502, "模型回复缺少有效的 JSON 方案，请再试一次或更换模型。") from None


def _original(path):
    if not path.exists():
        return None
    if path.stat().st_size > 256 * 1024:
        raise ValueError("此工作文件大于 256 KiB，请使用一个新文件名。")
    return path.read_bytes()


def _digest(data):
    return sha256(data).hexdigest() if data is not None else None


class Assistant:
    def __init__(self, studio, settings_dir):
        self.studio = studio
        self.library = studio.jobs.library
        self.connection = Connection(settings_dir / "ai-connection.json")
        self.preferences = Preferences(settings_dir / "preferences.json")
        self.pending = {}
        self.lock = Lock()

    def context(self, ident):
        project = self.library.writable(ident)
        jobs = [row for row in self.studio.jobs.list() if row.get("project_id") == ident]
        return {"id": ident, "name": project["name"], "status": project["status"], "recipe": project["request"],
                "scene": _scene_summary(project["scene"]),
                "files": _files(self.library, ident), "outputs": project["files"],
                "last_job": _job_summary(self.studio.jobs.get(jobs[-1]["id"])) if jobs else None}

    def _validate(self, action, project):
        from .server import _fields

        if not isinstance(action, dict):
            raise ValueError("方案包含无效操作。")
        kind = action.get("type")
        if kind == "write_file":
            _fields(action, ("type", "path", "content"), ("path", "content"))
            if not project:
                raise ValueError("写入工作文件需要选择一个本地工程。")
            path = _file(self.library, project["id"], action["path"], write=True)
            content = _text(action["content"], "文件内容", 32000)
            if path.suffix.lower() in (".json", ".geojson"):
                json.loads(content)
            return _digest(_original(path))
        if kind in ("save_draft", "build"):
            _fields(action, ("type", "name", "recipe"), ("recipe",))
            recipe = action["recipe"]
            if not isinstance(recipe, dict) or "project_id" in recipe or "revision_token" in recipe:
                raise ValueError("本地工作台决定目标工程，请在方案中提供建模参数。")
            if "name" in action:
                project_name(action["name"])
            self.studio.build(recipe, validate_only=True)
        elif kind == "scatter":
            _fields(action, ("type", "density", "distribution"), ("density", "distribution"))
            if not project or not project["has_project"]:
                raise ValueError("批量布置植被需要选中已构建的工程。")
            from ..backend.scenery import validate_scatter

            validate_scatter(action["density"], action["distribution"])
        else:
            raise ValueError("此 AI 操作不受工作台支持。")
        return None

    def plan(self, body):
        instruction = _text(body["instruction"], "操作要求", 4000)
        project = self.library.writable(body["project_id"]) if body.get("project_id") else None
        recipe = body.get("recipe") or (project or {}).get("request") or {}
        survey = None
        if isinstance(recipe,dict) and isinstance(recipe.get("settings"),dict):
            recipe = {**recipe,"settings":dict(recipe["settings"])}
            survey = recipe["settings"].pop("survey",None)
        if not isinstance(recipe, dict) or len(json.dumps(recipe)) > 32000:
            raise ValueError("当前建模配方无效。")
        selected = body.get("files", [])
        if not isinstance(selected, list) or len(selected) > 6 or (selected and not project):
            raise ValueError("请选择当前工程里最多六个文本文件。")
        excerpts = []
        for key in selected:
            path = _file(self.library, project["id"], key)
            excerpts.append(_excerpt(path, key, 8192))
        context = {
            "instruction": instruction,
            "project": project["name"] if project else None,
            "recipe": {k: v for k, v in recipe.items() if k not in ("revision_token", "project_id")},
            "selected_file_data": excerpts,
        }
        if survey:
            context["local_observations"] = {"count":len(survey),"retained_locally":True}
        if project:
            context["scene"] = _scene_summary(project["scene"])
            context["outputs"] = [f["name"] for f in project["files"]]
        if body.get("job_id"):
            result = self.studio.jobs.get(_text(body["job_id"], "任务编号", 64))
            if not project or result.get("project_id") != project["id"]:
                raise ValueError("只能读取所选工程的构建结果。")
            context["build_result"] = _job_summary(result)
        history = body.get("history", [])
        if not isinstance(history, list) or len(history) > 6:
            raise ValueError("可附带最近六条本工程对话。")
        dialogue = []
        for item in history:
            if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
                raise ValueError("对话上下文无效。")
            dialogue.append({"role": item["role"], "content": _text(item.get("content"), "上文", 4000)})
        if dialogue:
            context["recent_dialogue"] = dialogue
        spec = skill()
        snapshot = self.connection.snapshot()
        reply = self.connection.chat(
            snapshot,
            [
                {"role": "system", "content": spec["prompt"] + "\n\n" + spec["skill"]},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False, allow_nan=False)},
            ],
        )
        result = _draft_response(reply)
        message = _text(result.get("message"), "方案说明", 4000)
        actions = result.get("actions", [])
        if not isinstance(actions, list) or len(actions) > 8:
            raise ValueError("每次最多提交八项修改。")
        if any(not isinstance(a, dict) or not isinstance(a.get("type"), str) for a in actions):
            raise ValueError("方案包含无效操作。")
        # A build/draft is the final commit. File edits can be rolled back if it fails to start.
        writes = [a for a in actions if a["type"] == "write_file"]
        if len(actions) - len(writes) > 1 or (
            len(writes) < len(actions) and actions[-1]["type"] == "write_file"
        ):
            raise ValueError("同一方案可写多个文件，并在最后保存草稿、构建或重铺植被一次。")
        if survey:
            recipe["settings"]["survey"] = survey
            for action in actions:
                if action["type"] in ("build","save_draft") and isinstance(action.get("recipe"),dict):
                    settings = action["recipe"].setdefault("settings",{})
                    if isinstance(settings,dict):
                        settings["survey"] = survey
        stamps = [self._validate(a, project) for a in actions]
        if len({a["path"].casefold() for a in writes}) != len(writes):
            raise ValueError("同一方案不能重复写入同一个文件。")
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if monotonic() - v["time"] < 900}
            if len(self.pending) >= 32:
                self.pending.pop(next(iter(self.pending)))
            ident = uuid4().hex
            self.pending[ident] = {
                "time": monotonic(),
                "project": project["id"] if project else None,
                "token": project["revision_token"] if project else None,
                "connection": snapshot[3],
                "actions": actions,
                "stamps": stamps,
            }
        changes = []
        for action, stamp in zip(actions, stamps):
            if action["type"] == "write_file":
                path = _file(self.library, project["id"], action["path"], write=True)
                before = _excerpt(path, action["path"], 4096)["excerpt"] if stamp else None
                changes.append({"file": action["path"], "before": before, "after": action["content"][:4096]})
            elif action["type"] in ("build", "save_draft"):
                baseline = {k: v for k, v in recipe.items() if k not in ("revision_token", "project_id")}
                changes.extend(_changed_fields(baseline, action["recipe"]))
            else:
                for key in ("density", "distribution"):
                    old = project["scene"].get("vegetation_" + key)
                    if old != action[key]:
                        changes.append({"field": "settings.vegetation_" + key, "before": old, "after": action[key]})
        return {"id": ident, "message": message, "actions": actions, "changes": changes}

    def apply(self, ident):
        if not isinstance(ident, str):
            raise ValueError("方案编号无效。")
        with self.lock, self.library.scan_lock:
            plan = self.pending.pop(ident, None)
            if (
                not plan
                or monotonic() - plan["time"] > 900
                or plan["connection"] != self.connection.revision
            ):
                raise RequestError(409, "方案已过期或已应用，请重新生成。")
            project = self.library.writable(plan["project"]) if plan["project"] else None
            if project and project["revision_token"] != plan["token"]:
                raise RequestError(409, "工程内容已更新，请重新生成方案。")
            for action, stamp in zip(plan["actions"], plan["stamps"]):
                if self._validate(action, project) != stamp:
                    raise RequestError(409, "目标文件已被修改，请重新生成方案。")
            results, previous = [], []
            job = None
            try:
                for action in plan["actions"]:
                    kind = action["type"]
                    if kind == "write_file":
                        path = _file(self.library, project["id"], action["path"], write=True)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        previous.append((path, _original(path)))
                        atomic_write(path, action["content"].encode("utf-8"))
                        results.append({"type": kind, "path": action["path"]})
                    elif kind == "save_draft":
                        recipe = action["recipe"]
                        draft = self.library.draft(
                            action.get("name") or recipe.get("name") or "AI 工程草稿",
                            recipe,
                            project["id"] if project and project["status"] == "draft" else None,
                        )
                        results.append({"type": kind, "project_id": draft["id"]})
                    else:
                        if kind == "scatter":
                            job = submit_plants(
                                self.studio,
                                project["id"],
                                {
                                    "scatter": {k: action[k] for k in ("density", "distribution")},
                                    "revision_token": plan["token"],
                                },
                            )
                        else:
                            target = (
                                {"project_id": project["id"], "revision_token": plan["token"]}
                                if project
                                else {}
                            )
                            job = self.studio.build({**action["recipe"], **target})
                        results.append({"type": kind, "job": job})
            except Exception:
                for path, old in reversed(previous):
                    if old is None:
                        path.unlink(missing_ok=True)
                    else:
                        atomic_write(path, old)
                raise
            return {
                "results": results,
                "job": job,
                "message": "建模任务已提交。" if job else "已应用到本机工程。",
            }


def handle(handler, path, query, writing):
    from .server import _fields, _open_folder

    if path not in (
        "/api/preferences",
        "/api/recipe/validate",
        "/api/ai/skill",
        "/api/ai/config",
        "/api/ai/models",
        "/api/ai/context",
        "/api/ai/file",
        "/api/ai/test",
        "/api/ai/files",
        "/api/ai/open-workspace",
        "/api/ai/plan",
        "/api/ai/apply",
    ):
        return False
    studio = handler.server.studio
    ai = studio.assistant
    if not writing:
        if path == "/api/preferences":
            value = ai.preferences.get()
        elif path == "/api/ai/config":
            value = ai.connection.get()
        elif path == "/api/ai/skill":
            value = skill()
        elif path in ("/api/ai/context", "/api/ai/file"):
            fields = parse_qs(query, strict_parsing=True, max_num_fields=2)
            ident = fields.get("project_id", [""])[0]
            if path.endswith("/context"):
                value = ai.context(ident)
            else:
                project = ai.library.writable(ident)
                key = fields.get("path", [""])[0]
                value = _excerpt(_file(ai.library, project["id"], key), key, 32768)
        elif path == "/api/ai/files":
            fields = parse_qs(query, strict_parsing=True, max_num_fields=1)
            project = ai.library.writable(fields.get("project_id", [""])[0])
            value = {"files": _files(ai.library, project["id"])}
        else:
            raise RequestError(405, "请提交这项操作。")
    else:
        body = handler._json_body(1024 * 1024)
        if path == "/api/preferences":
            value = ai.preferences.set(_fields(body, ("mode", "theme")))
        elif path == "/api/recipe/validate":
            _fields(body, ("code", "recipe"))
            recipe = (
                compile_recipe(body["code"], body.get("recipe")) if "code" in body else body.get("recipe")
            )
            value = studio.build(recipe, validate_only=True)
        elif path == "/api/ai/config":
            value = ai.connection.set(
                _fields(body, ("provider", "base_url", "model", "api_key", "remember"))
            )
        elif path == "/api/ai/test":
            _fields(body, ())
            ai.connection.chat(
                ai.connection.snapshot(), [{"role": "user", "content": "Connection test. Reply OK."}]
            )
            value = {"ok": True, "message": "连接成功，所选模型已回复。"}
        elif path == "/api/ai/models":
            _fields(body, ())
            value = {"models": ai.connection.models()}
        elif path == "/api/ai/open-workspace":
            _fields(body, ("project_id",), ("project_id",))
            project = ai.library.writable(body["project_id"])
            folder = _workdir(ai.library, project["id"])
            folder.mkdir(parents=True, exist_ok=True)
            _open_folder(folder)
            value = {"opened": True}
        elif path == "/api/ai/plan":
            value = ai.plan(
                _fields(body, ("project_id", "instruction", "files", "recipe", "job_id", "history"), ("instruction",))
            )
        elif path == "/api/ai/apply":
            _fields(body, ("id",), ("id",))
            value = ai.apply(body["id"])
        else:
            raise RequestError(405, "请读取这项资源。")
    handler._json(200, value)
    return True
