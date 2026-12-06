"""SaveImage wrapper with task-local source naming and a server folder picker."""

import asyncio
from hashlib import sha256
import logging
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

from .folder_batch import NODE_ID as FOLDER_QUEUE, natural_key, selected_file

NODE_ID = "LLSaveImageNamed"
DIRECTORY_ROUTE = "/ll-nodes/named-save/directories"
SAVE_ROOTS_ENV = "LL_IMAGE_SAVE_ROOTS"
LOADERS = {"LoadImage", "LoadImageOutput"}
EXTENSIONS = {".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".avif", ".heic", ".heif", ".exr"}
ORDINAL = re.compile(r"(?:image|images|inputimage|sourceimage|referenceimage|refimage|reference|img)([0-9]+|[ab])$")
PRIMARY = ("mainimage", "baseimage", "inputimage", "sourceimage", "image", "images", "pixels", "destination")
RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.IGNORECASE)
BAD_SEGMENT = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def stem(value, source_file=False):
    if not isinstance(value, str):
        return ""
    value = re.sub(r" \[(?:input|output|temp)\]$", "", value.strip())
    value = value.replace("\\", "/").rsplit("/", 1)[-1]
    suffix = Path(value).suffix
    if suffix and (source_file or suffix.casefold() in EXTENSIONS):
        value = value[:-len(suffix)]
    value = BAD_SEGMENT.sub("_", value).replace("%", "_").strip(" .")
    if RESERVED.match(value):
        value = "_" + value
    # Limit by bytes to fit common filesystems even for multibyte names.
    return value.encode("utf-8", errors="ignore")[:180].decode("utf-8", errors="ignore").rstrip(" .")


def source_stem(prompt, unique_id):
    """Trace only prompt links. An unmarked fork with several names is ambiguous."""
    if not isinstance(prompt, dict):
        return ""
    memo, visiting = {}, set()
    budget = 4096

    def link_id(value):
        if (isinstance(value, (list, tuple)) and len(value) == 2
                and type(value[0]) in (str, int) and type(value[1]) is int and str(value[0]) in prompt):
            return str(value[0])
        return None

    def trace(identifier, depth):
        nonlocal budget
        if identifier is None or identifier in visiting or depth > 160 or budget <= 0:
            return frozenset()
        if identifier in memo:
            return memo[identifier]
        budget -= 1
        visiting.add(identifier)
        try:
            names = visit(prompt.get(identifier), depth)
            memo[identifier] = names
            return names
        finally:
            visiting.remove(identifier)

    def visit(node, depth):
        if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
            return frozenset()
        inputs, kind = node["inputs"], node.get("class_type")
        if kind in LOADERS:
            name = stem(inputs.get("image"), source_file=True)
            return frozenset([name]) if name else frozenset()
        if kind == FOLDER_QUEUE:
            # The queue item pins the current image; an ordinary run uses the first.
            if not isinstance(inputs.get("folders"), str):
                return frozenset()
            try:
                path, _ = selected_file(inputs["folders"], inputs.get("queue_item", ""), inputs.get("sort_order", "name_asc"))
            except (OSError, ValueError, RuntimeError):
                return frozenset()
            name = stem(path.name, source_file=True)
            return frozenset([name]) if name else frozenset()
        incoming = [(key, link_id(value)) for key, value in inputs.items()]
        incoming = [(key, target) for key, target in incoming if target is not None]
        indexed, primary = [], []
        for key, target in incoming:
            normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
            # V3 Autogrow can flatten an image socket as e.g. images.image0.
            tail = re.sub(r"[^a-z0-9]", "", key.casefold().split(".")[-1])
            match = ORDINAL.fullmatch(tail)
            if match:
                label = match[1]
                order = {"a": 1, "b": 2}.get(label) if not label.isdecimal() else int(label[:12])
                indexed.append((order, key, target))
            elif normalized in PRIMARY:
                primary.append((PRIMARY.index(normalized), key, target))
        if indexed or primary:
            return trace(min(indexed or primary)[2], depth + 1)

        # Single source through an adapter with nonstandard socket names is safe.
        # Ignore ancillary model and masks; do not guess between unrelated branches.
        names = set()
        for key, target in incoming:
            if key.casefold() in {"model", "vae", "clip", "mask", "noise", "sigmas", "sampler"}:
                continue
            names.update(trace(target, depth + 1))
            if len(names) > 1:
                break
        return frozenset(names)

    node = prompt.get(str(unique_id), {})
    start = link_id(node.get("inputs", {}).get("images"))
    names = trace(start, 0)
    return next(iter(names)) if len(names) == 1 else ""


def save_roots():
    import folder_paths

    output = Path(folder_paths.get_output_directory()).resolve()
    roots = {"output": output}
    seen = {output}
    for entry in os.environ.get(SAVE_ROOTS_ENV, "").split(os.pathsep):
        path = Path(entry.strip().strip('"'))
        if not entry.strip() or not path.is_absolute():
            continue
        path = path.resolve()
        if path not in seen and path.is_dir():
            identifier = "local-" + sha256(os.fsencode(os.path.normcase(path))).hexdigest()[:20]
            roots[identifier] = path
            seen.add(path)
    return roots


def valid_segment(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 255
            and value == value.rstrip(" .") and not BAD_SEGMENT.search(value)
            and not RESERVED.match(value))


def resolve_directory(roots, root_id, relative, allow_missing_output=False):
    if not isinstance(root_id, str) or root_id not in roots:
        raise ValueError("保存位置不存在或未授权，请重新选择目录。")
    if not isinstance(relative, str) or len(relative) > 4096:
        raise ValueError("保存目录路径无效。")
    parts = relative.split("/") if relative else []
    if any(not valid_segment(part) for part in parts):
        raise ValueError("保存目录必须位于所选位置下。")
    root = roots[root_id]
    folder = root.joinpath(*parts).resolve()
    if not folder.is_relative_to(root):
        raise ValueError("保存目录指向允许范围之外。")
    if not folder.is_dir() and not (allow_missing_output and root_id == "output" and not parts and not folder.exists()):
        raise ValueError("保存目录不存在或不可访问，请重新选择。")
    return root, folder


def directory_listing(root_id, relative, new_name=None):
    roots = save_roots()
    _, folder = resolve_directory(roots, root_id, relative)
    if new_name is not None:
        if not valid_segment(new_name) or len(new_name.encode("utf-8")) > 255:
            raise ValueError("文件夹名称无效，只填写一级文件夹名。")
        created = folder / new_name
        created.mkdir()
        relative = f"{relative}/{new_name}" if relative else new_name
        _, folder = resolve_directory(roots, root_id, relative)
    with os.scandir(folder) as entries:
        dirs = []
        for i, entry in enumerate(entries):
            if i >= 50_000:
                raise ValueError("该目录的项目过多，请选择较小的输出根目录。")
            if valid_segment(entry.name) and entry.is_dir(follow_symlinks=False):
                dirs.append(entry.name)
    return {"roots": [{"id": key, "label": "ComfyUI output" if key == "output" else str(path)}
                      for key, path in roots.items()],
            "root": root_id, "path": relative, "directories": sorted(dirs, key=natural_key)}


def external_previews(result, root):
    """Use the official viewer for copies of files saved outside its output root."""
    import folder_paths

    preview_subfolder = "ll-named-save/" + uuid4().hex
    preview_dir = Path(folder_paths.get_temp_directory()) / preview_subfolder
    previews = []
    try:
        preview_dir.mkdir(parents=True)
        for item in result.get("ui", {}).get("images", []):
            try:
                src = root / item["subfolder"] / item["filename"]
                shutil.copyfile(src, preview_dir / item["filename"])
                previews.append({**item, "subfolder": preview_subfolder, "type": "temp"})
            except OSError:
                logging.warning("LL Save Image: external file saved, but a preview copy could not be created", exc_info=True)
    except OSError:
        logging.warning("LL Save Image: external files saved, but preview directory could not be created", exc_info=True)
    result.setdefault("ui", {})["images"] = previews


class SaveImageNamed:
    CATEGORY = "LL 节点库/图像工具/图像输出"
    DESCRIPTION = "沿用官方 PNG 保存与编号。用源图名作为前缀，或接入文件名来源。点击节点内「选择目录」指定输出位置。"
    FUNCTION = "save"
    OUTPUT_NODE = True
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("images",)

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"images": ("IMAGE",),
                         "directory": ("STRING", {"default": "output:", "tooltip": "用节点内目录选择器设置。"}),
                         "fallback_prefix": ("STRING", {"default": "ComfyUI", "tooltip": "找不到明确原图来源时使用。"}),
                         },
            "optional": {"source_filename": ("STRING", {"forceInput": True,
                          "tooltip": "优先使用此文件名。可接 LL 文件夹图片队列，或明确指定图一的文件名。"}),
                         },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO", "unique_id": "UNIQUE_ID"},
        }

    def save(self, images, directory="output:", fallback_prefix="ComfyUI", source_filename=None,
             prompt=None, extra_pnginfo=None, unique_id=None):
        from nodes import SaveImage

        if not isinstance(directory, str) or ":" not in directory:
            raise ValueError("保存目录值无效，请用目录选择器重新选择。")
        root_id, relative = directory.split(":", 1)
        roots = save_roots()
        root, folder = resolve_directory(roots, root_id, relative, allow_missing_output=True)
        name = stem(source_filename) or source_stem(prompt, unique_id) or stem(fallback_prefix) or "ComfyUI"
        saver = SaveImage()
        saver.output_dir = str(folder)
        result = saver.save_images(images, name, prompt, extra_pnginfo)
        if root_id == "output":
            # SaveImage's preview records are relative to its own output_dir.
            # Rebase onto the standard output root for ComfyUI's /view route.
            for item in result.get("ui", {}).get("images", []):
                path = folder.relative_to(root) / item.get("subfolder", "")
                item["subfolder"] = "" if path == Path(".") else path.as_posix()
        else:
            external_previews(result, folder)
        result["result"] = (images,)
        return result


def register_directory_routes():
    try:
        from server import PromptServer
    except ImportError:
        return
    server = getattr(PromptServer, "instance", None)
    if server is None or getattr(server, "_ll_named_save_registered", False):
        return
    from aiohttp import web

    @server.routes.get(DIRECTORY_ROUTE)
    async def browse(request):
        try:
            data = await asyncio.to_thread(directory_listing, request.query.get("root", "output"), request.query.get("path", ""))
            return web.json_response(data)
        except (OSError, ValueError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    @server.routes.post(DIRECTORY_ROUTE)
    async def create(request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get("name"), str):
                raise ValueError("新建文件夹请求无效。")
            data = await asyncio.to_thread(directory_listing, body.get("root"), body.get("path"), body["name"])
            return web.json_response(data)
        except FileExistsError:
            return web.json_response({"error": "同名文件或目录已存在，请点选现有目录或换个名称。"}, status=409)
        except (OSError, ValueError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    server._ll_named_save_registered = True
