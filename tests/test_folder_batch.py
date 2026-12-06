"""Exercise path boundaries, format handling and cleanup timing without a GPU."""

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image


module_path = Path(__file__).resolve().parents[1] / "modules" / "folder_batch.py"
spec = importlib.util.spec_from_file_location("ll_folder_batch_test", module_path)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


class FolderBatchTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.input = self.root / "input"
        self.input.mkdir()
        for name in ("甲", "乙", "empty"):
            (self.input / name).mkdir()
        self.mock_comfy = self.enterContext(patch.dict(sys.modules, {
            "folder_paths": SimpleNamespace(get_input_directory=lambda: str(self.input)),
        }))
        self.enterContext(patch.dict(os.environ, {batch.ROOTS_ENV: ""}))

    def write(self, relative, color=(70, 80, 90, 64)):
        path = self.input / relative
        Image.new("RGBA", (4, 3), color).save(path)
        return path

    def test_folder_order_natural_sort_non_recursive_and_video_skipped(self):
        for name in ("甲/4.png", "乙/10.png", "乙/2.png", "乙/1.png"):
            self.write(name)
        (self.input / "乙" / "note.mp4").touch()
        (self.input / "乙" / "nested").mkdir()
        self.write("乙/nested/0.png")
        folders = 'empty\n\n"乙"\n甲'
        result = batch.image_manifest(folders)
        self.assertEqual(result["groups"], [[], ["1.png", "2.png", "10.png"], ["4.png"]])
        self.assertEqual(result["total"], 4)
        self.assertEqual(batch.selected_file(folders, ""), (self.input / "乙" / "1.png", 1))
        self.assertEqual(batch.selected_file(folders, '[2, "4.png", 4]'), (self.input / "甲" / "4.png", 4))

    def test_sort_applies_per_folder_and_first_file_agrees(self):
        for name, second in [("甲/2.png", 60), ("甲/10.png", 30), ("乙/1.png", 90)]:
            path = self.write(name)
            os.utime(path, (second, second))
        folders = "甲\n乙"
        old_first = batch.image_manifest(folders, "modified_asc")
        new_first = batch.image_manifest(folders, "modified_desc")
        self.assertEqual(old_first["groups"], [["10.png", "2.png"], ["1.png"]])
        self.assertEqual(new_first["groups"], [["2.png", "10.png"], ["1.png"]])
        self.assertNotEqual(old_first["preview_key"], new_first["preview_key"])
        self.assertEqual(batch.selected_file(folders, "", "name_desc")[0].name, "10.png")

    def test_only_approved_roots_and_safe_leaf_names(self):
        outside = self.root / "outside"
        outside.mkdir()
        Image.new("RGB", (1, 1)).save(outside / "test.png")
        with self.assertRaisesRegex(ValueError, "白名单"):
            batch.image_manifest(str(outside))
        with self.assertRaisesRegex(ValueError, "白名单"):
            batch.image_manifest("../outside")
        link = self.input / "甲" / "link.png"
        try:
            link.symlink_to(outside / "test.png")
        except OSError:
            link = None  # Windows without symlink privileges
        with self.assertRaisesRegex(ValueError, "没有可处理"):
            batch.image_manifest("甲")
        if link:
            with self.assertRaisesRegex(ValueError, "普通文件"):
                batch.selected_file("甲", '[0, "link.png", 1]')
        with self.assertRaisesRegex(ValueError, "队列项无效"):
            batch.selected_file("甲", '[0, "../outside/test.png", 1]')
        with self.assertRaisesRegex(ValueError, "不属于"):
            batch.selected_file("甲", '[1, "test.png", 1]')
        with patch.dict(os.environ, {batch.ROOTS_ENV: str(outside)}):
            self.assertEqual(batch.image_manifest(str(outside))["groups"], [["test.png"]])

    def test_limit_and_missing_item_are_reported(self):
        self.write("甲/1.png")
        path = self.write("甲/2.png")
        with patch.object(batch, "MAX_IMAGES", 1), self.assertRaisesRegex(ValueError, "最多排队"):
            batch.image_manifest("甲")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "已移动、删除"):
            batch.selected_file("甲", '[0, "2.png", 2]')

    def test_rgba_first_frame_and_mask(self):
        path = self.write("甲/alpha.png")
        image, mask = batch.decode_image(path)
        self.assertEqual(image.shape, (3, 4, 3))
        self.assertEqual(mask.shape, (3, 4))
        self.assertAlmostEqual(float(mask[0, 0]), 191 / 255, places=6)
        gif = self.input / "甲" / "animated.gif"
        first = Image.new("RGB", (3, 2), "red")
        first.save(gif, save_all=True, append_images=[Image.new("RGB", (3, 2), "blue")], duration=100)
        image, mask = batch.decode_image(gif)
        self.assertEqual(tuple(image[0, 0]), (1, 0, 0))
        self.assertFalse(np.any(mask))

    def test_cleanup_cadence_precedes_decode_and_continues_between_folders(self):
        self.write("甲/1.png")
        self.write("乙/2.png")
        events = []
        manage = SimpleNamespace(
            throw_exception_if_processing_interrupted=lambda: None,
            unload_all_models=lambda: events.append("unload"),
            soft_empty_cache=lambda: events.append("empty"),
        )
        comfy = ModuleType("comfy")
        comfy.model_management = manage
        torch = SimpleNamespace(from_numpy=lambda array: SimpleNamespace(unsqueeze=lambda _: array[None]))
        original = batch.decode_image

        def decode(path):
            events.append(path.name)
            return original(path)

        with patch.dict(sys.modules, {"comfy": comfy, "torch": torch}), patch.object(batch, "decode_image", decode):
            loader = batch.FolderImageQueue()
            for ordinal in (1, 2):
                image, mask, filename = loader.load_image("甲", 1, json.dumps([0, "1.png", ordinal]))
                self.assertEqual((image.shape, mask.shape, filename), ((1, 3, 4, 3), (1, 3, 4), "1"))
            self.assertEqual(events, ["unload", "empty", "1.png"] * 2)
            events.clear()
            for ordinal, folder, name in [(1, 0, "1.png"), (2, 1, "2.png"), (3, 1, "2.png")]:
                loader.load_image("甲\n乙", 2, json.dumps([folder, name, ordinal]))
            self.assertEqual(events, ["unload", "empty", "1.png", "2.png", "unload", "empty", "2.png"])
            events.clear()
            for ordinal in (1, 2, 3, 4, 5, 6):
                loader.load_image("甲", queue_item=json.dumps([0, "1.png", ordinal]))
            self.assertEqual(events, ["unload", "empty"] + ["1.png"] * 5 + ["unload", "empty", "1.png"])
