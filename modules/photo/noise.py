"""Independent Add Noise node with a continuous, histogram-guided tone curve."""

from math import isfinite, sqrt

NODE_ID = "LLAddNoise"
DISTRIBUTIONS = ("uniform", "gaussian")
MAX_SEED = 2**32 - 1
BINS = 256
TILE_PIXELS = 262_144


def display_luma(rgb):
    return (rgb[..., 0] * .2126 + rgb[..., 1] * .7152 + rgb[..., 2] * .0722).clamp_(0, 1)


def tone_histogram(frame, rows):
    import torch

    counts = torch.zeros(BINS, device=frame.device, dtype=torch.float32)
    for row in range(0, frame.shape[0], rows):
        tile = frame[row:row + rows]
        light = display_luma(tile[..., :3].float())
        if tile.shape[-1] == 4:
            # Invalidated samples are outside histc's fixed display-light range.
            light = light.masked_fill(tile[..., 3] <= 0, -1)
        counts += torch.histc(light, bins=BINS, min=0, max=1)
    return counts.cpu().tolist()


def histogram_quantile(counts, fraction, default):
    total = sum(counts)
    if total <= 0:
        return default
    target = total * fraction
    accumulated = 0
    for index, count in enumerate(counts):
        if count and accumulated + count >= target:
            return (index + (target - accumulated) / count) / len(counts)
        accumulated += count
    return 1.0


def tone_anchors(counts):
    q25 = histogram_quantile(counts, .25, .28)
    q75 = histogram_quantile(counts, .75, .72)
    # The pixel's absolute brightness still decides the region. These bounded
    # adjustments never normalize a uniformly dark or light frame into thirds.
    shadow = .34 + max(-.08, min(.08, .30 * (q25 - .28)))
    highlight = .67 + max(-.08, min(.08, .28 * (q75 - .72)))
    return shadow, highlight


def smootherstep(value):
    x = value.clamp(0, 1)
    return x.pow(3) * (10 + x * (-15 + 6 * x))


def tone_weight(light, anchors):
    shadow, highlight = anchors
    brightness = (
        1.0
        - .44 * smootherstep((light - (shadow - .18)) / .36)
        - .37 * smootherstep((light - (highlight - .19)) / .38)
    )
    # Fade both extremes to zero; clipping zero-mean noise there otherwise
    # shifts the average black or white level.
    return (brightness * smootherstep(light / .13)
            * smootherstep((1 - light) / .15)).clamp_(0, 1)


def add_noise(image, enabled=True, strength=2.0, distribution="gaussian",
              monochrome=True, tone_adaptive=True, seed=0):
    import torch

    if not enabled:
        return image
    if (not isinstance(strength, (int, float)) or isinstance(strength, bool)
            or not isfinite(strength) or not .1 <= strength <= 10):
        raise ValueError("噪点强度须为 0.1～10.0。")
    if distribution not in DISTRIBUTIONS:
        raise ValueError("请选择均匀或高斯分布。")
    if type(seed) is not int or not 0 <= seed <= MAX_SEED:
        raise ValueError("种子须为 0～4294967295 的整数。")
    if (not isinstance(image, torch.Tensor) or image.ndim != 4 or image.shape[-1] not in (3, 4)
            or any(size == 0 for size in image.shape) or not image.is_floating_point()):
        raise ValueError("需要非空的浮点 IMAGE：形状为 [批次, 高, 宽, 3 或 4]。")

    amplitude = strength / 100.0
    rng = torch.Generator(device="cpu").manual_seed(seed)
    rows = max(1, TILE_PIXELS // image.shape[2])
    channels = 1 if monochrome else 3
    with torch.no_grad():
        output = torch.empty_like(image)
        for index, frame in enumerate(image):
            anchors = tone_anchors(tone_histogram(frame, rows)) if tone_adaptive else None
            for row in range(0, frame.shape[0], rows):
                tile = frame[row:row + rows]
                rgb = tile[..., :3].float()
                noise = torch.empty((*rgb.shape[:2], channels), dtype=torch.float32, device="cpu")
                if distribution == "gaussian":
                    # Equal nominal RMS to uniform [-1,1], before tonal shaping/clipping.
                    noise.normal_(std=1 / sqrt(3), generator=rng)
                else:
                    noise.uniform_(-1, 1, generator=rng)
                delta = noise.to(rgb.device).mul_(amplitude)
                if anchors is not None:
                    delta.mul_(tone_weight(display_luma(rgb), anchors).unsqueeze(-1))
                if monochrome:
                    # Limit the common RGB shift once, rather than clipping RGB
                    # separately and causing colour flecks on saturated edges.
                    delta = torch.minimum(delta, 1 - rgb.amax(dim=-1, keepdim=True))
                    delta = torch.maximum(delta, -rgb.amin(dim=-1, keepdim=True))
                changed = (rgb + delta).clamp_(0, 1)
                dest = output[index, row:row + rows]
                if frame.shape[-1] == 4:
                    # Preserve alpha and the hidden colour of fully clear pixels.
                    dest[..., :3] = torch.where(tile[..., 3:] > 0, changed.to(tile.dtype), tile[..., :3])
                    dest[..., 3:] = tile[..., 3:]
                else:
                    dest[..., :3] = changed
    return output


class AddNoise:
    CATEGORY = "LL 节点库/图像后期/纹理"
    DESCRIPTION = "加入均匀或高斯颗粒。可用黑白颗粒并按实际亮度平滑分配强度；独立处理，不改变透明度。"
    FUNCTION = "apply"
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "image": ("IMAGE",),
            "enabled": ("BOOLEAN", {"default": True, "tooltip": "关闭后原图直通，可用于对比。"}),
            "strength": ("FLOAT", {"default": 2.0, "min": .1, "max": 10.0, "step": .1,
                                  "round": .1, "precision": 1, "tooltip": "0.1～10.0，共 100 档。"}),
            "distribution": (list(DISTRIBUTIONS), {"default": "gaussian"}),
            "monochrome": ("BOOLEAN", {"default": True,
                                       "tooltip": "开启只加明暗颗粒；关闭时 RGB 各自采样，产生彩色噪点。"}),
            "tone_adaptive": ("BOOLEAN", {"default": True,
                                         "tooltip": "按每张图的亮度直方图微调过渡。暗部较多、高光较少，保护纯黑和纯白。"}),
            "seed": ("INT", {"default": 0, "min": 0, "max": MAX_SEED,
                             "tooltip": "保持种子和图像尺寸不变，可重复同一随机颗粒。"}),
        }}

    def apply(self, image, enabled=True, strength=2.0, distribution="gaussian",
              monochrome=True, tone_adaptive=True, seed=0):
        return (add_noise(image, enabled, strength, distribution, monochrome, tone_adaptive, seed),)
