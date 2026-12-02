#!/usr/bin/env python3
"""Generate the current end-to-end vertical inspection and sample-improvement flow.

Run: uv run python 产品代码/数据与知识/scripts/diagram/make_full_vertical_flow_diagram.py
Output: 项目文档/images/当前运行与样本迭代全流程-竖向.png
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[4]
OUT = ROOT / "项目文档" / "images" / "当前运行与样本迭代全流程-竖向.png"
W, M = 1800, 100
FONT_PATH = "/System/Library/Fonts/STHeiti Medium.ttc"
BG, CARD, BORDER = "#F5F7FA", "#FFFFFF", "#D7DEE8"
INK, MUTED = "#17212F", "#536273"
BLUE, GREEN, AMBER, PURPLE, RED = "#2878D0", "#23936A", "#C77A13", "#7558B5", "#C94F4F"
font_cache: dict[int, ImageFont.FreeTypeFont] = {}


def f(size: int) -> ImageFont.FreeTypeFont:
    if size not in font_cache:
        font_cache[size] = ImageFont.truetype(FONT_PATH, size)
    return font_cache[size]


def wrap(draw: ImageDraw.ImageDraw, text: str, size: int, width: int) -> list[str]:
    rows, row = [], ""
    for ch in text:
        if row and draw.textlength(row + ch, font=f(size)) > width:
            rows.append(row)
            row = ch
        else:
            row += ch
    if row:
        rows.append(row)
    return rows


def put(draw, x, y, text, size=22, fill=INK):
    draw.text((x, y), text, font=f(size), fill=fill)


def card(draw, x, y, w, title, lines, accent=BLUE, badge="当前已实现", size=21):
    pad, title_h, line_h = 26, 44, 34
    wrapped = []
    for line in lines:
        wrapped.extend(wrap(draw, line, size, w - 2 * pad))
    h = pad + title_h + 12 + line_h * len(wrapped) + pad
    draw.rounded_rectangle((x, y, x + w, y + h), radius=18, fill=CARD, outline=BORDER, width=2)
    draw.rounded_rectangle((x, y, x + 10, y + h), radius=5, fill=accent)
    put(draw, x + pad, y + 16, title, 26, accent)
    badge_w = draw.textlength(badge, font=f(17)) + 22
    draw.rounded_rectangle((x + w - badge_w - 18, y + 17, x + w - 18, y + 45), radius=14,
                           fill="#F3F6FA", outline=accent, width=1)
    put(draw, x + w - badge_w - 7, y + 20, badge, 17, accent)
    for i, row in enumerate(wrapped):
        put(draw, x + pad, y + pad + title_h + 4 + i * line_h, row, size, MUTED)
    return h


def arrow(draw, x1, y1, x2, y2, color="#8B98A8"):
    draw.line((x1, y1, x2, y2), fill=color, width=4)
    if y2 >= y1:
        draw.polygon([(x2, y2), (x2 - 10, y2 - 16), (x2 + 10, y2 - 16)], fill=color)
    else:
        draw.polygon([(x2, y2), (x2 - 10, y2 + 16), (x2 + 10, y2 + 16)], fill=color)


def section(draw, y, title, subtitle, color):
    put(draw, M, y, title, 31, color)
    put(draw, M, y + 43, subtitle, 19, MUTED)
    draw.line((M, y + 78, W - M, y + 78), fill=BORDER, width=2)
    return y + 104


def main() -> None:
    # Measure a deterministic tall layout, then render once at full resolution.
    H = 5200
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    put(d, M, 45, "化工巡检 Agent｜当前运行 + 后续样本迭代全流程", 39, INK)
    put(d, M, 105, "竖向单图链路 · 以当前仓库实现为准 · 实线为已实现，橙色区为后续数据迭代", 21, MUTED)

    y = section(d, 175, "A. 一张图片进入 → 形成检查结论", "整图始终走目录内候选检查与开放式模型检查两条互补通道", BLUE)
    x, w = M, W - 2 * M
    main_nodes = [
        ("01  图片接入与建帧", ["对话上传 / 巡检任务上传；校验格式、大小并保存原图", "创建 Frame，排入后台 worker；记录点位、模型、检查范围"], BLUE),
        ("02  图像预处理与质量检查", ["读取方向与尺寸，按细节要求缩放；生成工作图与证据图", "可选质量门禁：明显模糊、过暗等直接提示重拍，不让坏图误判"], BLUE),
        ("03  OCR / 文字处理（按需）", ["扫描识别画面文字及位置；明确水印/后加图注时遮罩，保留现场铭牌文字", "把识别文字作为上下文随图传入；文字不能单独充当缺陷证据"], BLUE),
        ("04  目录扫描：586 子项作为参考候选", ["模型识别画面中的设备大类、提取文字；映射到 45 大类 / 586 子项", "样本库中人工确认的新增描述可作为候选补充；目录扫描失败仍继续开放式检查"], BLUE),
    ]
    for idx, (title, lines, color) in enumerate(main_nodes):
        h = card(d, x, y, w, title, lines, color)
        if idx < len(main_nodes) - 1:
            arrow(d, W // 2, y + h + 4, W // 2, y + h + 36)
        y += h + 46

    # Two complementary paths laid out side by side under the vertical trunk.
    put(d, M, y, "05  两条通道并行处理同一张图", 27, PURPLE)
    y += 48
    gap, colw = 34, (W - 2 * M - 34) // 2
    leftx, rightx = M, M + colw + gap
    start_y = y
    h1 = card(d, leftx, start_y, colw, "A｜目录内候选", [
        "从扫描命中的大类展开相关子项；模型最多初选 8 项", "对入选项按判据、样本参考与证据位置逐项细查", "子项调用并发执行；识别到 ROI 时可裁剪放大"], GREEN, "已实现")
    h2 = card(d, rightx, start_y, colw, "B｜目录外开放检查", [
        "独立检查整张图，不受 586 项限制", "模型自行发现可见异常，返回类型、证据、位置与限制", "开放通道失败会重试；无结果时如实提示未完成/需核查"], PURPLE, "已实现")
    split_y = start_y - 22
    d.line((W // 2, split_y, W // 2, start_y - 8), fill="#8B98A8", width=4)
    d.line((leftx + colw // 2, split_y, rightx + colw // 2, split_y), fill="#8B98A8", width=4)
    arrow(d, leftx + colw // 2, split_y, leftx + colw // 2, start_y - 3)
    arrow(d, rightx + colw // 2, split_y, rightx + colw // 2, start_y - 3)
    y = start_y + max(h1, h2) + 44

    trunk = [
        ("06  脚本校验模型输出", ["JSON / 字段类型 / 必填项 / 坐标范围由 Pydantic 契约校验", "解析失败按通道重试或降级；不把格式错误当作正常结论"], BLUE),
        ("07  规则裁决与复核", ["应用业务规则生成隐患 / 未见明显异常 / 不可判定及人工复核状态", "必要时对隐患证据裁剪后调用复核模型；复核不通过则降级并保留人工复核"], GREEN),
        ("08  汇总与重复项仲裁", ["目录内、开放检查和按点位启用的 OCR 读表结果合并", "同一位置的重复候选按框重合/包含度仲裁；不同位置的多个隐患分别保留"], BLUE),
        ("09  保存完整后台记录", ["事件、证据图、模型/规则版本、耗时与逐步 trace 写入本地数据库", "失败或证据不足保留状态和错误信息，不伪装成已完成的正常结果"], BLUE),
    ]
    for idx, (title, lines, color) in enumerate(trunk):
        h = card(d, x, y, w, title, lines, color)
        if idx < len(trunk) - 1:
            arrow(d, W // 2, y + h + 4, W // 2, y + h + 36)
        y += h + 46

    # User/admin output branch
    put(d, M, y, "10  按权限展示", 27, PURPLE)
    y += 48
    hh1 = card(d, leftx, y, colw, "普通用户", ["显示图片、问题类型、问题内容与结论摘要", "隐藏置信度、模型原始输出、逐步诊断和后台链路"], GREEN, "用户视图")
    hh2 = card(d, rightx, y, colw, "管理员解锁后", ["查看完整处理记录、流式 trace、调用模型/步骤、耗时和原始诊断", "复核隐患、确认/驳回，并留下专家标签与备注"], PURPLE, "管理视图")
    arrow(d, W // 2, y - 22, leftx + colw // 2, y - 2)
    arrow(d, W // 2, y - 22, rightx + colw // 2, y - 2)
    y += max(hh1, hh2) + 50

    # Feedback/current reference loop + future training lane
    y = section(d, y, "B. 后期图片持续补充 → 提高识别准确度", "重要边界：当前已支持人工复核样本参与相似案例检索；模型微调/正式训练是后续阶段", AMBER)
    steps = [
        ("11  收集现场新图片与处理结果", ["包含隐患图、正常图、目录外问题、不可判定和复核纠错样本", "原始图片与历史记录保留来源、点位、时间和脱敏状态"], AMBER, "后续持续补充"),
        ("12  专家标注与数据整理", ["确认隐患/正常/证据不足；校正 45 大类、586 子项或新增开放标签", "记录缺陷位置、判据、严重程度、OCR 文本；相似/重复图去重"], AMBER, "人工确认后使用"),
        ("13  进入可复用样本库（当前已具备检索机制）", ["建立样本索引：子项、标签、审核状态、原图/去字图与图像签名", "当前运行可按相似度取已审核正负样本作为模型参考图/文字上下文"], GREEN, "检索已实现"),
        ("14  定期离线评测与扩充", ["按训练集/验证集隔离，使用新旧样本评估召回、误报、不可判定率", "指标不达标先补标签/判据/提示词；超出目录的稳定问题新增子项"], AMBER, "后续流程"),
        ("15  训练/微调候选模型并回归验证", ["在数据量、授权、标签质量及模型平台能力满足后再训练或微调", "对比现网基线与新模型；通过专家抽检和回归门槛后生成版本"], AMBER, "后续规划"),
        ("16  灰度发布 → 监控 → 回滚或继续迭代", ["管理员配置新模型/目录/判据版本，先小流量验证，再逐步启用", "监控响应时间、失败率、漏报与误报；异常时恢复上一稳定版本"], AMBER, "后续发布闭环"),
    ]
    for idx, (title, lines, color, badge) in enumerate(steps):
        h = card(d, x, y, w, title, lines, color, badge)
        if idx < len(steps) - 1:
            arrow(d, W // 2, y + h + 4, W // 2, y + h + 36, color=AMBER if color == AMBER else "#8B98A8")
        y += h + 46

    # loop cue from deployment back to new images
    loop_x = W - M + 22
    d.line((loop_x, y - 80, loop_x, start_y + 5), fill=AMBER, width=4)
    d.line((loop_x, start_y + 5, W - M + 2, start_y + 5), fill=AMBER, width=4)
    d.polygon([(W - M + 2, start_y + 5), (W - M + 18, start_y - 5), (W - M + 18, start_y + 15)], fill=AMBER)
    # Footnote
    y += 10
    draw_h = y + 110
    img = img.crop((0, 0, W, draw_h))
    d = ImageDraw.Draw(img)
    put(d, M, y + 12, "说明：右侧回路线表示持续补图。样本检索 ≠ 自动训练；图片先经专家校验、稳定标注和离线评测，再进入训练/微调与发布流程。", 19, MUTED)
    put(d, M, y + 48, "未核验/模型失败应明确保留为待复核或未完成，不能被改写成“未见隐患”。", 19, MUTED)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT)
    print(f"生成：{OUT} ({img.width}×{img.height})")


if __name__ == "__main__":
    main()
