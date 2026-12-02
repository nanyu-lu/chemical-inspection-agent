"""从业主导出的 docx 训练文档里抽内嵌图片，生成可复核的索引表与缩略图对照表。

背景：业主「巡检Agent开发训练」的第 3~5 批素材是飞书 docx，图片内嵌在正文里，
无法按文件名对子项。本脚本按段落顺序解析，把每张图与它的上下文（序号 / 隐患内容 /
排查依据 / 是隐患图还是正确示例）绑在一起，落到数据集目录，供后续人工复核归类。

用法：
    uv run python 产品代码/数据与知识/scripts/data/extract_docx_images.py \
        --docx /tmp/docx/01_用于训练的照片第三批.docx --batch 第三批-训练照片

    # 也可以直接给含 docx 的 zip，一次处理全部
    uv run python 产品代码/数据与知识/scripts/data/extract_docx_images.py \
        --zip 产品代码/数据与知识/assets/业主文档/训练素材/第3-5批_训练文档三份.zip --all

产物（默认写到 data/datasets/local/45项/<batch>/）：
    images/              抽出的图片（<seq>_<role>.<ext>，按 sha1 去重）
    index.csv            每张图的来源与上下文（含建议子项，待人工确认）
    contact_sheet_*.jpg  缩略图对照表（20 张/页，标签为序号）
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[4]
DATASET_DIR = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
CATALOG = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

ITEM_RE = re.compile(r"^隐患项\s*(\S.*)$")
LEAD_NUM_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)*)[\s．.、:：]")
SKIP_TEXTS = {"隐患图片（问题照片）", "正确示例图片", "隐患图片", "正确示例",
              "标准/图片（正确示例）", "标准（正确示例）", "标准图片"}


@dataclass
class Block:
    kind: str  # text | img
    text: str = ""
    media: list[str] = field(default_factory=list)


@dataclass
class Shot:
    batch: str
    seq: int
    file: str
    media: str
    role: str
    label: str  # 文档内部序号（隐患项 3.1 / 19.9）
    content: str
    basis: str
    width: int = 0
    height: int = 0
    sha1: str = ""
    suggest_item: str = ""
    suggest_sub: str = ""
    suggest_name: str = ""
    score: float = 0.0
    source: str = ""  # label | text | none
    note: str = ""


def parse_docx(path: Path) -> tuple[list[Block], dict[str, bytes]]:
    """按文档顺序返回文本/图片块，以及 media 路径 → 字节。"""
    with zipfile.ZipFile(path) as z:
        rels = ET.fromstring(z.read("word/_rels/document.xml.rels"))
        rid2target = {r.get("Id"): r.get("Target") for r in rels}
        doc = ET.fromstring(z.read("word/document.xml"))
        blocks: list[Block] = []
        for el in doc.iter():
            if el.tag != f"{W}p":
                continue
            text = "".join(t.text or "" for t in el.iter(f"{W}t")).strip()
            rids = [b.get(f"{R}embed") for b in el.iter(f"{A}blip")]
            media = [f"word/{rid2target[r]}" for r in rids if r and r in rid2target]
            if media:
                blocks.append(Block(kind="img", media=media))
            elif text:
                blocks.append(Block(kind="text", text=text))
        payload = {n: z.read(n) for n in z.namelist() if n.startswith("word/media/")}
    return blocks, payload


def walk(blocks: list[Block]) -> list[tuple[str, str, str, str, str]]:
    """把块序列翻译成 (media, role, label, content, basis) 列表。

    两种文档结构：
    - 第 3 批：`19.9 描述文字` 一段，后面跟 N 张图 → 描述即 content；
    - 第 4/5 批：`隐患项 3.1` → `隐患图片` / `正确示例图片` 标签 → 2 张图 →
      `隐患内容：…` → `排查依据：…`。内容在图片之后，因此先按条收集，再回填。
    """
    has_example = any(b.kind == "text" and "正确示例" in b.text for b in blocks)

    items: list[dict] = []
    cur: dict | None = None

    def new_item(label: str = "", content: str = "") -> dict:
        item = {"label": label, "media": [], "content": content, "basis": ""}
        items.append(item)
        return item

    for b in blocks:
        if b.kind == "img":
            if cur is None:
                cur = new_item()
            cur["media"].extend(b.media)
            continue
        text = b.text
        m = ITEM_RE.match(text)
        if m:
            cur = new_item(m.group(1))
            continue
        m = None if has_example else LEAD_NUM_RE.match(text)
        if m:
            cur = new_item(m.group(1), text[m.end():].strip(" ：:；;"))
            continue
        if text in SKIP_TEXTS or text.strip() in SKIP_TEXTS:
            continue
        if cur is None:
            # 无序号文档（图集类）：图片先到、说明后到，先占位再回填
            cur = new_item()
        if text.startswith("隐患内容"):
            cur["content"] = re.split(r"[：:]", text, maxsplit=1)[-1].strip()
        elif text.startswith("排查依据"):
            cur["basis"] = re.split(r"[：:]", text, maxsplit=1)[-1].strip()
        elif not cur["content"]:
            cur["content"] = text.strip(" ：:；;")

    shots: list[tuple[str, str, str, str, str]] = []
    for item in items:
        for idx, media in enumerate(item["media"]):
            role = ("hazard" if idx == 0 else "example") if has_example else "hazard"
            shots.append((media, role, item["label"], item["content"], item["basis"]))
    return shots


def load_catalog() -> list[tuple[str, str, str, str]]:
    """返回 (item_code, item_name, sub_code, sub_name)。"""
    doc = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    rows: list[tuple[str, str, str, str]] = []
    for item in doc.get("items", []):
        for sub in item.get("sub_items", []):
            rows.append(
                (str(item.get("code", "")), str(item.get("name", "")),
                 str(sub.get("code", "")), str(sub.get("name", "")))
            )
    return rows


def bigrams(text: str) -> set[str]:
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def suggest(content: str, label: str, catalog: list[tuple[str, str, str, str]],
            valid_codes: set[str], *, trust_label: bool) -> tuple[str, str, str, float, str, str]:
    """返回 (item, sub, sub_name, score, source, note)。

    trust_label=True（第 3 批）：序号就是 45 项清单的子项号，能在目录里查到就直接用。
    trust_label=False（第 4/5 批）：业主明确说手册内部序号与问题清单无对应关系，只能按文案猜。
    """
    if trust_label and label and label in valid_codes:
        for item_code, _item_name, sub_code, sub_name in catalog:
            if sub_code == label:
                return item_code, sub_code, sub_name, 1.0, "label", ""
    note = "" if trust_label else f"手册内部编号 {label}，与目录无对应"
    if not trust_label and not note:
        note = "无序号"
    if content:
        target = bigrams(content)
        if target:
            best = ("", "", "", 0.0)
            for item_code, _item_name, sub_code, sub_name in catalog:
                cand = bigrams(sub_name)
                if not cand:
                    continue
                inter = len(target & cand)
                score = inter / len(cand) * 0.7 + inter / len(target) * 0.3
                if score > best[3]:
                    best = (item_code, sub_code, sub_name, round(score, 3))
            if best[3] >= 0.18:
                return (*best, "text", (note + "，按文案猜") if note else "按文案猜")
            return "", "", "", round(best[3], 3), "none", (note + "，文案也不匹配") if note else "文案不匹配"
    if trust_label and label:
        return "", "", "", 0.0, "none", f"序号 {label} 不在 578 条目录"
    return "", "", "", 0.0, "none", note or "无序号"


def save_image(blob: bytes, out_dir: Path, seq: int, role: str, *, min_side: int):
    try:
        img = Image.open(io.BytesIO(blob))
        img.load()
    except Exception:  # noqa: BLE001 - 非图片或被截断，跳过
        return None
    if img.width < min_side or img.height < min_side:
        return None
    ext = (img.format or "JPEG").lower().replace("jpeg", "jpg")
    name = f"{seq:03d}_{role}.{ext}"
    (out_dir / name).write_bytes(blob)
    return name, img.width, img.height, hashlib.sha1(blob).hexdigest()


def load_thumb(path: Path, cell: int) -> Image.Image | None:
    """读图并缩到格子里；坏图返回 None（不影响整页）。"""
    try:
        img = Image.open(path)
        img.thumbnail((cell - 8, cell - 24))
    except Exception:  # noqa: BLE001 - 坏图跳过
        return None
    return img


def contact_sheet(files: list[Path], out: Path, *, cols: int = 5, rows: int = 4,
                  cell: int = 320) -> None:
    per = cols * rows
    for page in range(0, len(files), per):
        chunk = files[page:page + per]
        sheet = Image.new("RGB", (cols * cell, rows * cell), "#111")
        draw = ImageDraw.Draw(sheet)
        for i, f in enumerate(chunk):
            img = load_thumb(f, cell)
            if img is None:
                continue
            x = (i % cols) * cell + 4
            y = (i // cols) * cell + 4
            sheet.paste(img, (x, y + 14))
            draw.text((x, y), f.stem, fill="#ffd666")
        sheet.save(out / f"contact_sheet_{page // per + 1}.jpg", quality=82)


def process(docx: Path, batch: str, *, min_side: int, out_root: Path) -> list[Shot]:
    blocks, payload = parse_docx(docx)
    raw = walk(blocks)
    trust_label = not any(b.kind == "text" and "正确示例" in b.text for b in blocks)
    catalog = load_catalog()
    valid_codes = {row[2] for row in catalog}
    out_dir = out_root / batch
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)

    seen: dict[str, str] = {}
    shots: list[Shot] = []
    seq = 0
    for media, role, label, content, basis in raw:
        blob = payload.get(media)
        if blob is None:
            continue
        sha1 = hashlib.sha1(blob).hexdigest()
        if sha1 in seen:  # 同一张图在文档里重复引用，只留一份
            continue
        saved = save_image(blob, img_dir, seq + 1, role, min_side=min_side)
        if saved is None:
            continue
        seq += 1
        name, w, h, sha1 = saved
        seen[sha1] = name
        item_code, sub_code, sub_name, score, source, note = suggest(
            content, label, catalog, valid_codes, trust_label=trust_label
        )
        shots.append(Shot(batch=batch, seq=seq, file=f"images/{name}", media=media, role=role,
                          label=label, content=content, basis=basis, width=w, height=h,
                          sha1=sha1, suggest_item=item_code, suggest_sub=sub_code,
                          suggest_name=sub_name, score=score, source=source, note=note))

    with (out_dir / "index.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["batch", "seq", "file", "role", "doc_label", "content", "basis",
                         "suggest_item", "suggest_sub", "suggest_name", "score",
                         "suggest_source", "note", "review_item", "review_sub", "review_note"])
        for s in shots:
            writer.writerow([s.batch, s.seq, s.file, s.role, s.label, s.content, s.basis,
                             s.suggest_item, s.suggest_sub, s.suggest_name, s.score,
                             s.source, s.note, "", "", ""])

    contact_sheet([img_dir / Path(s.file).name for s in shots], out_dir)
    by_role: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for s in shots:
        by_role[s.role] = by_role.get(s.role, 0) + 1
        by_source[s.source] = by_source.get(s.source, 0) + 1
    print(f"[{batch}] 保留 {len(shots)} 张（原文引用 {len(raw)} 处）→ {out_dir}")
    print(f"          角色 {by_role}，建议来源 {by_source}")
    return shots


def unzip_docx(zip_path: Path, workdir: Path) -> list[Path]:
    out: list[Path] = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename
            try:
                name = name.encode("cp437").decode("gbk")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            if not name.lower().endswith(".docx"):
                continue
            target = workdir / Path(name).name
            target.write_bytes(z.read(info))
            out.append(target)
    return out


BATCH_NAMES = {
    "01": "第三批-训练照片",
    "02": "第四批-石油化工专篇",
    "03": "第五批-精细化工专篇",
}


def main() -> int:
    ap = argparse.ArgumentParser(description="从 docx 抽内嵌图片并生成复核索引")
    ap.add_argument("--docx", action="append", default=[], help="docx 路径，可重复")
    ap.add_argument("--zip", help="含 docx 的 zip（自动解到临时目录）")
    ap.add_argument("--batch", help="批次名（单文件模式可指定）")
    ap.add_argument("--min-side", type=int, default=160, help="小于该边长的图跳过（图标/logo）")
    ap.add_argument("--out-root", type=Path, default=DATASET_DIR)
    args = ap.parse_args()

    jobs: list[tuple[Path, str]] = []
    tmp: Path | None = None
    if args.zip:
        tmp = Path(tempfile.mkdtemp(prefix="docx-"))
        for docx in sorted(unzip_docx(Path(args.zip), tmp)):
            batch = args.batch or BATCH_NAMES.get(docx.name[:2], docx.stem)
            jobs.append((docx, batch))
    for docx in args.docx:
        jobs.append((Path(docx), args.batch or Path(docx).stem))
    if not jobs:
        ap.error("需要 --docx 或 --zip")

    total = 0
    for docx, batch in jobs:
        total += len(process(docx, batch, min_side=args.min_side, out_root=args.out_root))
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n合计 {total} 张，索引见各批次 index.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())


