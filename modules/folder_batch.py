"""Read one image per workflow execution; enumerate paths for the browser queue."""

import asyncio
import gc
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re


NODE_ID = "LLFolderImageQueue"
MANIFEST_ROUTE = "/ll-nodes/folder-images/manifest"
ROOTS_ENV = "LL_IMAGE_FOLDER_ROOTS"
EXTENSIONS = {".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
MAX_FOLDERS = 32
MAX_IMAGES = 500
MAX_SCAN_ENTRIES = 50_000
MAX_IMAGE_PIXELS = 64_000_000
SORT_ORDERS = ("name_asc", "name_desc", "modified_asc", "modified_desc")


def folder_lines(folders):
    if not isinstance(folders, str) or len(folders) > 32768 or "\0" in folders:
        raise ValueError("文件夹列表无效或过长。")
    paths = []
    for line in folders.splitlines():
        line = line.strip()
        if len(line) >= 2 and line[0] == line[-1] and line[0] in ('"', "'"):
            line = line[1:-1]
        if line:
            paths.append(line)
    if not paths or len(paths) > MAX_FOLDERS:
        raise ValueError(f"每行填写一个文件夹，支持 1～{MAX_FOLDERS} 个。")
    return paths


def approved_roots():
    import folder_paths

    primary = Path(folder_paths.get_input_directory()).resolve(strict=True)
    roots = [primary]
    for entry in os.environ.get(ROOTS_ENV, "").split(os.pathsep):
        root = Path(entry.strip().strip('"'))
        if entry.strip() and root.is_absolute():
            roots.append(root.resolve())
    return primary, roots


def resolve_folder(value, index, primary, roots):
    path = Path(value)
    if not path.is_absolute():
        path = primary / path
    path = Path(os.path.abspath(path))
    if not any(path.is_relative_to(root) for root in roots):
        raise ValueError(f"第 {index + 1} 个文件夹不在 ComfyUI 输入目录或 {ROOTS_ENV} 白名单下。")
    try:
        resolved = path.resolve(strict=True)
        if resolved.is_dir() and any(resolved.is_relative_to(root) for root in roots):
            return resolved
    except (OSError, RuntimeError):
        pass
    raise ValueError(f"第 {index + 1} 个文件夹不存在、不可访问或链接到了允许范围之外。")


def natural_key(name):
    return tuple(int(part) if i % 2 else part
                 for i, part in enumerate(re.split(r"([0-9]+)", name.casefold()))), name


def is_image_name(name):
    return (bool(name) and not any(ch in name for ch in ("/", "\\", ":", "\0"))
            and Path(name).suffix.casefold() in EXTENSIONS)


def image_manifest(folders, sort_order="name_asc"):
    if sort_order not in SORT_ORDERS:
        raise ValueError("排序方式无效。")
    primary, roots = approved_roots()
    groups, total, scanned = [], 0, 0
    for i, value in enumerate(folder_lines(folders)):
        path = resolve_folder(value, i, primary, roots)
        files = []
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    scanned += 1
                    if scanned > MAX_SCAN_ENTRIES:
                        raise ValueError("目录项过多，请将待处理图片放进更小的文件夹。")
                    if is_image_name(entry.name) and entry.is_file(follow_symlinks=False):
                        timestamp = entry.stat(follow_symlinks=False).st_mtime_ns if sort_order.startswith("modified") else 0
                        files.append((entry.name, timestamp))
                        total += 1
                        if total > MAX_IMAGES:
                            raise ValueError(f"单次最多排队 {MAX_IMAGES} 张图，请拆分提交。")
        except OSError:
            raise ValueError(f"无法读取第 {i + 1} 个文件夹。") from None
        if sort_order.startswith("modified"):
            files.sort(key=lambda item: ((-1 if sort_order == "modified_desc" else 1) * item[1], natural_key(item[0])))
        else:
            files.sort(key=lambda item: natural_key(item[0]), reverse=sort_order == "name_desc")
        groups.append([name for name, _ in files])
    if not total:
        raise ValueError("文件夹中没有可处理的图片；只读取当前层。")
    key = sha256(json.dumps([sort_order, groups], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {"groups": groups, "total": total, "preview_key": key}


def parse_queue_item(selection):
    try:
        if not isinstance(selection, str) or len(selection) > 4096:
            raise ValueError()
        item = json.loads(selection)
        if not isinstance(item, list) or len(item) not in (3, 4):
            raise ValueError()
        index, name, ordinal = item[:3]
        run = item[3] if len(item) == 4 else None
        if (type(index) is not int or not isinstance(name, str) or not is_image_name(name)
                or type(ordinal) is not int or not 1 <= ordinal <= MAX_IMAGES
                or run is not None and (not isinstance(run, str) or not re.fullmatch(r"[0-9a-f]{32}", run))):
            raise ValueError()
        return index, name, ordinal, run
    except (ValueError, TypeError):
        raise ValueError("图片队列项无效，请重新从节点排队。") from None


def selected_file(folders, selection, sort_order="name_asc"):
    ordinal = 1
    if not selection:
        groups = image_manifest(folders, sort_order)["groups"]
        index, name = next((i, files[0]) for i, files in enumerate(groups) if files)
    else:
        index, name, ordinal, _ = parse_queue_item(selection)
    values = folder_lines(folders)
    if not 0 <= index < len(values):
        raise ValueError("图片不属于当前文件夹队列或格式不受支持。")
    primary, roots = approved_roots()
    directory = resolve_folder(values[index], index, primary, roots)
    path = directory / name
    try:
        if not path.is_symlink() and path.is_file() and path.resolve(strict=True).parent == directory:
            return path, ordinal
    except (OSError, RuntimeError):
        pass
    raise ValueError(f"第 {index + 1} 个文件夹的图片「{name}」已移动、删除或不是普通文件。")


def decode_image(path):
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(path) as source:
        if source.width * source.height > MAX_IMAGE_PIXELS:
            raise ValueError("图片超过 6400 万像素。")
        # An animated file is still a single queue item, represented by frame one.
        image = ImageOps.exif_transpose(source)
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        rgba = image.convert("RGBA") if has_alpha else None
        if image.mode.startswith("I;16"):
            gray = np.array(image, dtype=np.float32) / 65535
            rgb = np.repeat(gray[..., None], 3, axis=-1)
        else:
            rgb = np.array((rgba if rgba is not None else image).convert("RGB"), dtype=np.float32) / 255
        mask = (1 - np.array(rgba.getchannel("A"), dtype=np.float32) / 255
                if rgba is not None else np.zeros((image.height, image.width), dtype=np.float32))
    return rgb, mask


class FolderImageQueue:
    CATEGORY = "LL 节点库/图像工具/图像输入"
    DESCRIPTION = "输入 ComfyUI 本机文件夹，每行一个。点击「整批排队」逐张运行；首张及之后每隔指定张数，在读图前清理显存。"
    FUNCTION = "load_image"
    RETURN_TYPES = ("IMAGE", "MASK", "STRING")
    RETURN_NAMES = ("image", "mask", "filename")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "folders": ("STRING", {"default": "", "multiline": True,
                    "tooltip": "每行一个文件夹。相对路径从 ComfyUI 的输入目录起算；外部绝对路径须在 LL_IMAGE_FOLDER_ROOTS 中授权。"}),
                "cleanup_interval": ("INT", {"default": 5, "min": 1, "max": 5,
                    "tooltip": "首张总是先清理显存。设为 1 每张都清理；设为 2 在第 1、3、5 张前清理。跨文件夹连续计数。"}),
            },
            "optional": {"queue_item": ("STRING", {"default": "", "advanced": True,
                "tooltip": "由节点的整批排队按钮填写；留空时普通运行只读取首张。"}),
                "sort_order": (list(SORT_ORDERS), {"default": "name_asc",
                    "tooltip": "仅改变每个文件夹内的顺序，多个文件夹仍按列表从上到下。"})},
        }

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        # Force the cleanup and the disk read on every prompt, including duplicates.
        return float("nan")

    def load_image(self, folders, cleanup_interval=5, queue_item="", sort_order="name_asc"):
        import torch
        from comfy import model_management

        if type(cleanup_interval) is not int or not 1 <= cleanup_interval <= 5:
            raise ValueError("显存清理间隔须为 1～5 张。")
        path, ordinal = selected_file(folders, queue_item, sort_order)
        if (ordinal - 1) % cleanup_interval == 0:
            model_management.throw_exception_if_processing_interrupted()
            model_management.unload_all_models()
            gc.collect()
            model_management.soft_empty_cache()
            logging.info("[LL 文件夹图片队列] 已在第 %d 张读图前完成显存清理。", ordinal)
        model_management.throw_exception_if_processing_interrupted()
        try:
            rgb, mask = decode_image(path)
        except (OSError, ValueError) as exc:
            raise ValueError(f"无法读取图片「{path.name}」：{exc}") from exc
        return (torch.from_numpy(rgb).unsqueeze(0), torch.from_numpy(mask).unsqueeze(0), path.stem)


def register_manifest_route():
    try:
        from server import PromptServer
    except ImportError:
        return
    server = getattr(PromptServer, "instance", None)
    if server is None or getattr(server, "_ll_folder_image_manifest_registered", False):
        return
    from aiohttp import web

    @server.routes.post(MANIFEST_ROUTE)
    async def manifest(request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("目录请求格式无效。")
            result = await asyncio.to_thread(image_manifest, body.get("folders"), body.get("sort_order", "name_asc"))
            return web.json_response(result)
        except (ValueError, OSError, RuntimeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

    server._ll_folder_image_manifest_registered = True
