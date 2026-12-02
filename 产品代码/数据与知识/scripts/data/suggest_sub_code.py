"""用视觉模型只看画面，给每张图猜 45 项子项（不依赖 docx 正文与图内文字）。

背景：第 4/5 批图的缺陷描述是烧录在图上（红框+白字），按文字归类等于抄答案；
业主也明确「序号与问题清单无对应关系」。所以这里改成：**模型只看画面**先写一句
客观描述，再用描述去匹配 586 条子项目录，得到候选（供人工确认）。

用法：
    uv run python 产品代码/数据与知识/scripts/data/suggest_sub_code.py --batch 第三批-训练照片
    uv run python 产品代码/数据与知识/scripts/data/suggest_sub_code.py --batch 第四批-石油化工专篇 --role hazard --limit 10
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from chem_inspect import imaging
from chem_inspect.llm.maas import MaasClient
from chem_inspect.settings import Settings

ROOT = Path(__file__).resolve().parents[4]
DATA = ROOT / "本地私有" / "运行数据" / "data" / "datasets" / "local" / "45项"
CATALOG = ROOT / "产品代码/数据与知识/config" / "sub_items_catalog.yaml"
DEFAULT_MODEL = "qwen3-vl-plus"
LONG_SIDE = 1280

PROMPT = """你是化工现场隐患识别的图像标注员。只根据画面本身描述你看到的东西。

【硬性纪律】
1. 禁止读取或复述画面里的任何文字：图注文字、白底红字说明、红圈、箭头、水印、公众号名都不要念。
   「联轴器未设置安全防护罩」这种字如果出现在图上，也不能作为你判断的依据，只能看你自己的观察。
2. 只描述实体：设备是什么、在哪、什么状态；看不清就说不确定。
3. 不要猜检查项编号，只写设备与现象。

【输出】只输出一行 JSON：
{"device": "设备/部位名称", "state": "你看到的客观状态（30字以内）", "defect": "疑似缺陷或'未见异常'", "visible": true}
"""


def load_catalog() -> list[tuple[str, str, str, str]]:
    doc = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    return [
        (str(it["code"]), str(it["name"]), str(s["code"]), str(s["name"]))
        for it in doc["items"] for s in it["sub_items"]
    ]


def bigrams(text: str) -> set[str]:
    text = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def rank(desc: str, catalog: list[tuple[str, str, str, str]], top: int = 3):
    target = bigrams(desc)
    scored = []
    for item_code, item_name, sub_code, sub_name in catalog:
        cand = bigrams(sub_name + item_name)
        if not cand or not target:
            continue
        inter = len(target & cand)
        score = inter / len(cand) * 0.5 + inter / len(target) * 0.5
        if inter:
            scored.append((round(score, 3), item_code, sub_code, sub_name))
    scored.sort(reverse=True)
    return scored[:top]


RERANK_PROMPT = """你正在给一张化工现场照片选检查项。只能依据画面本身判断。

【硬性纪律】
1. 禁止读图上文字：白底红字说明、红圈、箭头、水印都不算证据，只描述/判断你自己看到的实体状态。
2. 只能从下面候选清单里选，或回答无法判断。

【候选清单】
{candidates}

【输出】只输出一行 JSON：
{{"pick": "子项编号 或 null", "confidence": 0.0-1.0, "reason": "为什么是这个（20字内）"}}
"""


def build_candidates(ranked: list[tuple[float, str, str, str]],
                     catalog: list[tuple[str, str, str, str]]) -> str:
    lines = []
    for i, (_score, _item, sub_code, sub_name) in enumerate(ranked, 1):
        lines.append(f"{i}. {sub_code} {sub_name}")
    return "\n".join(lines) if lines else "（无候选）"


def rerank_one(client: MaasClient, res: dict, catalog: list[tuple[str, str, str, str]],
               img_root: Path, model: str) -> dict:
    ranked = rank(res.get("vision", ""), catalog, top=8)
    if not ranked:
        return {**res, "pick": "", "pick_conf": 0.0, "pick_reason": "描述为空，无法给候选"}
    prompt = RERANK_PROMPT.format(candidates=build_candidates(ranked, catalog))
    path = img_root / Path(res["file"]).name
    try:
        img = imaging.load_image(path.read_bytes())
        payload = imaging.to_jpeg(imaging.resize_long_side(img, LONG_SIDE))
        out = client.chat_vision(payload, prompt, model=model, json_mode=True)
        data = json.loads(out.text.strip().strip("`").removeprefix("json"))
        pick = str(data.get("pick") or "").strip()
        conf = float(data.get("confidence") or 0.0)
        reason = str(data.get("reason") or "")[:60]
    except Exception as exc:  # noqa: BLE001
        return {**res, "pick": "", "pick_conf": 0.0,
                "pick_reason": f"{type(exc).__name__}: {exc}"[:80]}
    if pick.lower() in {"null", "none", "无法判断"}:
        pick = ""
    return {**res, "pick": pick, "pick_conf": conf, "pick_reason": reason,
            "cands": ",".join(c[2] for c in ranked)}


HIER_ITEM_PROMPT = """这是化工现场照片。请从下面 45 个检查大类里选出画面中最主要的设备属于哪一类。

【硬性纪律】
1. 禁止读图上文字：白底红字、红圈、箭头、水印都**不是**判据，只看实体。
2. 只能从清单里选；画面里没有清单内的设备就回答 null。

【清单】
{items}

【输出】只输出一行 JSON：{{"item": "CI-xx 或 null", "reason": "20字内"}}
"""

HIER_SUB_PROMPT = """这是一张化工现场照片，已确定设备大类为「{item_name}」。
请从中选出画面里最符合的那一个子项（缺陷条目）。

【硬性纪律】
1. 禁止读图上文字：白底红字、红圈、箭头、水印都**不是**判据，只看实体状态。
2. 只能从清单里选；都对不上就回答 null。

【清单】
{subs}

【输出】只输出一行 JSON：{{"sub": "编号 或 null", "confidence": 0.0-1.0, "reason": "20字内"}}
"""


def hier_one(client: MaasClient, res: dict, catalog: list[tuple[str, str, str, str]],
             img_root: Path, model: str) -> dict:
    path = img_root / Path(res["file"]).name
    try:
        img = imaging.load_image(path.read_bytes())
        payload = imaging.to_jpeg(imaging.resize_long_side(img, LONG_SIDE))
    except Exception as exc:  # noqa: BLE001
        return {**res, "pick": "", "pick_conf": 0.0, "pick_reason": f"读图失败: {exc}"[:60]}

    items = {}
    for item_code, item_name, sub_code, sub_name in catalog:
        items.setdefault(item_code, (item_name, []))[1].append((sub_code, sub_name))
    item_lines = "\n".join(f"{code} {name}" for code, (name, _) in items.items())
    try:
        out = client.chat_vision(payload, HIER_ITEM_PROMPT.format(items=item_lines),
                                 model=model, json_mode=True)
        pick_item = str(json.loads(out.text.strip().strip("`").removeprefix("json"))
                        .get("item") or "").strip()
    except Exception as exc:  # noqa: BLE001
        return {**res, "pick": "", "pick_conf": 0.0, "pick_reason": f"大类失败: {exc}"[:60]}
    if pick_item not in items:
        return {**res, "pick": "", "pick_conf": 0.0, "pick_reason": f"大类返回 {pick_item or 'null'}"}

    item_name, subs = items[pick_item]
    sub_lines = "\n".join(f"{code} {name}" for code, name in subs)
    try:
        out2 = client.chat_vision(payload, HIER_SUB_PROMPT.format(item_name=item_name, subs=sub_lines),
                                  model=model, json_mode=True)
        data = json.loads(out2.text.strip().strip("`").removeprefix("json"))
        pick = str(data.get("sub") or "").strip()
        conf = float(data.get("confidence") or 0.0)
        reason = str(data.get("reason") or "")[:60]
    except Exception as exc:  # noqa: BLE001
        return {**res, "pick": "", "pick_conf": 0.0, "pick_reason": f"子项失败: {exc}"[:60]}
    if pick.lower() in {"null", "none"}:
        pick = ""
    return {**res, "pick": pick, "pick_conf": conf,
            "pick_reason": f"[{pick_item}] {reason}", "cands": pick_item}

def build_client() -> MaasClient:
    s = Settings(_env_file=str(ROOT / ".env"))
    if not s.has_key:
        raise SystemExit("未找到 MAAS_API_KEY：请检查项目根目录 .env")
    return MaasClient(api_key=s.require_key(), base_url=s.maas_base_url,
                      timeout_s=120, max_retries=1)


def run_one(client: MaasClient, row: dict, img_root: Path, model: str) -> dict:
    path = img_root / Path(row["file"]).name
    started = time.perf_counter()
    try:
        img = imaging.load_image(path.read_bytes())
        payload = imaging.to_jpeg(imaging.resize_long_side(img, LONG_SIDE))
    except Exception as exc:  # noqa: BLE001
        return {**row, "vision": "", "latency_ms": 0, "error": f"读图失败: {exc}"}
    try:
        res = client.chat_vision(payload, PROMPT, model=model, json_mode=True)
        data = json.loads(res.text.strip().strip("`").removeprefix("json"))
        desc = f"{data.get('device', '')} {data.get('state', '')} {data.get('defect', '')}".strip()
        err = ""
    except Exception as exc:  # noqa: BLE001 - 单张失败不中断整批
        desc, err = "", f"{type(exc).__name__}: {exc}"[:120]
    return {**row, "vision": desc, "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": err}


def main() -> int:
    ap = argparse.ArgumentParser(description="视觉模型只看画面，猜子项候选")
    ap.add_argument("--batch", required=True, help="本地私有/运行数据/data/datasets/local/45项 下的批次目录名")
    ap.add_argument("--role", choices=["hazard", "example"], help="只跑某一类")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 张（调试用）")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--rerank", action="store_true", help="第二轮：把前 8 个候选交给模型看图定夺")
    ap.add_argument("--hier", action="store_true", help="两级闭环：先选 45 大类，再选该类子项")
    args = ap.parse_args()

    batch_dir = DATA / args.batch
    rows = list(csv.DictReader((batch_dir / "index.csv").open(encoding="utf-8-sig")))
    if args.role:
        rows = [r for r in rows if r["role"] == args.role]
    if args.limit:
        rows = rows[: args.limit]

    client = build_client()
    catalog = load_catalog()
    print(f"{args.batch}: {len(rows)} 张，模型 {args.model}，并发 {args.workers}")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda r: run_one(client, r, batch_dir / "images", args.model), rows))
        if args.rerank:
            print("第二轮：候选重排…")
            results = list(pool.map(
                lambda r: rerank_one(client, r, catalog, batch_dir / "images", args.model),
                results,
            ))
        if args.hier:
            print("两级闭环：先 45 大类、再类内子项…")
            results = list(pool.map(
                lambda r: hier_one(client, r, catalog, batch_dir / "images", args.model),
                results,
            ))

    tag = "hier" if args.hier else ("rerank" if args.rerank else "desc")
    out = batch_dir / f"vision_{args.role or 'all'}_{tag}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        header = ["batch", "seq", "file", "role", "doc_label", "vision", "latency_ms", "error",
                  "top1_sub", "top1_name", "top1_score", "top2_sub", "top2_score",
                  "top3_sub", "top3_score"]
        if args.rerank or args.hier:
            header += ["pick", "pick_conf", "pick_reason", "cands"]
        header.append("review_sub")
        w.writerow(header)
        for r in results:
            ranked = rank(r["vision"], catalog) if r["vision"] else []
            cells = [r["batch"], r["seq"], f"images/{Path(r['file']).name}", r["role"],
                     r["doc_label"], r["vision"], r["latency_ms"], r["error"]]
            for i in range(3):
                if i < len(ranked):
                    _score, _item, sub_code, sub_name = ranked[i]
                    cells += [sub_code, sub_name if i == 0 else "", _score]
                else:
                    cells += ["", "", ""]
            if args.rerank or args.hier:
                cells += [r.get("pick", ""), r.get("pick_conf", 0.0), r.get("pick_reason", ""),
                          r.get("cands", "")]
            cells.append("")
            w.writerow(cells)

    ok = sum(1 for r in results if r["vision"])
    hit = sum(1 for r in results if r["vision"] and rank(r["vision"], catalog))
    print(f"完成 {ok}/{len(results)} 张，其中 {hit} 张至少匹配到一个候选 → {out}")
    if results:
        print(f"平均时延 {sum(r['latency_ms'] for r in results)/max(ok,1):.0f} ms")
    if args.rerank or args.hier:
        praised = [r for r in results if r.get("pick")]
        right = [r for r in praised if r["pick"] == r["doc_label"]]
        print(f"重排给出结论 {len(praised)} 张，与文档序号一致 {len(right)} 张")
        if praised:
            print(f"  一致率（仅看给出结论的）: {len(right)/len(praised)*100:.0f}%")
            print(f"  相对全部 {len(results)} 张的命中率: {len(right)/len(results)*100:.0f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
