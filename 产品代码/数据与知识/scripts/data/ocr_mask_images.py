"""把图上的文字（含红框白字、红圈、水印）识别出来并遮掉，生成"无字版"图片。

为什么：第 3~7 批的图把缺陷名称直接烧录在画面里，模型会读字而不是看图。
本脚本 OCR 出文字位置 → 用中性色覆盖 → 另存 `images_clean/`（原图不动）。

OCR 引擎：
    vision（默认可用）：macOS Vision，离线免费，中文可用；
    qwen：走 qwen-vl-ocr（需要 MAAS_API_KEY 可用；key 失效会自动退回 vision）。
遮罩来源始终用 Vision 的 bbox（qwen 只提供文本），两者都会写进报告。

用法：
    uv run --with pyobjc-framework-Vision --with pyobjc-framework-Quartz \\
      python 产品代码/数据与知识/scripts/data/ocr_mask_images.py --batches 第七批-隐患排查图册
产物：<批次>/images_clean/*.jpg 与 <批次>/mask_report.csv
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[4]
DATA = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
FILL = (236, 236, 236)      # 遮罩颜色：浅灰，避免纯白被当成过曝
RED_MIN = 150               # 标注红：亮度够、饱和度够
RED_MAX_GB = 95              # G/B 都要压得低（锈蚀偏棕，G/B 不会这么低）
RED_DELTA = 60               # R 与 G/B 的最小差值（锈蚀通常只有 30~50）


def red_mask(img: Image.Image) -> Image.Image:
    """只圈出「标注红」（红框/红圈/红字），不碰锈迹这种棕红。"""
    r, g, b = img.split()
    bright = r.point(lambda v: 255 if v > RED_MIN else 0)
    low_g = g.point(lambda v: 255 if v < RED_MAX_GB else 0)
    low_b = b.point(lambda v: 255 if v < RED_MAX_GB else 0)
    rg = ImageChops.subtract(r, g).point(lambda v: 255 if v > RED_DELTA else 0)
    rb = ImageChops.subtract(r, b).point(lambda v: 255 if v > RED_DELTA else 0)
    mask = bright
    for layer in (low_g, low_b, rg, rb):
        mask = ImageChops.multiply(mask, layer)
    return mask.filter(ImageFilter.MaxFilter(5))


def vision_ocr(path: Path) -> list[tuple[str, tuple[float, float, float, float]]]:
    """返回 (文本, 归一化 bbox)。Vision 的 y 轴原点在左下。"""
    import Quartz
    import Vision

    url = Quartz.CFURLCreateFromFileSystemRepresentation(
        None, str(path).encode(), len(str(path).encode()), False)
    src = Quartz.CGImageSourceCreateWithURL(url, None)
    if src is None:
        return []
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(["zh-Hans", "en-US"])
    req.setUsesLanguageCorrection_(True)
    handler.performRequests_error_([req], None)
    out = []
    for obs in req.results() or []:
        cand = obs.topCandidates_(1)
        if not cand:
            continue
        bb = obs.boundingBox()
        out.append((cand[0].string(),
                    (bb.origin.x, bb.origin.y, bb.size.width, bb.size.height)))
    return out


def qwen_ocr(path: Path, client, model: str) -> str:
    prompt = "识别图中所有文字，按行返回纯文本，不要解释，不要 markdown。"
    res = client.chat_vision(path.read_bytes(), prompt, model=model, json_mode=False)
    return (res.text or "").strip()


def mask_image(img: Image.Image, boxes: list[tuple[float, float, float, float]],
               *, mask_red: bool = False) -> tuple[Image.Image, float]:
    """把文字框与标注红抹掉：用强模糊覆盖，比涂纯色更自然、不留白块。"""
    base = img.convert("RGB")
    mask = Image.new("L", base.size, 0)
    draw = ImageDraw.Draw(mask)
    w, h = base.size
    for x, y, bw, bh in boxes:
        wide = bw > 0.5                    # 整条图注带：整行一起遮
        pad = 0.012 if wide else 0.004
        left = 0 if wide else max(0, int((x - pad) * w))
        right = w if wide else min(w, int((x + bw + pad) * w))
        top = max(0, int((1 - y - bh - pad) * h))
        bottom = min(h, int((1 - y + pad) * h))
        draw.rectangle([left, top, right, bottom], fill=255)
    if mask_red:
        mask = ImageChops.lighter(mask, red_mask(base))
    blurred = base.filter(ImageFilter.GaussianBlur(16))
    return Image.composite(blurred, base, mask), 0.0


def masked_ratio(before: Image.Image, after: Image.Image) -> float:
    diff = ImageChops.difference(before.convert("RGB"), after)
    hist = diff.convert("L").point(lambda v: 255 if v > 8 else 0).histogram()
    changed = sum(hist[1:])
    return round(changed / (before.size[0] * before.size[1]), 4)


def build_client():
    from chem_inspect.llm.maas import MaasClient
    from chem_inspect.settings import Settings

    s = Settings(_env_file=str(ROOT / ".env"))
    if not s.has_key:
        return None, ""
    return (MaasClient(api_key=s.require_key(), base_url=s.maas_base_url,
                       timeout_s=60, max_retries=0), s.maas_ocr_model)


def process_batch(batch: str, *, engine: str, mask_red: bool = False) -> dict[str, int]:
    batch_dir = DATA / batch
    img_dir = batch_dir / "images"
    out_dir = batch_dir / "images_clean"
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in img_dir.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    client, ocr_model = build_client() if engine == "qwen" else (None, "")
    stats = {"total": 0, "ocr_hit": 0, "qwen_fail": 0}

    with (batch_dir / "mask_report.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "engine_used", "n_text", "text", "qwen_text",
                    "masked_ratio", "size"])
        for path in files:
            img = Image.open(path).convert("RGB")
            ocred = vision_ocr(path)
            boxes = [b for _, b in ocred]
            texts = [t for t, _ in ocred]
            qwen_text = ""
            used = "vision"
            if client is not None:
                try:
                    qwen_text = qwen_ocr(path, client, ocr_model)
                    used = "qwen+vision"
                except Exception as exc:  # noqa: BLE001 - key 失效/超时都退回 vision
                    qwen_text = f"FAILED: {type(exc).__name__}"
                    stats["qwen_fail"] += 1
            clean, _ = mask_image(img, boxes, mask_red=mask_red)
            clean.save(out_dir / f"{path.stem}.jpg", quality=92)
            ratio = masked_ratio(img, clean)
            w.writerow([path.name, used, len(texts), " | ".join(texts)[:120],
                        qwen_text[:120], ratio, f"{img.size[0]}x{img.size[1]}"])
            stats["total"] += 1
            stats["ocr_hit"] += 1 if texts else 0
    print(f"[{batch}] {stats['total']} 张，识别到文字 {stats['ocr_hit']} 张，"
          f"qwen 失败 {stats['qwen_fail']} 张 → {out_dir}")
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="OCR 出图上的文字并遮掉，生成无字版")
    ap.add_argument("--batches", nargs="*", help="批次目录名，默认全部含 images 的批次")
    ap.add_argument("--engine", choices=["qwen", "vision"], default="qwen",
                    help="qwen=先用 qwen-vl-ocr 取文本（失败退回 vision）")
    ap.add_argument("--mask-red", action="store_true", help="额外遮红圈/红箭头（默认只遮文字）")
    args = ap.parse_args()

    batches = args.batches or [p.name for p in DATA.iterdir() if (p / "images").is_dir()]
    for batch in batches:
        process_batch(batch, engine=args.engine, mask_red=args.mask_red)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
