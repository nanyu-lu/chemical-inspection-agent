"""图像预处理与证据裁剪。

三件事必须做对（都来自探针实测）：
1. **EXIF 方向纠正**：手机/相机竖拍图不纠正，模型看到的是躺倒的人。
2. **长边压缩**：控制 token；但 HZ-01（小目标）需要相对高的分辨率，默认 1280。
3. **bbox 换算**：模型给的是 0~1000 相对坐标，必须换算成像素并裁剪。

另加两道闸（P0 ①②）：
- **分辨率分档**：近景/细节类子项用 1600，其余 1280，避免一刀切把丝扣/铭牌压糊。
- **质量门禁**：模糊 / 过暗 / 过曝 / 对比度过低 / 分辨率过低，直接判「需重拍」，
  不把烂图送进模型硬判（实测这类图会产出高置信度幻觉）。
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageFilter, ImageOps, ImageStat

DEFAULT_LONG_SIDE = 1280
JPEG_QUALITY = 88

# 分辨率分档：近景细节（丝扣、铭牌、EX 标识、表盘）提到 1600
LONG_SIDE_DETAIL = 1600
LONG_SIDE_CAP = 2048

# 质量门禁阈值（用第一批 94 张实测标定）
# 实测：真实图边缘强度 min 8.68 / p05 10.59；高斯模糊 r=3 → 4.78；纯色 → 1.0
QUALITY_SAMPLE_SIDE = 512
QUALITY_MIN_SIDE = 320
QUALITY_EDGE_MIN = 5.0
QUALITY_BRIGHTNESS_MIN = 25.0
QUALITY_BRIGHTNESS_MAX = 240.0
QUALITY_CONTRAST_MIN = 12.0

# 观察条件里出现这些词，说明需要看清细节 → 提高分辨率
NEAR_FIELD_HINTS = (
    "近景",
    "局部",
    "特写",
    "丝扣",
    "螺纹",
    "螺栓",
    "螺母",
    "铭牌",
    "标识",
    "EX",
    "刻度",
    "表盘",
    "读数",
    "指针",
    "封堵",
    "格兰头",
    "密封面",
    "跨接线",
)


def load_image(data: bytes) -> Image.Image:
    img = Image.open(BytesIO(data))
    img = ImageOps.exif_transpose(img)
    return img.convert("RGB")


def resize_long_side(img: Image.Image, long_side: int = DEFAULT_LONG_SIDE) -> Image.Image:
    w, h = img.size
    longest = max(w, h)
    if longest <= long_side:
        return img
    scale = long_side / longest
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def to_jpeg(img: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def make_thumb(img: Image.Image, size: int = 320) -> bytes:
    thumb = img.copy()
    thumb.thumbnail((size, size), Image.LANCZOS)
    return to_jpeg(thumb, quality=80)


@dataclass(frozen=True)
class QualityReport:
    """一张图的可用性检查结果。``ok=False`` 时应直接「需重拍」，不送模型。"""

    ok: bool
    reasons: tuple[str, ...]
    width: int
    height: int
    edge_mean: float
    brightness: float
    contrast: float

    def as_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "reasons": list(self.reasons),
            "width": self.width,
            "height": self.height,
            "edge_mean": round(self.edge_mean, 2),
            "brightness": round(self.brightness, 2),
            "contrast": round(self.contrast, 2),
        }


def _sample_gray(img: Image.Image, sample_side: int = QUALITY_SAMPLE_SIDE) -> Image.Image:
    gray = img.convert("L")
    w, h = gray.size
    longest = max(w, h)
    if longest <= sample_side:
        return gray
    scale = sample_side / longest
    return gray.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)


def assess_quality(
    img: Image.Image,
    *,
    min_side: int = QUALITY_MIN_SIDE,
    edge_min: float = QUALITY_EDGE_MIN,
    brightness_min: float = QUALITY_BRIGHTNESS_MIN,
    brightness_max: float = QUALITY_BRIGHTNESS_MAX,
    contrast_min: float = QUALITY_CONTRAST_MIN,
) -> QualityReport:
    """判断图片是否值得送模型。

    指标全部只依赖 Pillow，不引入 numpy：

    - ``edge_mean``：灰度图 FIND_EDGES 的均值，越低越模糊；
    - ``brightness``：灰度均值，过低=欠曝、过高=过曝；
    - ``contrast``：灰度标准差，过低=逆光/发白。

    阈值按第一批 94 张标定：真实图 ``edge_mean`` ≥ 8.68，高斯模糊 r=3 降到 4.78，
    纯色图约 1.0，因此下限取 5.0 —— 能拦住糊图，又不会误杀现有样本。
    """
    width, height = img.size
    gray = _sample_gray(img)
    edge_mean = float(ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0])
    brightness = float(ImageStat.Stat(gray).mean[0])
    contrast = float(ImageStat.Stat(gray).stddev[0])

    reasons: list[str] = []
    if min(width, height) < min_side:
        reasons.append(f"分辨率过低（短边 {min(width, height)}px < {min_side}px）")
    if edge_mean < edge_min:
        reasons.append(f"图像模糊（边缘强度 {edge_mean:.1f} < {edge_min}）")
    if brightness < brightness_min:
        reasons.append(f"画面过暗（亮度 {brightness:.1f} < {brightness_min}）")
    elif brightness > brightness_max:
        reasons.append(f"画面过曝（亮度 {brightness:.1f} > {brightness_max}）")
    if contrast < contrast_min:
        reasons.append(f"对比度过低（{contrast:.1f} < {contrast_min}），可能逆光或发白")

    return QualityReport(
        ok=not reasons,
        reasons=tuple(reasons),
        width=width,
        height=height,
        edge_mean=edge_mean,
        brightness=brightness,
        contrast=contrast,
    )


def needs_detail(observation: str | None) -> bool:
    """观察条件是否要求看清细节（近景/丝扣/铭牌/表盘等）。"""
    text = observation or ""
    return any(hint in text for hint in NEAR_FIELD_HINTS)


def choose_long_side(
    observation: str | None = None,
    *,
    configured: int = DEFAULT_LONG_SIDE,
    detail: int = LONG_SIDE_DETAIL,
    cap: int = LONG_SIDE_CAP,
) -> int:
    """按观察条件选长边：细节类提到 1600，其余保持配置值。"""
    if needs_detail(observation):
        return min(cap, max(configured, detail))
    return configured


@dataclass(frozen=True)
class Prepared:
    """预处理结果：原图 + 工作图 + 工作图字节 + 质量报告。"""

    original: Image.Image
    work: Image.Image
    work_bytes: bytes
    quality: QualityReport
    long_side: int


def preprocess(
    data: bytes,
    *,
    long_side: int | None = None,
    observation: str | None = None,
    quality_gate: bool = True,
) -> Prepared:
    """一次完成解码 / 方向纠正 / 质量评估 / 分档缩放 / JPEG 编码。

    ``quality_gate=False`` 时仍会算质量指标（便宜），由调用方决定是否拦截。
    """
    original = load_image(data)
    quality = assess_quality(original)
    target = long_side or choose_long_side(observation)
    work = resize_long_side(original, target)
    return Prepared(
        original=original,
        work=work,
        work_bytes=to_jpeg(work),
        quality=quality,
        long_side=target,
    )


def crop_evidence(
    img: Image.Image, box_px: list[float] | None, padding: float = 0.12
) -> Image.Image | None:
    """按像素框裁剪证据图；带外扩，避免把关键物体裁掉一半。"""
    if not box_px:
        return None
    w, h = img.size
    x1, y1, x2, y2 = box_px
    if x2 <= x1 or y2 <= y1:
        return None
    pad_x = (x2 - x1) * padding
    pad_y = (y2 - y1) * padding
    left = max(0, int(x1 - pad_x))
    top = max(0, int(y1 - pad_y))
    right = min(w, int(x2 + pad_x))
    bottom = min(h, int(y2 + pad_y))
    if right - left < 8 or bottom - top < 8:
        return None
    return img.crop((left, top, right, bottom))
