"""生成「一张图片进去 → 出结果」的竖版流程节点图（当前实现）。

用法：uv run python 产品代码/数据与知识/scripts/diagram/make_pipeline_vertical_diagram.py
产物：项目文档/images/单图判定竖向流程-2026-11-15.png
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[4]
OUT = ROOT / "项目文档" / "images" / "单图判定竖向流程-2026-11-15.png"

W = 1560
MARGIN = 130
NODE_W = W - 2 * MARGIN
SANS = "/System/Library/Fonts/STHeiti Medium.ttc"

BG = "#141413"
CARD = "#1A1A19"
HEAD = "#232320"
FG = "#EDEBE6"
MUTED = "#B4B2A9"
DIM = "#7E7C75"
GREEN = "#5DCAA5"
AMBER = "#FAC775"
RED = "#F09595"
BLUE = "#85B7EB"
PURPLE = "#AFA9EC"

STATUS = {"done": (GREEN, "已上线"), "doing": (AMBER, "部分完成"),
          "todo": (RED, "未完成"), "skip": (DIM, "旁路")}

_cache: dict[int, ImageFont.FreeTypeFont] = {}


def font(size: int) -> ImageFont.FreeTypeFont:
    if size not in _cache:
        _cache[size] = ImageFont.truetype(SANS, size)
    return _cache[size]


def text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], value: str, size: int,
         color: str = FG) -> None:
    draw.text(xy, value, font=font(size), fill=color)


def down_arrow(draw: ImageDraw.ImageDraw, cx: int, y1: int, y2: int, color: str = "#6C6A64") -> None:
    draw.line([(cx, y1), (cx, y2)], fill=color, width=4)
    draw.polygon([(cx, y2 + 2), (cx - 11, y2 - 16), (cx + 11, y2 - 16)], fill=color)


def vnode(draw: ImageDraw.ImageDraw, y: int, no: str, title: str, lines: list[str],
          status: str, note: str = "", note_color: str = AMBER) -> int:
    color, label = STATUS[status]
    h = 96 + 27 * len(lines) + (34 if note else 0)
    draw.rounded_rectangle([MARGIN, y, MARGIN + NODE_W, y + h], radius=16,
                           fill=CARD, outline=color, width=2)
    draw.rounded_rectangle([MARGIN, y, MARGIN + NODE_W, y + 44], radius=16, fill=HEAD)
    text(draw, (MARGIN + 22, y + 10), f"{no}  {title}", 24, color)
    text(draw, (MARGIN + NODE_W - 116, y + 13), label, 18, color)
    for i, ln in enumerate(lines):
        text(draw, (MARGIN + 24, y + 58 + i * 27), ln, 18, MUTED)
    if note:
        text(draw, (MARGIN + 24, y + 58 + 27 * len(lines) + 6), f"注：{note}", 17, note_color)
    return y + h


NODES: list[dict] = [
    {"no": "1", "title": "图片进入", "status": "done",
         "lines": ["对话页拖入图片 / POST /api/v1/tasks/{id}/frames",
                "校验格式与大小 → sha256 去重 → 建 Frame(pending)"]},
    {"no": "2", "title": "读图 + 预处理", "status": "done",
         "lines": ["EXIF 校正 → 长边 1280（近景/丝扣/铭牌类 1600）",
                "同时生成证据裁剪用工作图"]},
    {"no": "3", "title": "质量门禁", "status": "done",
         "lines": ["模糊 / 过暗 / 过曝 / 低对比 / 短边过小 → 直接「需重拍」",
                "门禁不通过：0 次模型调用，不产生隐患事件"]},
    {"no": "4", "title": "适用性预筛（1 次调用）", "status": "done",
         "lines": ["问：画面里出现了哪些大类设备（45 类）",
                "不在画面的大类 → 整类跳过；全都没有 → 出 1 条「无判定对象」转人工"],
         "note": "预筛失败（超时/JSON 坏）退回全量，不把整帧误判为无隐患"},
    {"no": "5", "title": "判定调度", "status": "doing",
         "lines": ["按预筛命中的大类展开子项清单",
                "当前只有 CI-06 法兰 / CI-11 防爆电气 = 2 项 9 子项"],
         "note": "扩检查项未完成：其余 43 项缺判据与样本，暂不启用"},
    {"no": "6", "title": "逐子项判定（每项 1 次调用）", "status": "done",
         "lines": ["一次只问一个子项：present / confidence / evidence / bbox",
                "并发 4；单帧上限 10 次（1 预筛 + 9 子项）"]},
    {"no": "7", "title": "规则裁决", "status": "done",
         "lines": ["置信 < 0.45 丢弃；< 0.75 判隐患但强制人工",
                "present=false 且把握 < 0.60 → 「不可判定」，不当正常放行"],
         "note": "阈值 0.45/0.60/0.75 是拍的值，未做 ROC 校准"},
    {"no": "8", "title": "二次确认（换模型裁剪复核）", "status": "done",
         "lines": ["qwen3.5-omni-plus 看 bbox 裁出的近景块，独立判一次",
                "否决 → 降级为「复核未通过」转人工；置信取 min(首判, 复核)"],
         "note": "复核偏严会误杀真缺陷（6.13 丝扣外露曾被否）"},
    {"no": "9", "title": "重复判定仲裁", "status": "done",
         "lines": ["同帧多条隐患且 bbox IoU ≥ 0.5 → 视为同一处缺陷",
                "只留置信最高一条；其余「重复判定·已并入 X」并转人工"],
         "note": "参数 dedupe_iou=0.5 未针对现场图调过"},
    {"no": "10", "title": "落库", "status": "done",
         "lines": ["events（含 item/sub/模式/等级/理由/证据图）",
                "frames.trace_json 逐步记录，供前端回放"]},
    {"no": "11", "title": "出结果（对话气泡）", "status": "done",
         "lines": ["只平铺「疑似隐患」卡片：隐患置信（模型自评）+ 理由 + 证据图",
                "其余项收进「其余 N 项」折叠；附思考链时间轴"]},
    {"no": "12", "title": "下游消费", "status": "done",
         "lines": ["看板复核（通过/驳回必填原因）→ 统计 → CSV 导出",
                "伪装成单图接口 POST /detect_single 给玄创平台"]},
    {"no": "13", "title": "精度现状与缺环", "status": "doing",
         "lines": ["一张法兰图：旧 4 条（含重复 6.9、错归 11.7）→ 现 2 条",
                "缺：负样本基线未跑 → 误报率给不出；置信度未校准"],
         "note": "266 张正确示例已就绪，基线可随时开跑"},
]


def main() -> int:
    pad_top, gap = 250, 54
    heights = [96 + 27 * len(n["lines"]) + (34 if n.get("note") else 0) for n in NODES]
    total = pad_top + sum(heights) + gap * (len(NODES) - 1) + 220
    img = Image.new("RGB", (W, total), BG)
    draw = ImageDraw.Draw(img)

    text(draw, (MARGIN, 52), "一张图片 → 出结果 · 单图判定流程", 46, FG)
    text(draw, (MARGIN, 116), "2026-11-15 当前实现 · 45 项试点 2 类 9 子项 · qwen3-vl-plus", 22, MUTED)

    lx = MARGIN
    for key in ("done", "doing", "todo"):
        color, label = STATUS[key]
        draw.rounded_rectangle([lx, 166, lx + 24, 192], radius=8, outline=color, width=2, fill=CARD)
        text(draw, (lx + 34, 169), label, 18, color)
        lx += 140
    draw.line([(MARGIN, 218), (W - MARGIN, 218)], fill="#2E2E2B", width=2)

    cx = W // 2
    y = pad_top
    for i, n in enumerate(NODES):
        bottom = vnode(draw, y, n["no"], n["title"], n["lines"], n["status"],
                       n.get("note", ""), n.get("note_color", AMBER))
        if i < len(NODES) - 1:
            down_arrow(draw, cx, bottom + 6, bottom + gap - 6)
        y = bottom + gap

    y += 6
    draw.line([(MARGIN, y), (W - MARGIN, y)], fill="#2E2E2B", width=2)
    text(draw, (MARGIN, y + 24), "单帧成本：1 次预筛 + 命中大类的子项数（当前上限 10 次）", 19, MUTED)
    text(draw, (MARGIN, y + 62),
         "口径：一图可出多条隐患（几处真实缺陷就几条），只清重复与错归大类，不做同大类合并", 19, MUTED)
    text(draw, (MARGIN, y + 100),
         "阻塞：缺现场同分布标注图；负样本刚有 266 张但基线未跑 → 误报率仍给不出", 19, RED)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT)
    print(f"✓ {OUT}  {img.size[0]}×{img.size[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

