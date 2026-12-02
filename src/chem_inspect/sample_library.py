"""Index local inspection samples and retain their provenance."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import tempfile
from collections import defaultdict
from pathlib import Path

from PIL import Image

from .check_items import SubItemSpec
from .settings import get_settings

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
INDEX_NAME = "inspection-samples.json"


def read_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def read_library(data_dir: Path) -> list[dict[str, str]]:
    path = data_dir / INDEX_NAME
    if not path.is_file():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def image_signature(photo: Image.Image) -> str:
    pixels = photo.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    bits = "".join("1" if pixels[y * 9 + x] > pixels[y * 9 + x + 1] else "0"
                   for y in range(8) for x in range(8))
    return f"{int(bits, 2):016x}"


def sample_signature(path: Path) -> str:
    try:
        with Image.open(path) as photo:
            return image_signature(photo)
    except (OSError, ValueError):
        return ""


def select_references(rows, signature: str, limit: int = 3):
    query = int(signature, 16)
    ordered = sorted(rows, key=lambda row: (
        row["reviewed"] != "yes",
        (query ^ int(row["signature"], 16)).bit_count() if row.get("signature") else 65,
    ))
    selected = []
    seen = set()
    for row in ordered:
        key = row.get("signature") or row["id"]
        if key not in seen:
            selected.append(row)
            seen.add(key)
    negative = next((row for row in selected if row["kind"] == "normal"), None)
    positive = next((row for row in selected if row["kind"] in {"hazard", "unknown"}), None)
    diverse = [row for row in (positive, negative) if row]
    return (diverse + [row for row in selected if row not in diverse])[:limit]


def index_samples(source: Path, data_dir: Path) -> list[dict[str, str]]:
    samples = []
    for batch in sorted(source.iterdir()):
        if not batch.is_dir() or not batch.name.startswith("第") or "诱饵" in batch.name:
            continue
        by_file = {row["file"]: row for row in read_rows(batch / "index.csv")}
        labels = {row["file"]: row for row in read_rows(batch / "labels.csv")}
        ocr = {row["file"]: row.get("text", "") for row in read_rows(batch / "mask_report.csv")}
        ocr_path = batch / "sample_ocr.json"
        ocr_positions = json.loads(ocr_path.read_text(encoding="utf-8")) if ocr_path.is_file() else {}
        for path in sorted(batch.rglob("*")):
            relative = path.relative_to(batch)
            if path.suffix.lower() not in IMAGE_SUFFIXES or any(
                part.startswith(("_", ".")) or part == "images_clean" for part in relative.parts
            ):
                continue
            row = by_file.get(relative.as_posix(), {})
            label = labels.get(path.name, {})
            folder = relative.parts[0].split("_", 2)
            folder_code = folder[1] if len(folder) == 3 else ""
            note = row.get("content") or label.get("note") or (folder[2] if folder_code else "")
            code = row.get("review_sub") or label.get("review_sub") or label.get("sub_code") or folder_code
            item = row.get("review_item") or label.get("item_code") or row.get("suggest_item") or ""
            key = hashlib.sha256(f"{batch.name}/{relative}".encode()).hexdigest()[:16]
            lines = ocr_positions.get(relative.as_posix(), [])
            extracted = ocr.get(path.name, "") or (
                json.dumps(lines, ensure_ascii=False) if lines else ""
            )
            samples.append({
                "id": key, "batch": batch.name, "sub": code, "item": item,
                "label": note[:350], "ocr": extracted[:1500],
                "kind": row.get("role") or ("normal" if label.get("expected_present") == "0" else "unknown"),
                "reviewed": "yes" if row.get("review_sub") or label.get("review_sub") else "no",
                "path": str(path.resolve()), "signature": sample_signature(path),
                "clean_path": str(batch / "images_clean" / path.name) if (batch / "images_clean" / path.name).is_file() else "",
            })
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=data_dir, delete=False) as stream:
        json.dump(samples, stream, ensure_ascii=False)
    os.replace(stream.name, data_dir / INDEX_NAME)
    return samples


def catalog_with_candidates(samples, specs):
    by_code = defaultdict(list)
    for spec in specs:
        by_code[spec.sub_code].append(spec)
    groups = {spec.item_code: spec.item_name for spec in specs}
    candidates = {}
    for row in samples:
        options = by_code[row["sub"]]
        if any(spec.item_code == row["item"] for spec in options):
            continue
        if len(options) == 1 and not row["item"]:
            row["item"] = options[0].item_code
            continue
        if not row["label"] or row["kind"] in {"normal", "quality"}:
            continue
        item = row["item"]
        if item not in groups:
            prefix = row["sub"].partition(".")[0]
            inferred = f"CI-{prefix.zfill(2)}"
            item = inferred if prefix.isdecimal() and inferred in groups else "ADDITIONAL"
        code = "NEW-" + hashlib.sha256(f'{item}/{row["label"]}'.encode()).hexdigest()[:12]
        row.update(item=item, sub=code)
        candidates[code] = SubItemSpec(
            item_code=item, item_name=groups.get(item, "待归类补充检查项"), group="历史样本候选",
            sub_code=code, sub_name=row["label"][:90], criteria=row["label"],
            boundary="仅在画面有明确证据时标为疑似。参考描述是待核实候选。",
            observation="", detection_mode="vl",
        )
    return (*specs, *candidates.values())


def match_references(samples, specs):
    identities = defaultdict(list)
    for spec in specs:
        identities[spec.sub_code].append(f"{spec.item_code}/{spec.sub_code}")
    matched = defaultdict(list)
    for row in samples:
        options = identities[row["sub"]]
        explicit = f'{row["item"]}/{row["sub"]}'
        key = explicit if explicit in options else options[0] if not row["item"] and len(options) == 1 else ""
        if key:
            matched[key].append(row)
    for rows in matched.values():
        rows.sort(key=lambda row: row["reviewed"] != "yes")
    return dict(matched)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    samples = index_samples(args.source.resolve(), get_settings().data_dir)
    print(f"已索引 {len(samples)} 张图片，来自 {len({row['batch'] for row in samples})} 个批次")


if __name__ == "__main__":
    main()
