"""白底竖版单图流程（带菱形判断框）：一张图进 → 出结果。

用法：uv run python 产品代码/数据与知识/scripts/diagram/make_single_image_decision_diagram.py
产物：项目文档/images/单图判定流程图-判断框-2026-11-15.png
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[4]
OUT = ROOT / "项目文档" / "images" / "单图判定流程图-判断框-2026-11-15.png"

W = 1500
SPINE_X, SPINE_W = 170, 560
RIGHT_X, RIGHT_W = 900, 430
SANS = "/System/Library/Fonts/STHeiti Medium.ttc"

BG = "#FFFFFF"
BOX = "#F7F8FA"
BOX_EDGE = "#33383D"
DIA = "#FFFBF2"
DIA_EDGE = "#C98A16"
LINE = "#4A4F55"
FG = "#1F2226"
MUTED = "#5B6066"
RED = "#C0392B"
GREEN = "#1E7B4F"

_cache: dict[int, ImageFont.FreeTypeFont] = {}


def font(size: int) -> ImageFont.FreeTypeFont:
    if size not in _cache:
        _cache[size] = ImageFont.truetype(SANS, size)
    return _cache[size]


def text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], value: str, size: int,
         color: str = FG) -> None:
    draw.text(xy, value, font=font(size), fill=color)


def center_text(draw: ImageDraw.ImageDraw, cx: int, y: int, value: str, size: int,
                color: str = FG) -> None:
    w = draw.textlength(value, font=font(size))
    text(draw, (int(cx - w / 2), y), value, size, color)


def arrow(draw: ImageDraw.ImageDraw, x: int, y1: int, y2: int, color: str = LINE) -> None:
    draw.line([(x, y1), (x, y2)], fill=color, width=3)
    draw.polygon([(x, y2 + 2), (x - 9, y2 - 14), (x + 9, y2 - 14)], fill=color)


def branch(draw: ImageDraw.ImageDraw, x1: int, y: int, x2: int, label: str, color: str) -> None:
    draw.line([(x1, y), (x2, y)], fill=color, width=3)
    draw.polygon([(x2 + 2, y), (x2 - 14, y - 9), (x2 - 14, y + 9)], fill=color)
    w = draw.textlength(label, font=font(19))
    text(draw, (int((x1 + x2) / 2 - w / 2), y - 30), label, 19, color)


def rect_node(draw: ImageDraw.ImageDraw, y: int, h: int, title: str, lines: list[str],
              edge: str = BOX_EDGE) -> int:
    draw.rounded_rectangle([SPINE_X, y, SPINE_X + SPINE_W, y + h], radius=14,
                           fill=BOX, outline=edge, width=2)
    text(draw, (SPINE_X + 24, y + 16), title, 25, FG)
    for i, ln in enumerate(lines):
        text(draw, (SPINE_X + 24, y + 56 + i * 26), ln, 18, MUTED)
    return y + h


def diamond_node(draw: ImageDraw.ImageDraw, y: int, h: int, title: str,
                 lines: list[str]) -> tuple[int, int]:
    cx, cy = SPINE_X + SPINE_W // 2, y + h // 2
    hw = SPINE_W // 2
    draw.polygon([(cx, y), (cx + hw, cy), (cx, cy + h), (cx - hw, cy)],
                 fill=DIA, outline=DIA_EDGE)
    center_text(draw, cx, cy - 34, title, 24, "#7A4E00")
    for i, ln in enumerate(lines):
        center_text(draw, cx, cy - 4 + i * 22, ln, 16, MUTED)
    return y + h, cx


def side_node(draw: ImageDraw.ImageDraw, y: int, h: int, title: str, lines: list[str],
              color: str = RED) -> None:
    draw.rounded_rectangle([RIGHT_X, y, RIGHT_X + RIGHT_W, y + h], radius=12,
                           fill="#FFFFFF", outline=color, width=2, )
    text(draw, (RIGHT_X + 18, y + 12), title, 21, color)
    for i, ln in enumerate(lines):
        text(draw, (RIGHT_X + 18, y + 46 + i * 24), ln, 17, MUTED)


def main() -> int:
    img = Image.new("RGB", (W, 3000), BG)
    draw = ImageDraw.Draw(img)

    text(draw, (SPINE_X, 46), "一张图片 → 出结果 · 单图判定流程", 42, FG)
    text(draw, (SPINE_X, 104), "当前实现（2026-11-15）· 试点 2 类 9 子项 · qwen3-vl-plus · 长边 1280", 20, MUTED)
    draw.line([(SPINE_X, 150), (RIGHT_X + RIGHT_W, 150)], fill="#D8DCE1", width=2)

    cx = SPINE_X + SPINE_W // 2
    gap = 56
    y = 190

    # 1 入口
    y2 = rect_node(draw, y, 96, "① 图片进入",
                   ["对话页拖入图片 / POST /tasks/{id}/frames；校验格式与大小"])
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 2 重复判断
    y2, _ = diamond_node(draw, y, 150, "同一任务内重复图？", ["sha256 已入过则跳过"])
    side_node(draw, y2 - 116, 88, "跳过，不重复判定", ["返回已有 frame_id"])
    branch(draw, cx + SPINE_W // 2, y + 75, RIGHT_X, "是", GREEN)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 3 预处理
    y2 = rect_node(draw, y, 96, "② 读图 + 预处理",
                   ["EXIF 校正 → 长边 1280（近景/丝扣/铭牌 1600）"])
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 4 质量门禁
    y2, _ = diamond_node(draw, y, 150, "③ 质量门禁合格？", ["模糊/过暗/过曝/低对比/过小"])
    side_node(draw, y2 - 116, 88, "需重拍（0 次模型调用）", ["不产生隐患事件，任务标记失败"])
    branch(draw, cx + SPINE_W // 2, y + 75, RIGHT_X, "否", RED)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 5 预筛
    y2, _ = diamond_node(draw, y, 170, "④ 画面里有目标大类？", ["1 次调用预筛 45 类（CI-06/CI-11…）"])
    side_node(draw, y2 - 126, 100, "无判定对象 → 转人工", ["出 1 条「本帧没有可判对象」", "请确认点位与拍摄内容"])
    branch(draw, cx + SPINE_W // 2, y + 85, RIGHT_X, "否", RED)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 6 调度
    y2 = rect_node(draw, y, 116, "⑤ 判定调度",
                   ["按命中的大类展开子项（当前 2 类 = 9 子项）",
                    "单帧上限 10 次 = 1 次预筛 + 9 次子项"])
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 7 逐子项
    y2 = rect_node(draw, y, 116, "⑥ 逐子项判定（每项 1 次调用）",
                   ["返回 present / confidence / evidence / bbox；并发 4"])
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 8 置信度门槛
    y2, _ = diamond_node(draw, y, 150, "⑦ 置信度 ≥ 0.45？", ["低于此值不判隐患"])
    side_node(draw, y2 - 116, 88, "丢弃（0.45 以下）", ["转人工留痕，不入隐患表"])
    branch(draw, cx + SPINE_W // 2, y + 75, RIGHT_X, "否", RED)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 9 是否隐患
    y2, _ = diamond_node(draw, y, 150, "⑧ 判为隐患？", ["present=true 且过阈值"])
    side_node(draw, y2 - 116, 88, "正常 / 不可判定",
              ["把握 < 0.60 记「不可判定」转人工"])
    branch(draw, cx + SPINE_W // 2, y + 75, RIGHT_X, "否", GREEN)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 10 二次确认
    y2 = rect_node(draw, y, 116, "⑨ 二次确认（换模型裁块复核）",
                   ["qwen3.5-omni-plus 看 bbox 近景块；置信取 min(首判, 复核)"])
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 11 复核结论
    y2, _ = diamond_node(draw, y, 150, "⑩ 复核通过？", ["否决不加分，只降级"])
    side_node(draw, y2 - 116, 88, "复核未通过 → 转人工", ["保留原判理由 + 复核意见"])
    branch(draw, cx + SPINE_W // 2, y + 75, RIGHT_X, "否", RED)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 12 仲裁
    y2, _ = diamond_node(draw, y, 170, "11 与已保留项重合？", ["bbox IoU ≥ dedupe_iou（0.5）"])
    side_node(draw, y2 - 126, 100, "重复判定 → 并入",
              ["只留置信最高一条", "其余标「已并入 X」并转人工"])
    branch(draw, cx + SPINE_W // 2, y + 85, RIGHT_X, "是", RED)
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 13 落库
    y2 = rect_node(draw, y, 96, "12 落库",
                   ["events（项/子项/等级/理由/证据图）+ frames.trace_json"])
    arrow(draw, cx, y2 + 4, y2 + gap - 6)
    y = y2 + gap

    # 14 输出
    top = y
    draw.rounded_rectangle([SPINE_X, top, SPINE_X + SPINE_W, top + 120], radius=14,
                           fill="#EAF5EF", outline=GREEN, width=3)
    text(draw, (SPINE_X + 24, top + 14), "13 出结果", 25, GREEN)
    text(draw, (SPINE_X + 24, top + 54), "对话气泡：疑似隐患卡片（隐患置信 + 理由 + 证据图）", 18, MUTED)
    text(draw, (SPINE_X + 24, top + 80), "其余项折叠；思考链时间轴；看板复核 / 统计 / 导出", 18, MUTED)
    bottom = top + 120

    draw.line([(SPINE_X, bottom + 44), (RIGHT_X + RIGHT_W, bottom + 44)], fill="#D8DCE1", width=2)
    text(draw, (SPINE_X, bottom + 66),
         "单帧成本：1 次预筛 + 命中大类的子项数（上限 10 次）；门禁/去重命中时 0 次调用", 19, MUTED)
    text(draw, (SPINE_X, bottom + 100),
         "口径：一图可出多条隐患（几处真实缺陷就几条），只清重复与错归大类，不做同大类合并", 19, MUTED)
    text(draw, (SPINE_X, bottom + 134),
         "未完成：扩检查项（9→更多）、置信度 ROC 校准、复核阈值调优、负样本误报基线", 19, "#B26B00")

    img = img.crop((0, 0, W, bottom + 190))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT)
    print(f"✓ {OUT}  {img.size[0]}×{img.size[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
