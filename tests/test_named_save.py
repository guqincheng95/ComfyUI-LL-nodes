import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ll_named_save_test", ROOT / "__init__.py")
pkg = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pkg
spec.loader.exec_module(pkg)
from ll_named_save_test.modules import named_save as save


def node(class_type, **inputs):
    return {"class_type": class_type, "inputs": inputs}


class NamedSaveTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.base / "output"
        self.temp = self.base / "temp"
        self.input = self.base / "input"
        self.external = self.base / "Retouch"
        for path in (self.output, self.temp, self.input, self.external):
            path.mkdir()
        self.enterContext(patch.dict(sys.modules, {"folder_paths": SimpleNamespace(
            get_output_directory=lambda: str(self.output),
            get_input_directory=lambda: str(self.input),
            get_temp_directory=lambda: str(self.temp),
        )}))
        self.enterContext(patch.dict(os.environ, {save.SAVE_ROOTS_ENV: "", "LL_IMAGE_FOLDER_ROOTS": ""}))

    def test_current_selected_file_through_processing_not_unrelated_upload(self):
        prompt = {
            "1": node("LoadImage", image="team/原图.v2.webp"),
            "2": node("ImageScale", image=["1", 0]),
            "3": node("LoadImage", image="later_on_another_branch.jpg"),
            "4": node(save.NODE_ID, images=["2", 0]),
        }
        self.assertEqual(save.source_stem(prompt, "4"), "原图.v2")
        prompt["1"]["inputs"]["image"] = "新图.png [input]"
        self.assertEqual(save.source_stem(prompt, "4"), "新图")

    def test_first_slot_beats_input_order_and_shorter_second_route(self):
        prompt = {
            "1": node("LoadImage", image="图1.jpg"),
            "2": node("LoadImage", image="图2.png"),
            "3": node("Crop", image=["1", 0]),
            "4": node("ImageBatch", image2=["2", 0], image1=["3", 0]),
            "5": node(save.NODE_ID, images=["4", 0]),
        }
        self.assertEqual(save.source_stem(prompt, "5"), "图1")
        prompt["4"] = node("Autogrow", **{"images.image1": ["2", 0], "images.image0": ["3", 0]})
        self.assertEqual(save.source_stem(prompt, "5"), "图1")
        prompt["4"] = node("UnknownCombine", foreground=["2", 0], background=["3", 0])
        self.assertEqual(save.source_stem(prompt, "5"), "")

    def test_batch_selection_changes_on_each_task(self):
        (self.input / "batch").mkdir()
        for name in ("2.png", "10.png"):
            (self.input / "batch" / name).touch()
        prompt = {
            "1": node(save.FOLDER_QUEUE, folders="batch"),
            "2": node(save.NODE_ID, images=["1", 0]),
        }
        self.assertEqual(save.source_stem(prompt, "2"), "2")
        prompt["1"]["inputs"]["queue_item"] = json.dumps([0, "10.png", 2])
        self.assertEqual(save.source_stem(prompt, "2"), "10")

    def test_directory_creation_sort_and_boundaries(self):
        for name in ("batch10", "batch2"):
            (self.output / name).mkdir()
        listing = save.directory_listing("output", "")
        self.assertEqual(listing["directories"], ["batch2", "batch10"])
        self.assertEqual(save.directory_listing("output", "batch2", "新建")["path"], "batch2/新建")
        for relative in ("../Retouch", "batch2/..", "/etc", "D:/foo"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                save.directory_listing("output", relative)
        with self.assertRaises(ValueError):
            save.directory_listing("output", "", "foo/bar")
        shortcut = self.output / "shortcut"
        try:
            shortcut.symlink_to(self.external, target_is_directory=True)
        except OSError:
            return
        with self.assertRaisesRegex(ValueError, "范围之外"):
            save.directory_listing("output", "shortcut")
        self.assertNotIn("shortcut", save.directory_listing("output", "")["directories"])

    def test_stock_saver_receives_explicit_prefix_selected_folder_and_metadata(self):
        (self.output / "姓名 %width%").mkdir()
        images, metadata, captured = object(), {"workflow": {"nodes": []}}, []
        prompt = {"1": node("LoadImage", image="自动图名.png"), "2": node(save.NODE_ID, images=["1", 0])}

        class OfficialSaveImage:
            def save_images(self, data, prefix, graph, pnginfo):
                captured.append((self.output_dir, data, prefix, graph, pnginfo))
                filename = prefix + "_00001_.png"
                (Path(self.output_dir) / filename).write_bytes(b"canary")
                return {"ui": {"images": [{"filename": filename, "subfolder": "", "type": "output"}]}}

        with patch.dict(sys.modules, {"nodes": SimpleNamespace(SaveImage=OfficialSaveImage)}):
            saver = save.SaveImageNamed()
            result = saver.save(images, "output:姓名 %width%", "备用", "手动.v1.png",
                                prompt, metadata, "2")
            self.assertEqual(captured[0], (str(self.output / "姓名 %width%"), images, "手动.v1", prompt, metadata))
            self.assertEqual(result["ui"]["images"][0]["subfolder"], "姓名 %width%")
            self.assertEqual(result["result"], (images,))
            with patch.dict(os.environ, {save.SAVE_ROOTS_ENV: str(self.external)}):
                external = next(key for key in save.save_roots() if key != "output")
                result = saver.save(images, f"{external}:", "备用", prompt=prompt, unique_id="2")
            item = result["ui"]["images"][0]
            self.assertEqual(item["type"], "temp")
            self.assertEqual(item["filename"], "自动图名_00001_.png")
            self.assertEqual((self.external / item["filename"]).read_bytes(), b"canary")
            self.assertEqual((self.temp / item["subfolder"] / item["filename"]).read_bytes(), b"canary")
            saver.save(images, "output:", "备用")
            self.assertEqual(captured[-1][2], "备用")
