"""Durable manifests and completion checkpoints for the standard Comfy queue."""

import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from .folder_batch import NODE_ID, folder_lines, image_manifest, parse_queue_item

ROUTE = "/ll-nodes/folder-images/batches"


def dependencies(prompt, targets):
    found, todo = set(), list(targets)
    while todo:
        key = todo.pop()
        if key in found or key not in prompt:
            continue
        found.add(key)
        for value in prompt[key]["inputs"].values():
            if (isinstance(value, (list, tuple)) and len(value) == 2
                    and isinstance(value[0], str) and type(value[1]) is int):
                todo.append(value[0])
    return found


def output_options(prompt, loader, classes):
    if (not isinstance(prompt, dict) or not isinstance(loader, str)
            or len(prompt) > 4096
            or any(not isinstance(node, dict) or not isinstance(node.get("inputs"), dict)
                   or not isinstance(node.get("class_type"), str) for node in prompt.values())
            or prompt.get(loader, {}).get("class_type") != NODE_ID):
        raise ValueError("当前工作流没有可用的文件夹队列节点。")
    return [{"id": key, "type": node["class_type"]} for key, node in prompt.items()
            if getattr(classes.get(node["class_type"]), "OUTPUT_NODE", False) is True
            and loader in dependencies(prompt, [key])]


def batch_prompt(prompt, loader, targets):
    ids = dependencies(prompt, targets)
    snapshot = {key: node for key, node in prompt.items() if key in ids}
    source = snapshot[loader]
    inputs = dict(source["inputs"])
    inputs.pop("queue_item", None)
    inputs.pop("sort_order", None)
    snapshot[loader] = {**source, "inputs": inputs}
    return snapshot


def queue_info(item):
    """Return only tracked batch information; never store prompts or credentials."""
    try:
        prompt, targets = item[2], item[4]
        for node in prompt.values():
            if node.get("class_type") != NODE_ID:
                continue
            index, name, ordinal, run = parse_queue_item(node["inputs"].get("queue_item", ""))
            if run:
                return run, index, name, ordinal, {str(key) for key in targets}
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        pass
    return None


class BatchLedger:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.leases = {}

    def read(self, name):
        try:
            return json.loads((self.path / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def write(self, name, payload):
        self.path.mkdir(parents=True, exist_ok=True)
        tmp = self.path / (uuid4().hex + ".tmp")
        try:
            with tmp.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path / name)
        finally:
            tmp.unlink(missing_ok=True)

    def plan(self, prompt, loader, targets, sort_order, resume, live, preview_key=None):
        snapshot = batch_prompt(prompt, loader, targets)
        fingerprint = hashlib.sha256(json.dumps([loader, sorted(targets), snapshot], sort_keys=True,
                                                  separators=(",", ":")).encode()).hexdigest()
        now = time.monotonic()
        with self.lock:
            self.leases = {key: item for key, item in self.leases.items() if item[1] > now}
            if fingerprint in self.leases:
                raise ValueError("此批次正在另一个窗口提交，请稍后再试。")
            if callable(live):
                live = live()
            last = self.read("latest-" + fingerprint + ".json")
            old_run = last["run"] if last else None
            if resume:
                if old_run is None or not (run := self.read(old_run + ".json")):
                    raise ValueError("没有匹配的续跑记录。请选择原输出分支和原工作流参数，或开始新批次。")
            else:
                if old_run and any(entry[0] == old_run for entry in live):
                    raise ValueError("上一批仍有正在运行或待执行的图片。请选择续跑，或等队列处理完成。")
                inputs = prompt[loader]["inputs"]
                manifest = image_manifest(inputs.get("folders"), sort_order)
                if preview_key is not None and preview_key != manifest["preview_key"]:
                    raise ValueError("目录内容或排序已变化，请关闭并重新打开预览。")
                rows = [[folder, filename] for folder, names in enumerate(manifest["groups"]) for filename in names]
                run_id = uuid4().hex
                run = {"run": run_id, "sort": sort_order, "folders": folder_lines(inputs["folders"]),
                       "rows": rows, "targets": targets, "done": {}}
                self.write(run_id + ".json", run)
                self.write("latest-" + fingerprint + ".json", {"run": run_id})
            pending = {entry[3] for entry in live if entry[0] == run["run"]}
            jobs, completed = [], 0
            for ordinal, (folder, filename) in enumerate(run["rows"], 1):
                done = set(run["done"].get(str(ordinal), []))
                missing = [key for key in run["targets"] if key not in done]
                if not missing:
                    completed += 1
                elif ordinal not in pending:
                    jobs.append({"item": [folder, filename, ordinal, run["run"]], "targets": missing})
            lease = uuid4().hex
            if jobs:
                self.leases[fingerprint] = (lease, now + 180)
            return {"scope": fingerprint, "lease": lease, "jobs": jobs, "total": len(run["rows"]),
                    "complete": completed, "pending": len(pending), "sort_order": run["sort"]}

    def release(self, scope, lease):
        with self.lock:
            if isinstance(scope, str) and self.leases.get(scope, (None,))[0] == lease:
                self.leases.pop(scope, None)

    def record(self, info, history_result, status):
        if not info or status is None:
            return
        run_id, folder, filename, ordinal, targets = info
        if status.completed and status.status_str == "success":
            complete = targets
        else:
            ui = (history_result or {}).get("outputs", {})
            complete = {str(key) for key, output in ui.items() if output}
            for event, data in status.messages:
                if event in ("execution_error", "execution_interrupted"):
                    complete.update(str(key) for key in data.get("executed", []))
            complete &= targets
        if not complete:
            return
        with self.lock:
            run = self.read(run_id + ".json")
            if not run or not 1 <= ordinal <= len(run["rows"]) or run["rows"][ordinal - 1] != [folder, filename]:
                return
            old = set(run["done"].get(str(ordinal), []))
            updated = old | (complete & set(run["targets"]))
            if updated != old:
                run["done"][str(ordinal)] = sorted(updated)
                self.write(run_id + ".json", run)


def register_batch_routes():
    try:
        from server import PromptServer
    except ImportError:
        return
    server = getattr(PromptServer, "instance", None)
    if server is None or getattr(server, "_ll_folder_resume_registered", False):
        return
    from aiohttp import web
    import folder_paths
    import nodes

    queue = server.prompt_queue
    ledger = BatchLedger(Path(folder_paths.get_user_directory()) / "ll-folder-batches")
    original_done = queue.task_done

    def task_done(item_id, history_result, status=None, *args, **kwargs):
        try:
            with queue.mutex:
                item = queue.currently_running.get(item_id)
            if item is not None:
                ledger.record(queue_info(item), history_result, status)
        except Exception:
            logging.exception("LL 文件夹图片队列：无法写入续跑记录。")
        return original_done(item_id, history_result, status, *args, **kwargs)

    queue.task_done = task_done

    @server.routes.post(ROUTE)
    async def batch(request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("批次请求无效。")
            action = body.get("action")
            if action == "release":
                ledger.release(body.get("scope"), body.get("lease"))
                return web.json_response({"ok": True})
            prompt, loader = body.get("prompt"), body.get("loader")
            options = output_options(prompt, loader, nodes.NODE_CLASS_MAPPINGS)
            if action == "outputs":
                return web.json_response({"outputs": options})
            targets = body.get("targets")
            allowed = {entry["id"] for entry in options}
            if (action not in ("start", "resume") or not isinstance(targets, list) or not targets
                    or any(not isinstance(key, str) or key not in allowed for key in targets)):
                raise ValueError("请选择与文件夹队列相连的输出节点。")
            def live():
                get_queue = getattr(queue, "get_current_queue_volatile", queue.get_current_queue)
                running, waiting = get_queue()
                return [info for item in (*running, *waiting) if (info := queue_info(item)) is not None]
            result = await asyncio.to_thread(ledger.plan, prompt, loader, list(dict.fromkeys(targets)),
                                             body.get("sort_order", "name_asc"), action == "resume", live,
                                             body.get("preview_key"))
            return web.json_response(result)
        except (ValueError, OSError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    server._ll_folder_resume_registered = True
