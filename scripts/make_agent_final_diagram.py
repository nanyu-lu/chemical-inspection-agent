#!/usr/bin/env python3
"""隐患识别 Agent · 最终版流程图（含每步内部分支）。

版式：左侧主链 17 步；右侧是"这一步内部怎么判断"的细节面板。
颜色只表示状态：已实现（按类别）/ 待开发 P1 琥珀 / P2 灰 / 项目组 青；
细节面板里：◆=判断点，绿=通过/正向，红=不通过/降级，琥珀=需人工。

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

W = 2480
LX, LW = 150, 1010  # 主链卡片
PX, PW = 1290, 1010  # 细节面板
CARD = "#1A1A19"
PLAN_CARD = "#1D1A13"
CARD_STROKE = "#3A3A36"
MONO_FG = "#9C9A92"
OUT_FG = "#7E7C75"
PHASE_COLOR = {"P1": "#EF9F27", "P2": "#9C9A92", "项目组": "#5DCAA5"}

OK = "#5DCAA5"
BAD = "#F09595"
HUMAN = "#EF9F27"
DIM = "#6F6B60"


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

    cx, cy, r = x - 40, y + 46, 24
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=CIRCLE, outline=CIRCLE_STROKE, width=2)
    d.text((cx, cy), str(index), font=f_mono(22), fill=NUM_FG, anchor="mm")

    d.text((x + 34, y + 20), title, font=f_sans(30), fill=FG)

    tags = [t for t in (badge, f"待开发 · {phase}" if status == "plan" else "") if t]
    tx = x + w - 18
    for text in reversed(tags):
        tw = int(d.textlength(text, font=f_sans(18))) + 22
        d.rounded_rectangle([tx - tw, y + 22, tx, y + 50], radius=9, outline=color, width=2)
        d.text((tx - tw + 11, y + 27), text, font=f_sans(18), fill=color)
        tx -= tw + 8

    ty = y + 68
    for line in lines:
        draw_rich(d, x + 34, ty, line, 19, MONO_FG)
        ty += 29
    if output:
        d.text((x + 34, y + h - 30), output, font=f_sans(17), fill=OUT_FG)


ROW_H = {"in": 46, "dec": 54, "yes": 52, "no": 52, "do": 52, "warn": 52, "note": 34}


def detail_panel(
    d: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    rows: list[tuple[str, str]],
    title: str = "",
) -> int:
    """画"这一步内部判断"。返回面板高度。"""
    pad = 16
    h = 44 + sum(ROW_H[kind] + 8 for kind, _ in rows) + pad

    d.rounded_rectangle(
        [x, y, x + w, y + h], radius=12, fill="#151513", outline="#2E2E2A", width=2
    )
    label = f"本步内部判断 · {title}" if title else "本步内部判断"
    d.text((x + 20, y + 12), label, font=f_sans(19), fill=DIM)

    cy = y + 44
    for kind, text in rows:
        rh = ROW_H[kind]
        if kind == "note":
            draw_rich(d, x + 30, cy + 6, text, 17, DIM)
            cy += rh + 8
            continue

        if kind == "dec":
            color = HUMAN
            label = "◆ " + text
        elif kind == "in":
            color = "#8A8578"
            label = "→ " + text
        elif kind == "yes":
            color = OK
            label = "是 → " + text
        elif kind == "no":
            color = BAD
            label = "否 → " + text
        elif kind == "do":
            color = "#85B7EB"
            label = "· " + text
        else:  # warn
            color = HUMAN
            label = "! " + text

        d.rounded_rectangle(
            [x + 20, cy, x + w - 20, cy + rh], radius=8, fill="#1B1B19", outline=color, width=1
        )
        d.rectangle([x + 20, cy + 6, x + 25, cy + rh - 6], fill=color)
        draw_rich(d, x + 34, cy + 14, label, 18, "#D9D7D1")
        cy += rh + 8

    return h


# (标题, 徽标, 状态, 类别, 阶段, 明细行, 底部说明, 内部判断)
STEPS: list[tuple] = [
    (
        "入口：三条通道",
        "v0.3",
        "done",
        "接入",
        None,
        [
            "平台 /detect_single：同步 15 s，给 URL + type + id",
            "上传页：tasks/frames（图片 / 视频抽帧）",
            "内部 /agent/jobs：异步 + 回调（规划）",
        ],
        "三条通道共用同一套判定流水线",
        [
            ("in", "平台请求 {url, type, timeout, id}"),
            ("note", "我方 GET 下载图片：跟随重定向、≤20 MiB"),
            ("note", "超时 = min(timeout, 15) − 1 s"),
            ("dec", "下载成功？"),
            ("no", "返回 code=500「文件无法下载」，不进流水线"),
            ("yes", "统一成 image bytes + point_id，进入第 3 步"),
            ("note", "type 查 config/detect_single.yaml → item + sub"),
        ],
    ),
    (
        "机器人 / 相机采集接入",
        "",
        "plan",
        "接入",
        "项目组",
        ["ROS2 相机桥 + MQTT + 断网 spool；只提供识别接口，不控制机器人"],
        "",
        [],
    ),
    (
        "预处理：质量门禁 + 分档 + ROI",
        "P0 1/2/3",
        "done",
        "预处理",
        None,
        [
            "EXIF 纠正 → 质量门禁（5 项）→ 不通过即「需重拍」",
            "分档：细节类 1600 / 常规 1280",
            "ROI：命中配置则从原图裁剪放大",
        ],
        "门禁不通过 = 1 条事件，0 次模型调用",
        [
            ("in", "原图 bytes（含 EXIF）"),
            ("dec", "质量门禁：模糊 / 过暗 / 过曝 / 低对比 / 短边<320"),
            ("no", "需重拍：只出 1 条事件，0 次模型调用"),
            ("yes", "按观察条件分档（细节 1600 / 其余 1280）"),
            ("dec", "命中 ROI 配置（点位|项|子项）？"),
            ("yes", "从原图裁剪 → 短边<640 上采样（≤3×）"),
            ("no", "直接用整帧工作图"),
            ("note", "阈值标定：真实图边缘≥8.68，模糊图≈4.78 → 取 5.0"),
        ],
    ),
    (
        "图像增强（CLAHE / 去反光）",
        "",
        "plan",
        "预处理",
        "P1",
        ["暗光提亮、反光抑制；插在门禁之后、分档之前"],
        "",
        [],
    ),
    (
        "分块 / 瓦片推理",
        "",
        "plan",
        "预处理",
        "P2",
        ["超大图 / 极远小目标切块，配套局部→全局坐标还原"],
        "",
        [],
    ),
    (
        "判定调度：一次一问 + OCR 支路",
        "并发 4",
        "done",
        "模型",
        None,
        [
            "每个子项独立 prompt，不把 45 项塞一个提示词",
            "OCR 支路：只有配了量程的点位才触发",
            "单帧 ≤9 次 VL + 1 次 OCR",
        ],
        "提示词 v1/v2 按子项切换，v2 仅用于判据重叠项",
        [
            ("in", "本帧启用的子项列表（当前 9 个）"),
            ("note", "并发 4，每个子项 1 次调用，互不影响"),
            ("dec", "该点位配了量程（meter_ranges）？"),
            ("yes", "OCR 支路：qwen-vl-ocr 只读数值"),
            ("note", "读数 → 量程表 → 超限 / 正常 / 无量程→人工"),
            ("no", "跳过 OCR，不产生额外调用"),
            ("dec", "单子项失败？"),
            ("no", "其它子项继续，不拖垮整帧"),
            ("yes", "该子项记 degraded，仍入库并标人工"),
        ],
    ),
    (
        "元素化识别（模型只看不判）",
        "",
        "plan",
        "模型",
        "P1",
        ["只输出人/帽/门/堆物/设备等元素与框", "判定完全交给规则，可审计、可调参"],
        "",
        [],
    ),
    (
        "视觉判定 + 严格契约",
        "qwen3-vl-plus",
        "done",
        "模型",
        None,
        [
            "只回 present / confidence / evidence / bbox",
            "Pydantic extra=forbid：多吐字段直接拒收",
            "解析失败重试 1 次，再失败降级",
        ],
        "不猜、不补全",
        [
            ("in", "预处理后的图 + 单项判据 prompt"),
            ("dec", "返回是合法 JSON 且字段合规？"),
            ("no", "重试 1 次（附「只输出 JSON」提示）"),
            ("dec", "重试后仍不合法？"),
            ("yes", "degraded 事件 + 强制人工，不丢帧"),
            ("do", "否则得到 present / confidence / bbox(0~1000)"),
            ("note", "bbox 是相对坐标，裁剪前必须按宽高换算"),
        ],
    ),


    (
        "SFT / LoRA 精调模型",
        "",
        "plan",
        "模型",
        "P2",
        ["用 377 张图 + 复核结果构造「图像→JSON」训练集", "替换第 8 步的模型"],
        "",
        [],
    ),
    (
        "一致性聚合（3 票 / 双模型）",
        "",
        "plan",
        "后处理",
        "P1",
        ["同子项跑 3 次或双模型投票", "用一致率替代不可信的 confidence"],
        "",
        [],
    ),
    (
        "规则裁决（判定权在脚本）",
        "rules.py",
        "done",
        "裁决",
        None,
        [
            "阈值三分支 + 等级/处置/SOP 全部查表",
            "同点位同类 24 h 去重",
            "判据未确认时加「待专家确认」前缀",
        ],
        "模型只说看到什么，脚本说算不算隐患",
        [
            ("in", "present / confidence / undecidable"),
            ("dec", "undecidable = true？"),
            ("yes", "不判隐患 → 强制人工"),
            ("dec", "present = false？"),
            ("yes", "未发现缺陷（不入隐患统计）"),
            ("dec", "confidence ≥ 0.45？"),
            ("no", "不判隐患 → 强制人工（低置信不硬判）"),
            ("yes", "判隐患：查等级 + 处置建议 + SOP 条款"),
            ("note", "同时做 24 h 去重；判据未确认则加前缀"),
        ],
    ),
    (
        "区域几何配置",
        "",
        "plan",
        "裁决",
        "P1",
        ["通道多边形、门前 1.5 m 禁放区、器材期望位", "几何证据输入规则"],
        "",
        [],
    ),

    (
        "crop-and-verify 二次确认",
        "P0 6",
        "done",
        "后处理",
        None,
        [
            "只对「已判隐患且有 bbox」触发",
            "外扩 25% 裁剪 → 短边 480 上采样",
            "换 qwen3.5-omni-plus 复核这一小块",
        ],
        "实测 +4 s；平台通道为保 15 s 不启用",
        [
            ("in", "已判隐患 + bbox（相对坐标）"),
            ("dec", "满足触发条件？（/detect_single 跳过）"),
            ("no", "不触发，直接进入第 15 步"),
            ("do", "按 bbox 外扩 25% → 短边<480 上采样（≤3×）"),
            ("do", "换模型只问：这一小块确实有 X 吗？"),
            ("dec", "复核结果？"),
            ("yes", "通过 → 保留隐患 + 追加「二次确认通过(0.95)」"),
            ("no", "不通过 → 不判隐患 + 等级置空 + 强制人工"),
            ("warn", "不可用 → 保留原结论 + 标记需人工"),
        ],
    ),
    (
        "多帧一致性",
        "",
        "plan",
        "后处理",
        "P1",
        ["连拍 3~5 帧，≥2 帧出现才判隐患", "只 1 帧出现 → 转人工"],
        "",
        [],
    ),
    (
        "证据 + 落库",
        "SQLite + Blob",
        "done",
        "存储",
        None,
        [
            "证据图：按 bbox 从原图裁（外扩 12%）",
            "events 存结论 + 模型/提示词/规则版本",
            "llm_usage 记账；平台另写 detect_single.jsonl",
        ],
        "任何失败都留痕，不静默丢帧",
        [
            ("in", "最终结论 + bbox + 原始响应"),
            ("dec", "有框且裁剪不小于 8px？"),
            ("yes", "按框裁图（外扩 12%）存 crops/"),
            ("no", "退化为整图存证"),
            ("note", "降级事件也入库：degraded=true + 原因"),
        ],
    ),
    (
        "输出与人工闭环",
        "三态",
        "done",
        "人工",
        None,
        [
            "平台：200 + value 0/1；不可判定 500 + 空 data",
            "内部：events 数组 + 任务状态",
            "前端：看板 / 复核 / CSV 导出",
        ],
        "当前无复核岗位 → 统一输出「疑似」",
        [
            ("dec", "哪个通道？"),
            ("do", "平台 → code=200，data=[{value:0/1}]"),
            ("do", "平台不可判定 → code=500，data=[]（绝不伪造 0）"),
            ("note", "内部 → events[]；前端 → 看板/复核/导出"),
            ("note", "低置信 present=true → 也返回 500，不报正常"),
            ("warn", "复核接口已备，但当前无岗位运行"),
        ],
    ),
    (
        "负样本 + 阈值校准",
        "",
        "plan",
        "裁决",
        "P1",
        ["50+ 正常件 → 真实误报率 → ROC 定阈值", "复核驳回原因回流，反哺判据与样本"],
        "",
        [],
    ),
]



LEGEND = [
    ("已实现", "#5DCAA5"),
    ("待开发 · P1", PHASE_COLOR["P1"]),
    ("待开发 · P2", PHASE_COLOR["P2"]),
    ("项目组负责", PHASE_COLOR["项目组"]),
]
PANEL_LEGEND = [("◆ 判断点（是/否分支）", HUMAN), ("· 执行步骤", "#85B7EB"), ("! 需人工", HUMAN)]


def main() -> int:
    gap = 56
    top = 372

    card_h = [118 + 29 * len(s[5]) + (30 if s[6] else 0) for s in STEPS]
    panel_h = [
        44 + sum(ROW_H[r[0]] + 8 for r in s[7]) + 16 if s[7] else 0 for s in STEPS
    ]
    row_h = [max(c, p) for c, p in zip(card_h, panel_h, strict=True)]

    main_bottom = top + sum(h + gap for h in row_h) - gap
    band_top = main_bottom + 70
    height = band_top + 96 + 6 * 44 + 130

    img = Image.new("RGB", (W, height), BG)
    d = ImageDraw.Draw(img)

    d.text((150, 70), "隐患识别 Agent · 最终版流程图", font=f_sans(58), fill=FG)
    d.text(
        (152, 152),
        "v0.3-dev · 2026-11-13 · 左：主链 17 步（含待开发项）｜右：每一步内部的判断与分支",
        font=f_sans(23),
        fill=TIME_FG,
    )
    d.text(
        (152, 192),
        "原则：能便宜拦住的绝不问模型；能脚本算的绝不让模型说；模型说的再问一次；拿不准一律转人工，绝不说「正常」。",
        font=f_sans(22),
        fill="#A8A69E",
    )

    lx = 152
    for label, color in LEGEND:
        d.rectangle([lx, 244, lx + 8, 270], fill=color)
        d.text((lx + 16, 248), label, font=f_sans(20), fill="#C9C5B9")
        lx += int(d.textlength(label, font=f_sans(20))) + 56
    lx += 24
    for label, color in PANEL_LEGEND:
        d.text((lx, 248), label, font=f_sans(20), fill=color)
        lx += int(d.textlength(label, font=f_sans(20))) + 40

    y = top
    for index, step in enumerate(STEPS, start=1):
        title, badge, status, acc, phase, lines, output, detail = step
        h = row_h[index - 1]
        ch = card_h[index - 1]
        step_box(d, LX, y, LW, ch, index, title, badge, status, acc, phase, lines, output)
        if detail:
            ph = detail_panel(d, PX, y, PW, detail, title)
            arrow(
                d,
                [(LX + LW + 10, y + 40), (PX - 10, y + 40)],
                color="#3A3A36",
                head=True,
            )
            del ph
        if index < len(STEPS):
            arrow(d, [(LX + LW // 2, y + ch + 6), (LX + LW // 2, y + h + gap - 8)], color=LINE)
        y += h + gap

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

