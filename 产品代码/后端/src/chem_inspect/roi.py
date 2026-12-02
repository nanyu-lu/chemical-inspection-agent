"""ROI 裁剪复判（14 项之 ③）。

背景：6.13（丝扣扣数）、11.1（EX 铭牌）这类子项在 1280 全图上看不清，实测 6.13
不可判定率 44%。ROI 的做法是：按「点位 / 检查项 / 子项」配置裁剪区域，从**原图**
裁出该区域再放大到 1600，模型只看这一块；模型给出的 bbox 再映射回整图坐标。

坐标约定：配置与 bbox 一样，统一用 0~1000 相对坐标，``[x1, y1, x2, y2]``，原点左上。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from PIL import Image

DEFAULT_MIN_SIDE = 640
DEFAULT_MAX_SCALE = 3.0


@dataclass(frozen=True)
class RoiBox:
    x1: float
    y1: float
    x2: float
    y2: float

    @classmethod
    def parse(cls, seq: list[float] | tuple[float, ...]) -> RoiBox:
        if len(seq) != 4:
            raise ValueError(f"ROI 必须是 4 个数：{seq}")
        x1, y1, x2, y2 = (float(v) for v in seq)
        if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            raise ValueError(f"ROI 越界或反向：{seq}")
        return cls(x1, y1, x2, y2)

    def to_rect(self, width: int, height: int) -> tuple[int, int, int, int]:
        left = max(0, min(width - 1, round(self.x1 / 1000 * width)))
        top = max(0, min(height - 1, round(self.y1 / 1000 * height)))
        right = max(left + 1, min(width, round(self.x2 / 1000 * width)))
        bottom = max(top + 1, min(height, round(self.y2 / 1000 * height)))
        return left, top, right, bottom

    def as_list(self) -> list[float]:
        return [self.x1, self.y1, self.x2, self.y2]


@dataclass(frozen=True)
class RoiConfig:
    """ROI 配置。查找顺序：点位+项+子项 → 点位+项 → 项+子项 → 项。"""

    enabled: bool = True
    min_side: int = DEFAULT_MIN_SIDE
    max_scale: float = DEFAULT_MAX_SCALE
    entries: dict[str, RoiBox] = field(default_factory=dict)

    def lookup(
        self, point_id: str | None, item_code: str, sub_code: str
    ) -> RoiBox | None:
        if not self.enabled:
            return None
        keys = []
        if point_id:
            keys.append(f"{point_id}|{item_code}|{sub_code}")
            keys.append(f"{point_id}|{item_code}")
        keys.append(f"{item_code}|{sub_code}")
        keys.append(item_code)
        for key in keys:
            box = self.entries.get(key)
            if box is not None:
                return box
        return None

    @classmethod
    def from_yaml(cls, path: Path) -> RoiConfig:
        if not path.exists():
            return cls(enabled=False)
        doc: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries: dict[str, RoiBox] = {}
        for key, value in (doc.get("rois") or {}).items():
            try:
                entries[str(key)] = RoiBox.parse(list(value))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"point_roi.yaml 条目 {key} 非法：{exc}") from exc
        return cls(
            enabled=bool(doc.get("enabled", True)),
            min_side=int(doc.get("min_side", DEFAULT_MIN_SIDE)),
            max_scale=float(doc.get("max_scale", DEFAULT_MAX_SCALE)),
            entries=entries,
        )


def crop_roi(
    img: Image.Image,
    box: RoiBox,
    *,
    min_side: int = DEFAULT_MIN_SIDE,
    max_scale: float = DEFAULT_MAX_SCALE,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """裁出 ROI；短边不足 ``min_side`` 时上采样（最多 ``max_scale`` 倍）。

    返回 ``(裁剪图, (left, top, right, bottom))``，rect 用原图像素坐标。
    """
    rect = box.to_rect(*img.size)
    crop = img.crop(rect)
    w, h = crop.size
    short = min(w, h)
    if short < min_side and short > 0:
        scale = min(max_scale, min_side / short)
        if scale > 1.01:
            crop = crop.resize(
                (max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS
            )
    return crop, rect


def map_norm_bbox(
    bbox_norm: list[float] | None,
    rect: tuple[int, int, int, int],
    full_size: tuple[int, int],
) -> list[float] | None:
    """把「裁剪图内的 0~1000 bbox」换算成「整图的 0~1000 bbox」。"""
    if not bbox_norm or len(bbox_norm) != 4:
        return None
    left, top, right, bottom = rect
    width, height = full_size
    crop_w = max(1, right - left)
    crop_h = max(1, bottom - top)
    x1 = left + bbox_norm[0] / 1000 * crop_w
    y1 = top + bbox_norm[1] / 1000 * crop_h
    x2 = left + bbox_norm[2] / 1000 * crop_w
    y2 = top + bbox_norm[3] / 1000 * crop_h
    return [
        max(0.0, min(1000.0, x1 / width * 1000)),
        max(0.0, min(1000.0, y1 / height * 1000)),
        max(0.0, min(1000.0, x2 / width * 1000)),
        max(0.0, min(1000.0, y2 / height * 1000)),
    ]


__all__ = ["RoiBox", "RoiConfig", "crop_roi", "map_norm_bbox"]
