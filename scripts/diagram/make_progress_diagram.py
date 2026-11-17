"""生成「当前进度 + 未完成事项」流程节点图。

用法：uv run python scripts/diagram/make_progress_diagram.py
产物：docs/images/进度与未完成-2026-11-15.png
"""

from __future__ import annotations

import itertools
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "images" / "进度与未完成-2026-11-15.png"

W, H = 2400, 2030
MARGIN = 90
SANS = "/System/Library/Fonts/STHeiti Medium.ttc"

BG = "#141413"
CARD = "#1A1A19"
FG = "#EDEBE6"
MUTED = "#B4B2A9"
DIM = "#7E7C75"
GREEN = "#5DCAA5"
AMBER = "#FAC775"
RED = "#F09595"
BLUE = "#85B7EB"
PURPLE = "#AFA9EC"

STATUS = {"done": (GREEN, "已完成"), "doing": (AMBER, "进行中"),
          "todo": (RED, "待办"), "blocked": (RED, "阻塞")}

_cache: dict[int, ImageFont.FreeTypeFont] = {}


def font(size: int) -> ImageFont.FreeTypeFont:
    if size not in _cache:
        _cache[size] = ImageFont.truetype(SANS, size)
    return _cache[size]


def text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], value: str, size: int,
         color: str = FG) -> None:
    draw.text(xy, value, font=font(size), fill=color)


def arrow(draw: ImageDraw.ImageDraw, points: list[tuple[int, int]], color: str = "#6C6A64") -> None:
    for (x1, y1), (x2, y2) in itertools.pairwise(points):
        draw.line([(x1, y1), (x2, y2)], fill=color, width=4)
    (px, py), (qx, qy) = points[-2], points[-1]
    if qy != py:
        step = 1 if qy > py else -1
        draw.polygon([(qx, qy), (qx - 10, qy - 17 * step), (qx + 10, qy - 17 * step)], fill=color)
    else:
        step = 1 if qx > px else -1
        draw.polygon([(qx, qy), (qx - 17 * step, qy - 10), (qx - 17 * step, qy + 10)], fill=color)


def node(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, title: str,
         lines: list[str], accent: str) -> None:
    draw.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=CARD, outline=accent, width=2)
    draw.rounded_rectangle([x, y, x + w, y + 42], radius=16, fill="#232320")
    text(draw, (x + 18, y + 11), title, 22, accent)
    for i, ln in enumerate(lines):
        text(draw, (x + 18, y + 56 + i * 28), ln, 18, MUTED)


def lane_title(draw: ImageDraw.ImageDraw, y: int, no: str, title: str, note: str,
               color: str) -> None:
    text(draw, (MARGIN, y), f"{no} {title}", 27, color)
    text(draw, (MARGIN, y + 36), note, 18, DIM)


def row(draw: ImageDraw.ImageDraw, y: int, h: int, items: list[tuple[str, list[str], str]],
        *, gap: int = 26) -> list[tuple[int, int, int]]:
    n = len(items)
    w = (W - 2 * MARGIN - (n - 1) * gap) // n
    boxes = []
    for i, (title, lines, status) in enumerate(items):
        x = MARGIN + i * (w + gap)
        node(draw, x, y, w, h, title, lines, STATUS[status][0])
        boxes.append((x + w // 2, x, w))
        if i:
            arrow(draw, [(x - gap + 4, y + h // 2), (x - 6, y + h // 2)])
    return boxes


def main() -> int:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    text(draw, (MARGIN, 54), "化工巡检 Agent · 进度与未完成事项", 50, FG)
    text(draw, (MARGIN, 122),
         "2026-11-15 · 单图链路已上线（预筛 + 复核 + 仲裁）· 训练素材已抽 549 张", 23, MUTED)

    lx = MARGIN
    for key in ("done", "doing", "todo"):
        color, label = STATUS[key]
        draw.rounded_rectangle([lx, 172, lx + 26, 198], radius=8, outline=color, width=2, fill=CARD)
        text(draw, (lx + 36, 176), label, 19, color)
        lx += 130
    draw.line([(MARGIN, 224), (W - MARGIN, 224)], fill="#2E2E2B", width=2)

    # ① 线上主链路
    lane_title(draw, 252, "①", "线上主链路（已交付，可演示）",
               "单图：1 次预筛 + N 个子项 + 复核 + 仲裁，前端可见思考链", GREEN)
    r1 = row(draw, 330, 150, [
        ("上传建帧", ["对话式 ChatPage", "sha256 去重"], "done"),
        ("预处理 + 门禁", ["模糊/过暗 → 重拍", "0 次模型调用"], "done"),
        ("适用性预筛", ["1 次调用判大类", "不在画面 → 整类跳过"], "done"),
        ("逐子项判定", ["9 子项各 1 次", "输出 JSON + bbox"], "done"),
    ])
    arrow(draw, [(r1[3][0], 480), (r1[3][0], 512)])
    row(draw, 512, 150, [
        ("二次确认", ["换模型裁剪复核", "否决不加分，只降"], "done"),
        ("重复仲裁", ["IoU ≥ 0.5 视为同处", "只留最高分，其余转人工"], "done"),
        ("落库 + 思考链", ["trace_json 逐步落库", "前端时间轴回放"], "done"),
        ("原生打包", ["App + DMG 单一副本", "~/Applications"], "done"),
    ])
    text(draw, (MARGIN, 678),
         "实测一张法兰图：旧逻辑 4 条（含重复 6.9、错归 11.7）→ 现在 2 条，错类不再进隐患表", 19, DIM)

    # ② 数据
    lane_title(draw, 742, "②", "训练数据（业主 5 批素材）",
               "第 1/2 批已入库；第 3-5 批从 docx 内嵌图抽出", PURPLE)
    row(draw, 820, 150, [
        ("第 1/2 批照片", ["96 / 51 张", "已入库 94 / 47（去重）"], "done"),
        ("第 3 批 docx", ["17 张 + labels.csv", "真值取文档序号"], "done"),
        ("第 4 批 docx", ["314 张 = 157 隐患", "+ 157 正确示例"], "doing"),
        ("第 5 批 docx", ["218 张 = 109 隐患", "+ 109 正确示例"], "doing"),
    ])
    text(draw, (MARGIN, 986),
         "第 3-5 批都是「隐患图 + 正确示例」成对 → 首次拿到 266 张负样本", 19, DIM)

    # ③ 目录与规则
    lane_title(draw, 1050, "③", "判据目录与提示词", "缺失条目按训练文档正文补录", BLUE)
    row(draw, 1128, 150, [
        ("目录补录", ["578 → 586 条", "补 1.3/1.4/7.15/19.10/20.2/20.3/29.11/33.19"], "done"),
        ("提示词纪律", ["红圈/水印/图上文字", "一律不算判据"], "done"),
        ("视觉自动归类", ["实测仅 29% 与真值一致", "只当候选生成器"], "blocked"),
        ("正文打标签", ["IDF 匹配 + 人工复核", "第 4/5 批采用"], "doing"),
    ])

    # ④ 未完成
    lane_title(draw, 1358, "④", "未完成（按依赖排序）",
               "上一步不完成，下一步无法开工", AMBER)
    arrow(draw, [(MARGIN + 40, 1300), (MARGIN + 40, 1352)], "#6C6A64")
    r4 = row(draw, 1436, 152, [
        ("1 · 549 张人工复核", ["404 候选 + 142 空白", "填 review_sub"], "todo"),
        ("2 · 负样本基线", ["266 张正确示例", "算误报率 / ROC"], "todo"),
        ("3 · 置信度校准", ["阈值 0.45/0.60/0.75", "按实测命中率定"], "todo"),
        ("4 · 扩检查项", ["2 项 9 子项 → 更多", "先补判据 + 样本"], "todo"),
    ])
    arrow(draw, [(r4[2][0], 1588), (r4[2][0], 1620)])
    row(draw, 1620, 152, [
        ("5 · 按点位筛子项", ["单帧 10 次 → 3~5 次", "降本"], "todo"),
        ("6 · 复核结果回流", ["人工结论喂回判据/样本", "闭环唯一路径"], "todo"),
        ("7 · 视频 / 连续帧", ["抽帧 + 跨帧去重", "现在只跑单图"], "todo"),
        ("8 · Windows 包", ["Inno Setup 未验证", "目前只有 macOS DMG"], "todo"),
    ])

    draw.line([(MARGIN, 1836), (W - MARGIN, 1836)], fill="#2E2E2B", width=2)
    text(draw, (MARGIN, 1856),
         "口径：一张图可出多条隐患（几处真实缺陷就几条），只清重复与错归大类，不做同大类合并。", 19, MUTED)
    text(draw, (MARGIN, 1896),
         "成本：单帧上限 10 次调用（1 次预筛 + 9 个子项）；预筛命中的大类少时实际更省。", 19, MUTED)
    text(draw, (MARGIN, 1936),
         "阻塞：缺现场同分布标注图；负样本刚有 266 张但基线未跑 → 误报率仍给不出。", 19, RED)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT)
    print(f"✓ {OUT}  {img.size[0]}×{img.size[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

