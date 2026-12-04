"""Catalog-based candidate selection for single-photo inspections."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from PIL import ImageDraw
from pydantic import BaseModel, Field

from .check_items import SubItemSpec
from .contracts import SubItemVerdict
from .imaging import load_image, to_jpeg
from .meter import MeterRange


class PhotoText(BaseModel):
    text: str = Field(max_length=300)
    kind: str
    bbox: tuple[int, int, int, int] | None = None


class SceneObject(BaseModel):
    kind: Literal["person", "pipe", "equipment", "material", "environment", "safety_facility"]
    bbox: tuple[int, int, int, int]
    group: str = ""
    label: str = Field(default="", max_length=100)


class SceneDimension(BaseModel):
    status: Literal["visible", "not_visible", "unclear"]
    observation: str = Field(default="", max_length=240)


class SceneDimensions(BaseModel):
    people: SceneDimension
    equipment: SceneDimension
    materials: SceneDimension
    environment: SceneDimension


class FocusRegion(BaseModel):
    bbox: tuple[int, int, int, int]
    reason: str = Field(default="", max_length=160)


class CatalogScan(BaseModel):
    dimensions: SceneDimensions | None = None
    groups: list[str] = Field(default_factory=list)
    text: list[PhotoText] = Field(default_factory=list, max_length=30)
    objects: list[SceneObject] = Field(default_factory=list)
    needs_tiles: bool = False
    focus_regions: list[FocusRegion] = Field(default_factory=list, max_length=5)


class CatalogGroupMatch(BaseModel):
    groups: list[str]
    object_groups: dict[int, str] = Field(default_factory=dict)


class CatalogJudgment(SubItemVerdict):
    code: str
    present: bool
    confidence: float = Field(ge=0, le=1)


class CatalogSelection(BaseModel):
    absent: list[str] = Field(default_factory=list)
    not_applicable: list[str] = Field(default_factory=list)
    judgments: list[CatalogJudgment]


class OpenFinding(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    evidence: str = Field(min_length=1, max_length=350)
    confidence: float = Field(ge=0, le=1)
    bbox: tuple[int, int, int, int] | None = None
    code: str | None = None
    group: str | None = None
    safety_facility: bool = False
    severe: bool = False


class OpenInspection(BaseModel):
    findings: list[OpenFinding] = Field(max_length=10)
    limitation: str = Field(default="", max_length=350)


# One category can be relevant to more than one observation dimension.
DIMENSION_GROUPS = {
    "people": ("人", {19, 22, 31, 32, 33, 34, 35, 36, 51, 52, 53, 54}),
    "equipment": ("机", set(range(1, 19)) | {21, 23, 24, 25, 26, 27, 28, 29}
                  | set(range(37, 45)) | set(range(46, 51)) | {53, 54}),
    "materials": ("料", {19, 20, 30, 38, 45, 51}),
    "environment": ("环", {13, 19, 20, 22, 25, 30, 31, 32, 33, 34, 35, 36, 43, 45, 51, 52, 53, 54}),
}


def dimension_specs(specs: tuple[SubItemSpec, ...], dimension: str) -> tuple[SubItemSpec, ...]:
    codes = {f"CI-{number:02d}" for number in DIMENSION_GROUPS[dimension][1]}
    return tuple(spec for spec in specs if spec.item_code in codes)


PERSON_VISIBLE = (
    "逐人检查安全帽、安全带及挂点、防护手套、护目镜等个人防护用品能否看清及是否正确使用。"
    "检查可见火线暴露，如起吊物下方、夹挤或运动路径，以及可见的违章操作。"
    "看不到的部位或依赖作业许可、操作规程及其他现场条件才能确认的事项标待核实。"
)
SCENE_REVIEW = (
    "按人、机、料、环四个维度分开观察，分别记录 visible、not_visible 或 unclear。"
    "人：先找人员和头肩，再看个体防护、火线及可见违章。"
    "机：找安全阀、爆破片、阻火器、泄压人孔、呼吸阀、固定气体探测器、静电接地、转动防护、急停、"
    "氮封、紧急切断、围堰和护栏等安全设施；另识别管道法兰、阀门、仪表、供配电、EX、消防、"
    "叉车、压力容器、泵、压缩机、换热器、起重设备与移动工具。"
    "料：看可见化学品、容器、标签与存储。环：看装卸、取样、高压清洗、动火、高处、吊装、"
    "受限空间、脚手架和安装等作业迹象，以及堆垛、粉尘、照明、卫生与通行。"
    "只依据画面可见现象，不推断许可证、工艺参数、气体浓度、介质性质或设备内部状态。"
)


@lru_cache(maxsize=4)
def catalog_specs(path: Path) -> tuple[SubItemSpec, ...]:
    if not path.is_file():
        return ()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    criteria_path = path.with_name("baseline_criteria.yaml")
    baseline = (
        yaml.safe_load(criteria_path.read_text(encoding="utf-8"))["sub_items"]
        if criteria_path.is_file() else {}
    )
    specs = []
    for group in data["items"]:
        for row in group["sub_items"]:
            code = str(row["code"])
            criteria = baseline.get(code, {})
            specs.append(SubItemSpec(
                item_code=group["code"],
                item_name=group["name"],
                group=group["name"],
                sub_code=code,
                sub_name=row["name"],
                criteria=criteria.get("criteria") or row.get("criteria") or row["name"],
                boundary=criteria.get("boundary") or row.get("boundary") or (
                    "仅依据图中可见证据，缺少现场条件时标为不可判定。"
                ),
                observation=criteria.get("observation") or row.get("required_context") or "",
                detection_mode="vl",
                meter_range=MeterRange.parse(row["meter"]) if "meter" in row else None,
                crop_verify=bool(row.get("crop_verify", True)),
            ))
    return tuple(specs)


def valid_bbox(box: tuple[int, int, int, int] | None) -> bool:
    if not box:
        return False
    x1, y1, x2, y2 = box
    return 0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000


def prepare_text(image: bytes, lines: list[PhotoText]) -> tuple[bytes, str]:
    """Mask only explicitly identified overlays, retaining labels and equipment text."""
    if not lines:
        return image, ""
    overlays = [line.bbox for line in lines if line.kind == "overlay" and valid_bbox(line.bbox)]
    if overlays:
        photo = load_image(image)
        draw = ImageDraw.Draw(photo)
        for x1, y1, x2, y2 in overlays:
            draw.rectangle((x1 * photo.width / 1000, y1 * photo.height / 1000,
                            x2 * photo.width / 1000, y2 * photo.height / 1000), fill="#ebebeb")
        image = to_jpeg(photo)
    return image, (
        "\n以下 OCR 文字仅供定位和理解，请独立核对画面；后加字和水印不能作为缺陷证据："
        + json.dumps([line.model_dump() for line in lines], ensure_ascii=False)
    )
