#!/usr/bin/env python3
"""隐患识别 Agent · 最终版流程图（2026-11-13 / v0.3-dev）。

一张图回答三件事：
1. 现在一帧到底怎么走（实线，已实现，标注对应模块）；
2. 已经补了哪些 P0 能力（质量门禁 / 分档 / ROI / OCR / 二次确认）；
3. 还差什么（虚线，标 P1/P2，注明插在哪一步）。

用法：python scripts/make_agent_final_diagram.py
产物：docs/隐患识别Agent-最终流程图.png
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_flow_diagram import (
    ACC,
    BG,
    CIRCLE,
    CIRCLE_STROKE,
    FG,
    LINE,
    NUM_FG,
    TIME_FG,
    arrow,
    draw_rich,
    f_mono,
    f_sans,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "隐患识别Agent-最终流程图.png"

W, H = 2400, 3480
CARD = "#1A1A19"
CARD_STROKE = "#3A3A36"
MONO_FG = "#9C9A92"
OUT_FG = "#7E7C75"
PLAN_FILL = "#171614"
PLAN_STROKE = "#4A463C"
PLAN_TITLE = "#C9C5B9"
PLAN_DESC = "#8A8578"
PHASE_COLOR = {"P0": "#EF9F27", "P1": "#85B7EB", "P2": "#9C9A92", "项目组": "#5DCAA5"}


def dashed_rect(d: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    for x in range(x0, x1, 16):
        d.line([(x, y0), (min(x + 9, x1), y0)], fill=PLAN_STROKE, width=2)
        d.line([(x, y1), (min(x + 9, x1), y1)], fill=PLAN_STROKE, width=2)
    for y in range(y0, y1, 16):
        d.line([(x0, y), (x0, min(y + 9, y1))], fill=PLAN_STROKE, width=2)
        d.line([(x1, y), (x1, min(y + 9, y1))], fill=PLAN_STROKE, width=2)


def step_box(
    d: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    index: int,
    title: str,
    badge: str,
    acc_key: str,
    lines: list[str],
    output: str = "",
) -> None:
    color = ACC[acc_key]
    d.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=CARD, outline=CARD_STROKE, width=2)
    d.rectangle([x + 2, y + 8, x + 10, y + h - 8], fill=color)

    cx, cy, r = x - 44, y + h // 2, 25
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=CIRCLE, outline=CIRCLE_STROKE, width=2)
    d.text((cx, cy), str(index), font=f_mono(23), fill=NUM_FG, anchor="mm")

    d.text((x + 34, y + 18), title, font=f_sans(33), fill=FG)
    if badge:
        bw = int(d.textlength(badge, font=f_mono(20))) + 26
        d.rounded_rectangle(
            [x + w - bw - 22, y + 20, x + w - 22, y + 50], radius=10, outline=color, width=2
        )
        d.text((x + w - bw - 9, y + 27), badge, font=f_mono(20), fill=color)

    ty = y + 74
    for line in lines:
        draw_rich(d, x + 34, ty, line, 21, MONO_FG)
        ty += 32
    if output:
        d.text((x + 34, y + h - 32), output, font=f_sans(19), fill=OUT_FG)


def plan_box(
    d: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    name: str,
    desc: str,
    at: str,
    phase: str,
) -> None:
    d.rectangle([x, y, x + w, y + h], fill=PLAN_FILL)
    dashed_rect(d, x, y, x + w, y + h)
    d.text((x + 22, y + 12), name, font=f_sans(25), fill=PLAN_TITLE)
    d.text((x + w - 20, y + 14), phase, font=f_mono(20), fill=PHASE_COLOR[phase], anchor="ra")
    draw_rich(d, x + 22, y + 58, desc, 19, PLAN_DESC)
    d.text((x + 22, y + h - 26), at, font=f_sans(18), fill="#6F6B60")


STEPS = [
    (
        "入口：三条通道",
        "v0.3",
        "接入",
        [
            "① 甲方平台 POST /detect_single（同步 15 s，一个文件一个值）",
            "② 内部编排 POST /agent/jobs（异步 + 回调，规划中）",
            "③ 前端上传页（图片/视频抽帧）→ tasks/frames",
        ],
        "共同点：都落到同一套判定流水线，只是外壳不同",
    ),
    (
        "预处理：质量门禁 + 分档 + ROI",
        "P0 1/2/3",
        "预处理",
        [
            "EXIF 纠正 → 质量门禁（模糊/过暗/过曝/低对比/短边<320）→ 需重拍",
            "分辨率分档：细节类 1600（丝扣/铭牌/表盘）· 常规 1280",
            "ROI：按 点位|项|子项 裁原图并放大（配置驱动，未标定则不启用）",
        ],
        "不通过质量门禁 = 1 条「需重拍」事件，0 次模型调用",
    ),
    (
        "判定调度：一次一问 + OCR 支路",
        "并发 4",
        "模型",
        [
            "45 项试点：每个子项独立 prompt（不把 45 项塞一个提示词）",
            "OCR 支路 qwen-vl-ocr：只读数 → 量程表判超限（HZ-03）",
            "提示词 v1 / v2 可按子项切换（v2 目前仅建议用于判据高度重叠项）",
        ],
        "单帧最多 9 次 VL + 1 次 OCR（OCR 仅在配置了点位量程时触发）",
    ),
    (
        "视觉判定 + 严格契约",
        "qwen3-vl-plus",
        "模型",
        [
            "输入：预处理后的图（0~1000 bbox 相对坐标）",
            "输出：present / confidence / evidence / bbox / undecidable",
            "Pydantic extra=forbid；解析失败重试 1 次 → 仍失败降级为人工",
        ],
        "错误示范一律拒收，不猜、不补全",
    ),
    (
        "规则裁决（判定权在脚本）",
        "rules.py",
        "裁决",
        [
            "阈值三分支：< 0.45 丢弃 / 0.45~0.75 转人工 / ≥ 0.75 判隐患",
            "等级 + 处置建议 + SOP 条款：全部来自规则表，模型无权决定",
            "同点位同类 24 h 去重；判据未确认时强制标注「待专家确认」",
        ],
        "模型只说「看到什么」，说不算「算不算隐患」",
    ),
    (
        "crop-and-verify 二次确认",
        "P0 6",
        "后处理",
        [
            "仅对「已判隐患且有 bbox」触发：外扩 25% 裁剪 → 短边 480 上采样",
            "换 qwen3.5-omni-plus 复核（不同模型，避免自证）",
            "不通过 → 降级不判隐患 + 强制人工；不可用 → 保留结论并标人工",
        ],
        "实测 +4 s / 次；/detect_single 为保 15 s 预算不启用",
    ),
    (
        "证据 + 落库",
        "SQLite + Blob",
        "存储",
        [
            "证据图：按 bbox 从原图裁剪（外扩 12%），无框退整图",
            "events：检查项/子项/检测模式/等级/复核标记 + 模型与规则版本",
            "调用记账 llm_usage；平台通道另写 data/detect_single.jsonl",
        ],
        "任何失败都留痕：degraded 事件 + reason，不静默丢帧",
    ),
    (
        "输出与人工闭环",
        "三态",
        "人工",
        [
            "平台：{code:200, data:[{value:\"0/1\"}]}；不可判定返回 code=500，绝不伪造 0",
            "内部：events 数组（一帧多结论）+ 状态 done/failed",
            "前端：任务详情多结论、看板、复核、CSV 导出（复核结果回流校准阈值）",
        ],
        "当前无实际复核岗位 → 统一输出「疑似」，不计入已确认隐患",
    ),
]

PLANS = [
    ("7 一致性聚合", "3 票 / 双模型投票，用一致率替代不可信的 confidence", "→ 增强第 4 步输出", "P1"),
    ("8 元素化改造", "模型只识别元素（人/帽/门/堆物），判定完全交给规则", "→ 重构第 4~5 步", "P1"),
    ("9 区域几何配置", "通道多边形、门前 1.5 m 禁放区、器材期望位", "→ 输入第 5 步规则", "P1"),
    ("10 负样本 + 阈值校准", "50+ 正常图 → 真实误报率 → ROC 定阈值（当前阈值是拍的）", "→ 校准第 5 步", "P1"),
    ("11 多帧一致性", "连拍 3~5 帧，≥2 帧出现才判隐患；只 1 帧转人工", "→ 插入第 7 步前", "P1"),
    ("12 分块 / 瓦片推理", "超大图与极远小目标切块，配套局部→全局坐标还原", "→ 第 2 步备选", "P2"),
    ("13 SFT / LoRA 精调", "377 张图 + 复核结果构造「图像→JSON」训练集", "→ 替换第 4 步模型", "P2"),
    ("14 机器人接入", "ROS2 相机桥 + MQTT + 断网 spool（项目组负责，本模块只给接口）", "→ 第 1 步采集端", "项目组"),
]


def main() -> int:
    heights = [150 + 32 * len(lines) for _, _, _, lines, _ in STEPS]
    gap = 70
    top = 300
    main_bottom = top + sum(h + gap for h in heights) - gap

    plan_h, plan_gap = 152, 30
    plan_bottom = top + len(PLANS) * (plan_h + plan_gap) - plan_gap

    band_top = max(main_bottom, plan_bottom) + 60
    height = band_top + 84 + 6 * 44 + 130

    img = Image.new("RGB", (W, height), BG)
    d = ImageDraw.Draw(img)

    # 标题
    d.text((150, 78), "隐患识别 Agent · 最终版流程图", font=f_sans(62), fill=FG)
    d.text(
        (152, 168),
        "v0.3-dev · 2026-11-13 · 实线=已实现（可在安装包里逐项验证）｜虚线=待开发（标 P1/P2）",
        font=f_sans(25),
        fill=TIME_FG,
    )
    d.text(
        (152, 212),
        "设计原则：模型只回答「看见什么」，脚本回答「算不算隐患」；任何不确定都转人工，不猜正常。",
        font=f_sans(25),
        fill="#A8A69E",
    )

    # 主链
    x, w = 150, 1250
    y = top
    tops: list[int] = []
    for index, (title, badge, acc, lines, output) in enumerate(STEPS, start=1):
        h = heights[index - 1]
        step_box(d, x, y, w, h, index, title, badge, acc, lines, output)
        tops.append(y)
        if index < len(STEPS):
            arrow(d, [(x + w // 2, y + h + 6), (x + w // 2, y + h + 64)], color=LINE)
        y += h + gap

    # 待开发列
    px, pw = 1520, 780
    py = top
    d.text((px, 250), "待开发（按优先级）", font=f_sans(30), fill="#C9C5B9")
    for name, desc, at, phase in PLANS:
        plan_box(d, px, py, pw, plan_h, name, desc, at, phase)
        py += plan_h + plan_gap

    # 主链 → 待开发 的虚线
    for idx in (3, 5):
        sy = tops[idx - 1] + 60
        arrow(d, [(x + w + 8, sy), (px - 10, sy)], color="#4A463C", dashed=True, head=True)

    # 底部现状（放在主链与待开发之间的下方）
    d.line([(150, band_top), (W - 150, band_top)], fill=CARD_STROKE, width=2)
    d.text((150, band_top + 26), "当前状态", font=f_sans(30), fill=FG)
    stats = [
        ("目录", "45 项 / 578 子项"),
        ("有图", "18 项 / 54 子项（9.3%）· 141 张（92% 带人工标注）"),
        ("已上线", "2 项 / 9 子项（CI-06 法兰、CI-11 防爆电气）· 单帧 ≤9 次 VL + 1 次 OCR"),
        ("已补 P0", "质量门禁 · 分辨率分档 · ROI · OCR 读表 · crop-and-verify"),
        ("质量", "101 项单测全通过 · ruff 全通过 · 平台 /detect_single 真机 8.2 s"),
        ("基线", "6.11 100%（带上限）· 6.13 66.7% · 6.9 75% · CI-11 逐项 48%"),
    ]
    sy = band_top + 84
    for label, text in stats:
        d.text((152, sy), label, font=f_sans(23), fill="#A8A69E")
        d.text((300, sy), text, font=f_sans(23), fill="#EDEBE6")
        sy += 44

    d.text(
        (150, height - 84),
        "注：① 6.11 的 100% 来自带红圈样本，是「带标注确认能力」的上限，不是自主发现率；② 误报率仍未知（无负样本）；",
        font=f_sans(20),
        fill="#5C5A54",
    )
    d.text(
        (150, height - 52),
        "③ 提示词 v2 已实现但在 6.13 上掉点 34 点，需按子项灰度；④ ROI 收益依赖原图 ≥3000 px，当前数据不足以启用。",
        font=f_sans(20),
        fill="#5C5A54",
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, optimize=True)
    print(f"✓ {OUT}  ({img.size[0]}x{img.size[1]}, {OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
