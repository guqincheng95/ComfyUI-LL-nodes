"""comfyui-LL-nodes: one installation, shared frontend and categorized nodes."""
from .modules.resolution.nodes import ResolutionPreset, ImageAspectScale
from .modules.photo.nodes import PhotoFinish, PortraitColorAlign
from .modules.photo.noise import NODE_ID as ADD_NOISE, AddNoise
from .modules.contour.nodes import PersonContourTrim
from .modules.subject.nodes import PersonSubjectClean
from .modules.dlss.nodes import DLSS5Settings, DLSS5RegionEnhance, DLSS5Compare
from .modules.folder_batch import NODE_ID as FOLDER_IMAGE_QUEUE, FolderImageQueue, register_manifest_route
from .modules.folder_resume import register_batch_routes
from .modules.named_save import NODE_ID as NAMED_SAVE, SaveImageNamed, register_directory_routes

__version__ = "0.16.0"
WEB_DIRECTORY = "./web"
NODE_CLASS_MAPPINGS = {
    FOLDER_IMAGE_QUEUE: FolderImageQueue,
    NAMED_SAVE: SaveImageNamed,
    ADD_NOISE: AddNoise,
    "ResolutionPreset": ResolutionPreset,
    "LLImageAspectScale": ImageAspectScale,
    "AIVisualPhotoFinish": PhotoFinish,
    "LLPortraitColorAlign": PortraitColorAlign,
    "LLPersonContourTrim": PersonContourTrim,
    "LLPersonSubjectClean": PersonSubjectClean,
    "LLDLSS5Settings": DLSS5Settings,
    "LLDLSS5RegionEnhance": DLSS5RegionEnhance,
    "LLDLSS5Compare": DLSS5Compare,
}
NODE_DISPLAY_NAME_MAPPINGS = {'LLImageAspectScale': 'LL 图像比例控制 · Image Aspect Scale', 'LLPersonSubjectClean': 'LL 人物主体提取·深度·肤色净化 · Subject Clean', 'LLPersonContourTrim': 'LL 人物轮廓修剪 · Person Contour Trim', 'ResolutionPreset': 'LL 比例预设 · Resolution Preset', 'AIVisualPhotoFinish': 'LL 后期修图·自动仿色·曝光·白平衡 · Photo Finish'}
NODE_DISPLAY_NAME_MAPPINGS["LLPortraitColorAlign"] = "LL 人像色彩对齐 · Portrait Color Align"
NODE_DISPLAY_NAME_MAPPINGS["AIVisualPhotoFinish"] = "LL 后期修图（兼容版）· Photo Finish"
NODE_DISPLAY_NAME_MAPPINGS.update({
    FOLDER_IMAGE_QUEUE: 'LL 文件夹图片队列 · Folder Image Queue',
    NAMED_SAVE: 'LL 按原名保存图像 · Save Image by Source Name',
    ADD_NOISE: 'LL 添加噪点 · Add Noise',
    'LLDLSS5Settings': 'LL DLSS5 增强设置（旧版兼容）· Settings',
    'LLDLSS5RegionEnhance': 'LL DLSS5 图像增强 · Image Enhance',
    'LLDLSS5Compare': 'LL DLSS5 局部对比（旧版兼容）· ROI Compare',
})
register_manifest_route()
register_batch_routes()
register_directory_routes()
__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
