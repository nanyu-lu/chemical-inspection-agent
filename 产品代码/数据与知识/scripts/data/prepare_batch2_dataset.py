"""把《用于训练的照片第二批》落盘并生成可复现清单。

与第一批的差异：
- 顶层就是 30 个子条目目录（无嵌套 zip），目录名形如 ``01_17.13_xxxx``；
- 子条目编号可直接对到 ``产品代码/数据与知识/config/sub_items_catalog.yaml``，无需手写映射表；
- 文件名编码是 GBK（zip 未置 UTF-8 标志），需先纠正再落盘；
- 需要识别「红圈 / 箭头」等人工标注，避免把标注当成模型能力；
- 需要与第一批做跨批 sha1 去重。

产物：
- data/datasets/local/45项/第二批/<原目录>/<原文件>
- data/datasets/local/45项/第二批/_项目文档/<附件 md/csv/docx>
- data/eval/45项_第二批_manifest.csv
- data/eval/45项_第二批_summary.json
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import yaml
from PIL import Image

from chem_inspect.imaging import assess_quality

ROOT = Path(__file__).resolve().parents[4]
DEFAULT_ZIP = ROOT / "产品代码/数据与知识/assets/业主文档" / "化工巡检项目文档" / "用于训练的照片第二批.zip"
BATCH_DIR = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项" / "第二批"
MANIFEST = ROOT / "本地私有" / "运行数据" / "data" / "eval" / "45项_第二批_manifest.csv"
SUMMARY = ROOT / "本地私有" / "运行数据" / "data" / "eval" / "45项_第二批_summary.json"
BATCH1_MANIFEST = ROOT / "本地私有" / "运行数据" / "data" / "eval" / "45项_第一批_manifest.csv"
CATALOG = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"

IMAGE_EXTS = (".jpg", ".jpeg", ".png")
DOC_EXTS = (".md", ".csv", ".docx")

# 红圈/箭头检测：红色像素占比。先记原始比例，阈值可按批次调。
RED_MARKER_MIN_RATIO = 0.0015
MARKER_SAMPLE_SIDE = 256

CODE_RE = re.compile(r"^\d{1,2}_(?P<code>\d{1,2}\.\d{1,2})_")

FIELDNAMES = [
    "item_code",
    "item_name",
    "sub_code",
    "sub_name",
    "folder",
    "file",
    "rel_path",
    "sha1",
    "width",
    "height",
    "format",
    "size_bytes",
    "dup_in_batch",
    "dup_in_batch_of",
    "dup_in_batch1",
    "red_ratio",
    "has_marker",
    "quality_ok",
    "quality_reasons",
    "edge_mean",
    "brightness",
    "contrast",
    "split",
]


def decode_name(info: zipfile.ZipInfo) -> str:
    """zip 未置 UTF-8 标志时按 GBK 解码，避免中文目录名变成乱码。"""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("gbk")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def suggested_split(sha1: str) -> str:
    bucket = int(sha1[:8], 16) % 10
    if bucket < 7:
        return "train"
    if bucket < 9:
        return "val"
    return "test"


def red_ratio(img: Image.Image, sample_side: int = MARKER_SAMPLE_SIDE) -> float:
    """红色像素占比：红圈/红箭头/红色水印都会显著抬高该值。"""
    small = img.convert("RGB")
    w, h = small.size
    longest = max(w, h)
    if longest > sample_side:
        scale = sample_side / longest
        small = small.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    raw = small.tobytes()
    total = len(raw) // 3
    if total == 0:
        return 0.0
    red = 0
    for i in range(0, len(raw), 3):
        r, g, b = raw[i], raw[i + 1], raw[i + 2]
        if r >= 120 and r - g >= 50 and r - b >= 50:
            red += 1
    return red / total


def load_catalog() -> dict[str, tuple[str, str, str]]:
    data = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    out: dict[str, tuple[str, str, str]] = {}
    for item in data["items"]:
        for sub in item.get("sub_items", []):
            out[str(sub["code"])] = (item["code"], item["name"], sub["name"])
    return out


def load_batch1_sha1() -> set[str]:
    if not BATCH1_MANIFEST.exists():
        return set()
    with BATCH1_MANIFEST.open(encoding="utf-8") as f:
        return {row["sha1"] for row in csv.DictReader(f) if row.get("sha1")}


def main() -> int:
    if not DEFAULT_ZIP.exists():
        print(f"找不到 zip：{DEFAULT_ZIP}")
        return 1

    catalog = load_catalog()
    batch1 = load_batch1_sha1()
    zf = zipfile.ZipFile(DEFAULT_ZIP)
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, object]] = []
    docs: list[str] = []
    errors: list[str] = []
    seen: dict[str, str] = {}

    for info in zf.infolist():
        if info.is_dir():
            continue
        name = decode_name(info)
        parts = name.split("/")
        suffix = Path(name).suffix.lower()

        if suffix in DOC_EXTS:
            target = BATCH_DIR / "_docs" / parts[-1]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            docs.append(str(target.relative_to(ROOT)))
            continue
        if suffix not in IMAGE_EXTS or len(parts) < 3:
            continue

        folder = parts[-2]
        filename = parts[-1]
        match = CODE_RE.match(folder)
        if not match:
            errors.append(f"目录名无法解析出子条目编号：{folder}")
            continue
        code = match.group("code")
        mapped = catalog.get(code)
        if mapped is None:
            errors.append(f"子条目 {code} 不在 578 条目录里：{folder}")
            continue
        item_code, item_name, sub_name = mapped

        data = zf.read(info)
        digest = sha1_bytes(data)
        try:
            with Image.open(io.BytesIO(data)) as im:
                width, height = im.size
                fmt = im.format or ""
                red = red_ratio(im)
                report = assess_quality(im)
        except Exception as exc:  # noqa: BLE001 - 单张坏图不中断整批
            errors.append(f"无法读取图片 {name}：{exc}")
            continue

        rel_path = Path(folder) / filename
        target = BATCH_DIR / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_bytes(data)

        dup_in_batch = digest in seen
        if dup_in_batch:
            dup_of = seen[digest]
        else:
            seen[digest] = str(rel_path)
            dup_of = ""

        rows.append(
            {
                "item_code": item_code,
                "item_name": item_name,
                "sub_code": code,
                "sub_name": sub_name,
                "folder": folder,
                "file": filename,
                "rel_path": str(rel_path),
                "sha1": digest,
                "width": width,
                "height": height,
                "format": fmt,
                "size_bytes": len(data),
                "dup_in_batch": 1 if dup_in_batch else 0,
                "dup_in_batch_of": dup_of,
                "dup_in_batch1": 1 if digest in batch1 else 0,
                "red_ratio": round(red, 5),
                "has_marker": 1 if red >= RED_MARKER_MIN_RATIO else 0,
                "quality_ok": 1 if report.ok else 0,
                "quality_reasons": "；".join(report.reasons),
                "edge_mean": round(report.edge_mean, 2),
                "brightness": round(report.brightness, 2),
                "contrast": round(report.contrast, 2),
                "split": suggested_split(digest),
            }
        )

    with MANIFEST.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

    per_item = Counter(str(r["item_code"]) for r in rows)
    per_sub = Counter(f"{r['item_code']}/{r['sub_code']}" for r in rows)
    summary = {
        "generated_at": datetime.now(UTC).isoformat(),
        "source_zip": str(DEFAULT_ZIP),
        "output_dir": str(BATCH_DIR),
        "files": len(rows),
        "unique_files": len(seen),
        "dup_in_batch": sum(int(r["dup_in_batch"]) for r in rows),
        "dup_vs_batch1": sum(int(r["dup_in_batch1"]) for r in rows),
        "items_covered": len(per_item),
        "sub_items_covered": len(per_sub),
        "has_marker": sum(int(r["has_marker"]) for r in rows),
        "quality_ok": sum(int(r["quality_ok"]) for r in rows),
        "red_marker_threshold": RED_MARKER_MIN_RATIO,
        "per_item": dict(sorted(per_item.items())),
        "per_sub_item": dict(sorted(per_sub.items())),
        "docs": docs,
        "errors": errors,
        "note": "has_marker=1 表示疑似含人工红圈/红箭头，只能用于「带标注确认能力」，不能算自主发现。",
    }
    SUMMARY.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"已落盘：{len(rows)} 张（唯一 {len(seen)}，批内重复 {summary['dup_in_batch']}，"
        f"与第一批重复 {summary['dup_vs_batch1']}）"
    )
    print(f"覆盖：{len(per_item)}/45 项，{len(per_sub)} 个子条目")
    print(f"含人工标注：{summary['has_marker']} 张；质量合格：{summary['quality_ok']} 张")
    print(f"附件：{len(docs)} 个")
    print(f"清单：{MANIFEST}")
    print(f"摘要：{SUMMARY}")
    if errors:
        print(f"有 {len(errors)} 条未处理：")
        for err in errors[:10]:
            print("  -", err)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
