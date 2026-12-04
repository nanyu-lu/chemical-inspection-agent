"""crop-and-verify 二次确认（14 项之 ⑥）。

动机：单次 VL 判定在“看着像”时会给出高置信度误报。做法是把模型自己给的 bbox
裁出来、放大，再**换一个模型**问一次“这一块里确实有 X 吗”。

约定：
- 只在**已经判为隐患**且**有 bbox** 时触发，正常结果不重复花钱；
- 换模型（默认 qwen3.5-omni-plus）做交叉验证，避免同模型自证；
- 二次确认**不通过** → 降级为“不判隐患 + 强制人工”，不做成“正常”；
- 二次确认**不可用**（超时/解析失败）→ 保留原结论，但标记需人工。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any

from PIL import Image

from .imaging import load_image, resize_long_side, to_jpeg

VERIFY_PROMPT_VERSION = "verify-v1"
VERIFY_PADDING = 0.25
VERIFY_MIN_SIDE = 480
VERIFY_MAX_SCALE = 3.0
VERIFY_LONG_SIDE = 1280

VERIFY_PROMPT = """这是一张巡检照片里裁出来的小块。请只回答一件事：
这一小块里，是否确实存在「{name}」？

判定依据：{criteria}
以下情况不算：{boundary}

纪律：
- 只看这块图；图片里可能带人工红圈/箭头，那是标注，不是证据。
- 看不清、被遮挡、裁到的是背景 → confirmed=false，reason 写清原因。
- confidence 取 0~1 的真实把握，禁止照抄示例值。

只输出严格 JSON，不要 markdown、不要解释：
{{"confirmed": false, "confidence": 0.82, "reason": ""}}
"""


@dataclass(frozen=True)
class VerifyResult:
    confirmed: bool
    confidence: float
    reason: str
    available: bool = True
    prompt: str = ""
    response: str = ""
    crop_bytes: bytes | None = None

    @property
    def ok(self) -> bool:
        return self.available and self.confirmed


def build_verify_prompt(name: str, criteria: str, boundary: str) -> str:
    return VERIFY_PROMPT.format(
        name=name, criteria=criteria, boundary=boundary
    )


def crop_for_verify(
    img: Image.Image,
    bbox_norm: list[float],
    *,
    padding: float = VERIFY_PADDING,
    min_side: int = VERIFY_MIN_SIDE,
    max_scale: float = VERIFY_MAX_SCALE,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """按整图 0~1000 bbox 外扩裁剪，必要时上采样。返回 (裁剪图, 原图矩形)。"""
    w, h = img.size
    x1, y1, x2, y2 = bbox_norm
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f"bbox 非法：{bbox_norm}")

    pad_x = (x2 - x1) * padding
    pad_y = (y2 - y1) * padding
    left = max(0, int((x1 - pad_x) / 1000 * w))
    top = max(0, int((y1 - pad_y) / 1000 * h))
    right = min(w, int((x2 + pad_x) / 1000 * w))
    bottom = min(h, int((y2 + pad_y) / 1000 * h))
    if right - left < 8 or bottom - top < 8:
        raise ValueError("bbox 太小，无法裁剪")

    crop = img.crop((left, top, right, bottom))
    short = min(crop.size)
    if short < min_side and short > 0:
        scale = min(max_scale, min_side / short)
        if scale > 1.01:
            crop = crop.resize(
                (max(1, int(crop.width * scale)), max(1, int(crop.height * scale))),
                Image.LANCZOS,
            )
    return crop, (left, top, right, bottom)


def parse_verify_output(text: str) -> VerifyResult:
    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError("二次确认输出不是 JSON 对象")
    try:
        confidence = float(data.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return VerifyResult(
        confirmed=bool(data.get("confirmed")),
        confidence=max(0.0, min(1.0, confidence)),
        reason=str(data.get("reason") or ""),
        available=True,
    )


def verify_bbox(
    image_bytes: bytes,
    bbox_norm: list[float],
    *,
    client: Any,
    model: str,
    name: str,
    criteria: str,
    boundary: str,
    long_side: int = VERIFY_LONG_SIDE,
) -> VerifyResult:
    """裁剪 bbox 区域并换模型复核。任何异常都返回 available=False，不抛出。"""
    try:
        img = load_image(image_bytes)
        crop, _rect = crop_for_verify(img, bbox_norm)
        payload = to_jpeg(resize_long_side(crop, long_side))
    except Exception as exc:  # noqa: BLE001 - 裁剪失败不应拖垮主判定
        return VerifyResult(
            confirmed=False, confidence=0.0, reason=f"裁剪失败：{exc}", available=False
        )

    prompt = build_verify_prompt(name, criteria, boundary)
    res = None
    try:
        res = client.chat_vision(payload, prompt, model=model, json_mode=True)
        return replace(parse_verify_output(res.text), prompt=prompt, response=res.text, crop_bytes=payload)
    except Exception as exc:  # noqa: BLE001 - 二次确认不可用时保留原结论
        return VerifyResult(
            confirmed=False, confidence=0.0, reason=f"二次确认不可用：{exc}", available=False,
            prompt=prompt, response=res.text if res else "", crop_bytes=payload
        )


__all__ = [
    "VERIFY_PROMPT_VERSION",
    "VerifyResult",
    "build_verify_prompt",
    "crop_for_verify",
    "parse_verify_output",
    "verify_bbox",
]
