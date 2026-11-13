#!/usr/bin/env python3
"""隐患识别 Agent · 最终版流程图（2026-11-13 / v0.3-dev）。

一条主链按**最终目标形态**排好，待开发项按顺序插在它应该出现的位置，
只用颜色区分状态（不另开一列、不用虚线框）：

  已实现        → 按类别上色（接入/预处理/模型/裁决/后处理/存储/人工）
  待开发 P1/P2  → 琥珀 / 灰
  项目组负责    → 青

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

W = 2240
CARD = "#1A1A19"
PLAN_CARD = "#1D1A13"
CARD_STROKE = "#3A3A36"
MONO_FG = "#9C9A92"
OUT_FG = "#7E7C75"
PHASE_COLOR = {"P1": "#EF9F27", "P2": "#9C9A92", "项目组": "#5DCAA5"}


def status_color(status: str, acc_key: str, phase: str | None) -> str:
    if status == "plan":
        return PHASE_COLOR[phase or "P1"]
    return ACC[acc_key]


def step_box(
    d: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    index: int,
    title: str,
    badge: str,
    status: str,
    acc_key: str,
    phase: str | None,
    lines: list[str],
    output: str = "",
) -> None:
    color = status_color(status, acc_key, phase)
    fill = PLAN_CARD if status == "plan" else CARD
    outline = color if status == "plan" else CARD_STROKE
    d.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=fill, outline=outline, width=2)
    d.rectangle([x + 2, y + 8, x + 12, y + h - 8], fill=color)

    cx, cy, r = x - 44, y + h // 2, 25
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=CIRCLE, outline=CIRCLE_STROKE, width=2)
    d.text((cx, cy), str(index), font=f_mono(23), fill=NUM_FG, anchor="mm")

    d.text((x + 38, y + 18), title, font=f_sans(33), fill=FG)

    tags = [t for t in (badge, f"待开发 · {phase}" if status == "plan" else "") if t]
    tx = x + w - 22
    for text in reversed(tags):
        tw = int(d.textlength(text, font=f_sans(20))) + 24
        d.rounded_rectangle([tx - tw, y + 20, tx, y + 50], radius=10, outline=color, width=2)
        d.text((tx - tw + 12, y + 26), text, font=f_sans(20), fill=color)
        tx -= tw + 10

    ty = y + 72
    for line in lines:
        draw_rich(d, x + 38, ty, line, 21, MONO_FG)
        ty += 32
    if output:
        d.text((x + 38, y + h - 32), output, font=f_sans(19), fill=OUT_FG)


# (标题, 徽标, 状态, 类别, 阶段, 明细行, 底部说明)
STEPS: list[tuple] = [
    (
        "入口：三条通道",
        "v0.3",
        "done",
        "接入",
        None,
        [
            "① 甲方平台 POST /detect_single（同步 15 s，一个文件一个值）",
            "② 前端上传页（图片/视频抽帧）→ tasks/frames",
            "③ 内部编排 POST /agent/jobs（异步 + 回调）",
        ],
        "三条通道共用同一套判定流水线，只是外壳不同",
    ),
    (
        "机器人 / 相机采集接入",
        "",
        "plan",
        "接入",
        "项目组",
        ["ROS2 相机桥 + MQTT + 断网 spool；本模块只提供识别接口，不做控制"],
        "",
    ),
    (
        "预处理：质量门禁 + 分档 + ROI",
        "P0 1/2/3",
        "done",
        "预处理",
        None,
        [
            "EXIF 纠正 → 质量门禁（模糊/过暗/过曝/低对比/短边<320）→ 需重拍",
            "分辨率分档：细节类 1600（丝扣/铭牌/表盘）· 常规 1280",
            "ROI：按 点位|项|子项 裁原图并放大（未标定则不启用）",
        ],
        "门禁不通过 = 1 条「需重拍」事件，0 次模型调用",
    ),
    (
        "图像增强（CLAHE / 去反光）",
        "",
        "plan",
        "预处理",
        "P1",
        ["暗光提亮、玻璃反光抑制；插在质量门禁之后、分档之前"],
        "",
    ),
    (
        "分块 / 瓦片推理",
        "",
        "plan",
        "预处理",
        "P2",
        ["超大图与极远小目标切块，需配套「局部→全局」坐标还原"],
        "",
    ),
    (
        "判定调度：一次一问 + OCR 支路",
        "并发 4",
        "done",
        "模型",
        None,
        [
            "45 项试点：每个子项独立 prompt（不把 45 项塞一个提示词）",
            "OCR 支路 qwen-vl-ocr：只读数 → 量程表判超限（HZ-03）",
            "单帧 ≤9 次 VL + 1 次 OCR（OCR 仅在配了点位量程时触发）",
        ],
        "提示词 v1/v2 按子项切换：v2 只建议用于判据高度重叠项",
    ),
    (
        "元素化识别（模型只看不判）",
        "",
        "plan",
        "模型",
        "P1",
        [
            "模型只输出人/帽/门/堆物/设备等元素与框，判定完全交给规则",
            "收益：可审计、可调参，不再依赖模型自报置信度",
        ],
        "",
    ),
    (
        "视觉判定 + 严格契约",
        "qwen3-vl-plus",
        "done",
        "模型",
        None,
        [
            "输入：预处理后的图（0~1000 bbox 相对坐标）",
            "输出：present / confidence / evidence / bbox / undecidable",
            "Pydantic extra=forbid；解析失败重试 1 次 → 仍失败降级为人工",
        ],
        "错误示范一律拒收，不猜、不补全",
    ),
    (
        "SFT / LoRA 精调模型",
        "",
        "plan",
        "模型",
        "P2",
        ["用 377 张图 + 复核结果构造「图像→JSON」训练集，替换第 8 步模型"],
        "",
    ),
    (
        "一致性聚合（3 票 / 双模型）",
        "",
        "plan",
        "后处理",
        "P1",
        ["同一子项跑 3 次或双模型投票，用一致率替代不可信的 confidence"],
        "",
    ),
    (
        "规则裁决（判定权在脚本）",
        "rules.py",
        "done",
        "裁决",
        None,
        [
            "阈值三分支：< 0.45 丢弃 / 0.45~0.75 转人工 / ≥ 0.75 判隐患",
            "等级 + 处置建议 + SOP 条款：全部来自规则表，模型无权决定",
            "同点位同类 24 h 去重；判据未确认时强制标注「待专家确认」",
        ],
        "模型只说「看到什么」，说不算「算不算隐患」",
    ),
    (
        "区域几何配置",
        "",
        "plan",
        "裁决",
        "P1",
        ["通道多边形、门前 1.5 m 禁放区、器材期望位；几何证据输入规则"],
        "",
    ),
    (
        "crop-and-verify 二次确认",
        "P0 6",
        "done",
        "后处理",
        None,
        [
            "仅对「已判隐患且有 bbox」触发：外扩 25% 裁剪 → 短边 480 上采样",
            "换 qwen3.5-omni-plus 复核（不同模型，避免自证）",
            "不通过 → 降级不判隐患 + 强制人工；不可用 → 保留结论并标人工",
        ],
        "实测 +4 s / 次；/detect_single 为保 15 s 预算不启用",
    ),
    (
        "多帧一致性",
        "",
        "plan",
        "后处理",
        "P1",
        ["连拍 3~5 帧，≥2 帧出现才判隐患；只 1 帧出现转人工"],
        "",
    ),
    (
        "证据 + 落库",
        "SQLite + Blob",
        "done",
        "存储",
        None,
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
        "done",
        "人工",
        None,
        [
            "平台：{code:200, data:[{value:\"0/1\"}]}；不可判定返回 code=500，绝不伪造 0",
            "内部：events 数组（一帧多结论）+ 状态 done/failed",
            "前端：任务详情多结论、看板、复核、CSV 导出",
        ],
        "当前无实际复核岗位 → 统一输出「疑似」，不计入已确认隐患",
    ),
    (
        "负样本 + 阈值校准",
        "",
        "plan",
        "裁决",
        "P1",
        [
            "50+ 正常件 → 真实误报率 → ROC 定阈值（当前 0.45/0.75 是拍的）",
            "复核驳回原因回流，反哺 578 条判据与样本集",
        ],
        "",
    ),
]


LEGEND = [
    ("已实现", "#5DCAA5"),
    ("待开发 · P1", PHASE_COLOR["P1"]),
    ("待开发 · P2", PHASE_COLOR["P2"]),
    ("项目组负责", PHASE_COLOR["项目组"]),
]


def main() -> int:
    gap = 54
    top = 340
    heights = [118 + 32 * len(s[5]) + (34 if s[6] else 0) for s in STEPS]
    main_bottom = top + sum(h + gap for h in heights) - gap

    band_top = main_bottom + 70
    height = band_top + 96 + 6 * 44 + 130

    img = Image.new("RGB", (W, height), BG)
    d = ImageDraw.Draw(img)

    d.text((150, 74), "隐患识别 Agent · 最终版流程图", font=f_sans(60), fill=FG)
    d.text(
        (152, 160),
        "v0.3-dev · 2026-11-13 · 按最终目标形态排列，待开发项插在它应出现的位置；只用颜色区分状态",
        font=f_sans(24),
        fill=TIME_FG,
    )
    d.text(
        (152, 202),
        "设计原则：模型只回答「看见什么」，脚本回答「算不算隐患」；任何不确定都转人工，不猜正常。",
        font=f_sans(24),
        fill="#A8A69E",
    )

    # 图例
    lx = 152
    for label, color in LEGEND:
        d.rectangle([lx, 258, lx + 8, 286], fill=color)
        d.text((lx + 18, 262), label, font=f_sans(22), fill="#C9C5B9")
        lx += int(d.textlength(label, font=f_sans(22))) + 70

    # 主链
    x, w = 150, 1860
    y = top
    for index, (title, badge, status, acc, phase, lines, output) in enumerate(STEPS, start=1):
        h = heights[index - 1]
        step_box(d, x, y, w, h, index, title, badge, status, acc, phase, lines, output)
        if index < len(STEPS):
            arrow(d, [(x + w // 2, y + h + 6), (x + w // 2, y + h + gap - 6)], color=LINE)
        y += h + gap

    # 底部现状
    d.line([(150, band_top), (W - 150, band_top)], fill=CARD_STROKE, width=2)
    d.text((150, band_top + 26), "当前状态", font=f_sans(30), fill=FG)
    stats = [
        ("目录", "45 项 / 578 子项"),
        ("有图", "18 项 / 54 子项（9.3%）· 141 张（92% 带人工标注）"),
        ("已上线", "2 项 / 9 子项（CI-06 法兰、CI-11 防爆电气）· 单帧 ≤9 次 VL + 1 次 OCR"),
        ("已补 P0", "质量门禁 · 分辨率分档 · ROI · OCR 读表 · crop-and-verify（④ 提示词 v2 需按子项灰度）"),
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
        "③ 提示词 v2 在 6.13 上掉点 34 点，需按子项灰度；④ ROI 收益依赖原图 ≥3000 px，当前数据不足以启用。",
        font=f_sans(20),
        fill="#5C5A54",
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, optimize=True)
    print(f"✓ {OUT}  ({img.size[0]}x{img.size[1]}, {OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

