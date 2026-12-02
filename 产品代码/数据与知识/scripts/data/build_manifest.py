"""把 7 批训练图 + 测试图片v2 融合成统一清单，并做去重与 train/eval 划分。

产物：
    data/eval/manifest_all.csv   全量清单（含 sha1、标签、去字版路径、是否重复）
    data/eval/split.csv          划分结果（train / eval / neg / smoke / small）
    data/eval/coverage.csv       按子项的样本量统计

规则：
- 第一批/第二批/诱饵：子项号取自目录名 `07_6.11_xxx`；
- 3~7 批与 测试图片v2：读各自 labels.csv；
- 同一 sha1 跨批重复 → 只保留第一条为 canonical，其余记 duplicate_of；
- expected_present=0 → 负样本，全部进 neg（只评测，不进 train）；
- 正样本按子项分层：≥5 张 → 8:2 切 train/eval；3~4 张 → 只进 eval；<3 张 → small。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path("/Users/nanyu/Documents/AI/AI项目/化工巡检")
DATA = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
OUT = ROOT / "本地私有" / "运行数据" / "data" / "eval"
IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
FOLDER_RE = re.compile(r"^\d+_([0-9]+\.[0-9]+)_")
BATCHES = ["第一批", "第二批", "第一批_诱饵", "第三批-训练照片", "第四批-石油化工专篇",
           "第五批-精细化工专篇", "第六批-不安全状态图集", "第七批-隐患排查图册", "测试图片v2"]


def sha1_of(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def from_folder(batch_dir: Path) -> list[dict]:
    rows = []
    for sub_dir in sorted(p for p in batch_dir.iterdir() if p.is_dir()):
        m = FOLDER_RE.match(sub_dir.name)
        if not m:
            continue
        sub = m.group(1)
        for img in sorted(p for p in sub_dir.iterdir() if p.suffix.lower() in IMG_EXT):
            rows.append({"path": img, "sub_code": sub, "present": 1,
                         "status": "folder", "source": "目录名"})
    return rows


def from_labels(batch_dir: Path) -> list[dict]:
    labels = batch_dir / "labels.csv"
    if not labels.exists():
        return []
    rows = []
    with labels.open(encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            name = Path(r["file"]).name
            for cand in (batch_dir / "images" / name, batch_dir / r["file"], batch_dir / name):
                if cand.exists():
                    rows.append({"path": cand, "sub_code": r.get("sub_code", ""),
                                 "present": int(r.get("expected_present") or 0),
                                 "status": r.get("label_status") or "labeled",
                                 "source": "labels.csv"})
                    break
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="融合 7 批图为统一清单并划分")
    ap.add_argument("--seed", type=int, default=20261120)
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    random.seed(args.seed)

    records: list[dict] = []
    for batch in BATCHES:
        batch_dir = DATA / batch
        if not batch_dir.exists():
            print(f"{batch}: 跳过（不存在）")
            continue
        items = from_labels(batch_dir) or from_folder(batch_dir)
        for it in items:
            it["batch"] = batch
            it["sha1"] = sha1_of(it["path"])
            it["rel_path"] = str(it["path"].relative_to(DATA))
            clean = it["path"].parent / "images_clean" / it["path"].name
            it["clean_path"] = (str(clean.relative_to(DATA)) if clean.exists() else "")
        records.extend(items)
        print(f"{batch}: {len(items)} 张")

    seen: dict[str, str] = {}
    for r in records:
        first = seen.get(r["sha1"])
        r["duplicate_of"] = first or ""
        if first is None:
            seen[r["sha1"]] = f"{r['batch']}/{r['path'].name}"

    uniq = [r for r in records if not r["duplicate_of"]]
    print(f"\n合计 {len(records)} 张，唯一 {len(uniq)} 张（跨批重复 {len(records) - len(uniq)}）")

    by_sub: dict[str, list[dict]] = defaultdict(list)
    for r in uniq:
        if r["present"] == 1 and r["sub_code"]:
            by_sub[r["sub_code"]].append(r)

    for r in uniq:
        if r["present"] == 0:
            r["split"] = "neg"
        elif not r["sub_code"]:
            r["split"] = "unlabeled"
        elif r["batch"] in {"第一批_诱饵", "测试图片v2"}:
            r["split"] = "smoke"
        else:
            r["split"] = ""

    for items in by_sub.values():
        if len(items) >= 5:
            shuffled = items[:]
            random.shuffle(shuffled)
            cut = max(1, int(len(shuffled) * 0.8))
            for i, r in enumerate(shuffled):
                if not r["split"]:
                    r["split"] = "train" if i < cut else "eval"
        else:
            target = "eval" if len(items) >= 3 else "small"
            for r in items:
                if not r["split"]:
                    r["split"] = target

    for r in records:
        if r["duplicate_of"]:
            r["split"] = "dup"
        r["role"] = "hazard" if r["present"] == 1 else "example"
        r["label_status"] = r["status"]
        try:
            from PIL import Image
            with Image.open(r["path"]) as im:
                r["width"], r["height"] = im.size
        except Exception:  # noqa: BLE001
            r["width"] = r["height"] = ""

    fields = ["batch", "rel_path", "sha1", "sub_code", "present", "role", "label_status",
              "source", "duplicate_of", "clean_path", "width", "height", "split"]
    for name, rows in (("manifest_all.csv", records), ("split.csv", uniq)):
        with (OUT / name).open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)

    with (OUT / "coverage.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["sub_code", "唯一图数", "隐患图", "正确示例", "train", "eval",
                    "够训练(≥5)", "够评测(≥3)"])
        for sub in sorted(by_sub, key=lambda s: [int(x) for x in s.split(".")]):
            items = by_sub[sub]
            pos = sum(1 for r in items if r["present"] == 1)
            tr = sum(1 for r in items if r["split"] == "train")
            ev = sum(1 for r in items if r["split"] in {"eval", "small"})
            w.writerow([sub, len(items), pos, len(items) - pos, tr, ev,
                        "是" if len(items) >= 5 else "否",
                        "是" if len(items) >= 3 else "否"])

    print("划分：", dict(Counter(r["split"] for r in uniq)))
    print(f"有图子项 {len(by_sub)} 个；≥5 张 {sum(1 for v in by_sub.values() if len(v) >= 5)} 个")
    print(f"→ {OUT}/manifest_all.csv, split.csv, coverage.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
