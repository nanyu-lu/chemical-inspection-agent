"""Render the current single-image inspection flow as a vertical PNG."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[4]
OUTPUT = ROOT / "项目文档/images/化工巡检单图流程节点图-竖版-2026-11-29.png"
WIDTH = 2220
MARGIN = 108
GAP = 32
SLAB = WIDTH - 2 * MARGIN
BG = "#F1F5F9"
INK = "#18273B"
MUTED = "#42536A"
LIGHT = "#60728A"
BORDER = "#D5DFEA"
LINE = "#8394AA"
BLUE = "#1B5DA6"
GREEN = "#08785E"
PURPLE = "#62459C"
AMBER = "#925716"
RED = "#A1413F"


@dataclass(frozen=True)
class Node:
    title: str
    source: str
    text: tuple[str, ...]
    accent: str = BLUE


def facts(title, source, *rows, accent=BLUE):
    return Node(title, source, rows, accent)


ENTRY = facts(
    "01  接收一张巡检图",
    "产品代码/前端/src/pages/ChatPage.tsx  ·  产品代码/后端/src/chem_inspect/api/conversation.py  ·  api/app.py",
    "桌面对话支持选择文件、Ctrl/⌘+V 粘贴、整块对话区拖入。后端校验点位、必填模型字段、文件大小和可解码性。对话每条消息最多 10 张，每张上限 20 MiB。",
    "当前桌面默认使用通用巡检点位 GENERAL。任务接口也可上传帧，按同任务 SHA-256 去重。三方固定算法接口 /detect_single 见 13。",
)
SCOPE = (
    facts("整图巡检 → 03", "conversation.py · choose_scope",
          "只传图直接走整图。图文一起发时，以工作缩略图和文字识别检查范围。明确要求整图时继续。"),
    facts("指定范围 → 03", "conversation.py · worker.py",
          "限定单张图。可指定子项、画面区域或两者。指定区域时裁剪后检查，输出坐标再回原图。"),
    facts("范围不明确 → 返回询问", "conversation.py · Scope",
          "范围识别异常或要求含糊时，保留附件并请用户明确范围。补充后重新决定范围。",
          accent=AMBER),
)
QUEUE = facts(
    "03  保存图片、建帧、进入队列",
    "conversation.py  ·  api/app.py  ·  db.py  ·  worker.py  ·  api/runtime.py  ·  settings.py",
    "记录会话、任务、Frame、所选模型、范围和入图时间。图片保存在本地。解析 EXIF 方向并统一 RGB。",
    "Worker 按入队时间领取 pending 帧，标记 running。应用重启时遗留 running 回 pending。载入当前模型、目录、点位、规则、ROI、读表与复核设置。",
)
EXACT = (
    facts("命中样例 → 10", "reference_cases.py · worker.py",
          "比对文件或像素摘要。九张配套样例直接生成配套类型和原文内容，以普通结果卡呈现。",
          "本帧巡检模型调用为 0。图文请求可能已在 02 调用范围识别。", accent=GREEN),
    facts("未命中或有定向范围 → 05", "worker.py · imaging.py",
          "进入正常识别。明确选择子项时收窄检查项。只圈区域时，在指定区域内保留目录与开放检查。"),
)
QUALITY = facts(
    "05  图像预处理与质量检查",
    "imaging.py · preprocess / assess_quality  ·  pipeline.py · judge_frame_multi",
    "工作图按需缩放，常规长边 1280 px，丝扣、铭牌、表盘等观察条件可提到 1600 px。原始分辨率图用于局部与证据裁剪。",
    "灰度质量采样长边 512 px。检查短边 ≥320 px、边缘强度 ≥5、亮度 25–240、对比度 ≥12。",
)
GATE = (
    facts("通过或质量门禁关闭 → 06", "imaging.py · pipeline.py",
          "进入目录扫描。指定子项或没有可用目录时，在 06 走相应的兼容分支。"),
    facts("启用门禁且未通过 → 10", "pipeline.py · _quality_outcome",
          "帧标记 failed，保留具体质量原因及补拍提示。本帧巡检模型调用为 0，图文范围识别可能已在 02 运行。",
          accent=AMBER),
)
SCAN = facts(
    "06A  第一次模型 · 整图找大类、定位对象、读可见文字",
    "pipeline.py · _catalog_scan  ·  catalog.py · CatalogScan / prepare_text  ·  产品代码/数据与知识/config/sub_items_catalog.yaml",
    "整图一次扫描可返回多个可见大类，优先定位头肩、管道及连接点、其他设备，记录局部坐标和是否需要切片。正式目录为 45 大类 / 586 子项。",
    "目录范围由类别名称、对象和可见证据逐层缩小。没找到大类或扫描失败，开放整图仍继续。高分辨率图可触发切片补扫。",
    "文字与位置作为辅助上下文。工作图只遮盖确认是后加的水印、图注等。现场铭牌和标识保留，原图保留。",
)
ROUTES = (
    facts("目录可用 → 06A", "worker.py · catalog.py",
          "整图或仅圈区域时，扫描当前目录。区域内识别按裁图计算，结果保存前回映整张上传图。"),
    facts("指定子项 → 08", "worker.py · pipeline.py · run_one",
          "只检查选定子项。指定区域从原图裁出，自动点位 ROI 被停用。定向请求停用读表。"),
    facts("目录不可用 / 模拟模式 → 08", "pipeline.py · prescreen / judge_frame",
          "如有启用的试点项，按配置预筛再逐项。预筛调用失败退回已启用项。无可用试点项时走旧 taxonomy 判定。",
          accent=AMBER),
)
CHANNELS = (
    facts("A  目录内 · 找小项并初判", "pipeline.py · _catalog_select  ·  check_items.py",
          "命中的大类分别并发，每类将候选子项交给模型，一次最多回 8 条初判，按大类 / 子项码校验。",
          "同代码试点判据优先。目录缺判据时使用子项名称作参考。按需复用初判或进入 08 单项细查。",
          accent=GREEN),
    facts("B  整图开放 · 补查未命中问题", "pipeline.py · _open_inspection",
          "目录命中与否都对输入范围独立检查。没有小项时可按大类描述，目录外给出问题名称、位置和可见事实。",
          "最多 10 条候选。区分未见明显异常、画面受限和调用失败。调用或解析失败按剩余预算重试一次。",
          accent=PURPLE),
    facts("C  局部复查 · 先大后小", "pipeline.py · _regional_views / _open_inspection  ·  roi.py",
          "找人 → 裁头肩看安全帽。找管道 → 裁连接处看法兰、螺栓、丝扣、跨接与保温。其余设备也可放大检查。",
          "按人员、管道、设备轮转，同类小框优先，最多 6 张局部图。原图长边大于工作目标的 1.25 倍，且拥挤、漏定位或对象超限时，做 2×2 切片，重叠 10%，另保留最多 2 张对象图。",
          accent=GREEN),
    facts("D  读表 OCR · 仅点位命中", "meter.py · read_meter / evaluate  ·  产品代码/数据与知识/config/meter_ranges.yaml",
          "点位存在量程配置才另走读表模型。解析数值和单位，按上下限判断。默认把握低于 0.60、读不清、无有效量程或单位冲突转核实。",
          "独立保留读表结果。通用画面 OCR 与此处数值读表用途不同。",
          accent=PURPLE),
)
DETAIL = (
    facts("08A  单项细查与样本对照", "pipeline.py · run_one  ·  roi.py  ·  sample_library.py",
          "新选入的指定/兼容子项直接做单项判定。目录初判能复用就复用。命中配置 ROI 或样本对照条件时再调用。",
          "按同一大类 / 子项找样本，参考相似度和人工核实状态，兼顾正反样例。最多 3 条说明、2 张 ≤384 px 的参考图。",
          "单项调用或 JSON 解析失败，可重试 1 次。仍失败保留有效初判，否则生成降级记录。细查与证据充分的阳性初判冲突时，保留初判并标记待核实。",
          accent=GREEN),
    facts("08B  脚本校验与规则裁决", "contracts.py  ·  catalog.py  ·  rules.py  ·  产品代码/数据与知识/config/hazard_rules.yaml",
          "Pydantic 校验 JSON、字段、类型及范围。坐标归一化为 0–1000，局部、切片与 ROI 坐标映射回所检图。",
          "目录子项明确不可判定，或阴性把握 <0.60 时转核实。阳性 <0.45 且没有具体证据时转核实。有证据的疑点仍可保留。",
          "0.75 用于部分细查触发与三方接口阳性门槛。开放检查凭可见证据保留疑点并标待核实。规则表已配置，企业判据仍待专家确认。",
          accent=GREEN),
)
MERGE = facts(
    "09  汇集结果、同位置去重、二次模型复核",
    "pipeline.py · arbitrate_outcomes  ·  verify.py · verify_bbox  ·  imaging.py · crop_evidence",
    "类型或观察一致才比较框重叠。IoU ≥0.50 或包含率 ≥0.70 时合并重复。带子项码的发现优先，不同位置分别保留，缺框跳过此步去重。",
    "整图目录流程先去重再复核。配置开启且疑点有框时，从原图按框外扩 25% 裁剪，短边不足 480 px 尝试放大至多 3 倍。复核模型返回是否确认、把握与理由。定向及兼容流程可在单项内复核。",
    "复核通过则补充记录。复核意见不一致或不可用，保留首判并标待人工核查。读表单独汇入。整图「未见明显异常」在已有其他结果时不再另加。",
    accent=GREEN,
)
PERSIST = facts(
    "10  证据、步骤和结果保存",
    "worker.py · TraceList  ·  service.py · persist_event / refresh_task  ·  db.py  ·  storage.py",
    "生成事件时保存可用的证据裁图。裁图短边不足 160 px 或缺合法框时使用对应输入图。手工圈区的结果在保存前映射回整张上传图。",
    "识别途中逐步写 Frame.trace_json，汇总时保存事件、版本、证据和记账信息。SQLite 保存记录，本地存储保存图片。24 小时内同点同类可标记 duplicate_of 并保留记录。",
    "调用失败仍保留已得到的有效发现与异常信息。帧标记 done 或 failed，任务按帧完成情况更新。样例直返和质量未通过也写入记录。",
)
OUTPUTS = (
    facts("11A  普通用户", "ChatPage.tsx  ·  api/app.py  ·  localTime.ts",
          "识别时显示简要运行状态。完成后结果卡以问题图片、类型和内容为主。无明显异常、需补拍及检查未完成按实际情况提示。",
          "普通对话结果隐藏模型选择、置信度与诊断细节。界面时间由 UTC 转为当前设备本地时区。",
          accent=GREEN),
    facts("11B  管理员登录后", "SettingsPage.tsx  ·  InspectionRecord.tsx  ·  FrameTrace.tsx  ·  api/diagnostics.py",
          "桌面设置可点击「管理员登录」。同一张图识别中逐条显示后台步骤，前端轮询更新。完成后可查到各阶段记录和处理结果。",
          "按有记录的字段显示模型、提示词、输出片段、时间、错误、置信度及规则判断等。",
          accent=PURPLE),
)
REVIEW = facts(
    "12  专家复核、结果修正与样本回流",
    "产品代码/前端/src/pages/BoardPage.tsx  ·  api/app.py  ·  worker.py · reviewed_samples",
    "管理员在隐患看板查证据、确认或驳回，记录理由和备注。确认样本与明确标注误报的样本可作为后续现场正反例，在 08A 作对照。",
    "补拍或重试回到 01。确认应纳入目录的新问题进入下面的离线样本整理和判据更新。",
    accent=PURPLE,
)
PLATFORM = facts(
    "13  三方平台 · 指定算法、同步返回",
    "api/detect.py  ·  产品代码/数据与知识/config/detect_single.yaml  ·  pipeline.py · judge_frame_multi  ·  rules.py",
    "请求带 URL、算法 type、timeout、id。当前映射 9 个算法编码。校验并下载图片（20 MiB 上限），按该编码只运行一个已启用子项及其预处理、可用 ROI 和脚本判定。",
    "不走桌面目录扫描、开放整图、局部切片及二次复核。按协议返回结果码、数值、单位及可用证据图。阳性须达到 0.75，无法判定、超时或失败返回业务错误。进入判定的结果写 JSONL 审计。",
    accent=PURPLE,
)
OFFLINE = (
    facts("14  汇总训练及现场样本，建立可用索引",
          "产品代码/数据与知识/scripts/data/extract_docx_images.py · build_docx_labels.py · suggest_sub_code.py · ocr_mask_images.py · sample_library.py",
          "提取批次图片、配套描述和标签，建议匹配大类及子项。含字图片按需提取 OCR、保留原图并生成清洁副本。专家核实异常位置、对应编号与正反例。",
          "通过 python -m chem_inspect.sample_library <批次根目录> 写入运行时索引。后端读取索引和复核记录，带标签的未匹配样本可生成候选。新大类需维护到正式目录才能参与分组扫描。",
          accent=GREEN),
    facts("15  补目录和规则，离线复测后回到 06 / 08",
          "产品代码/数据与知识/scripts/data/build_sub_item_catalog.py · build_check_items.py · merge_batch_into_check_items.py · report_dataset_coverage.py",
          "更新大类、子项、可见判据与排除条件。区分正式编号与目录外候选。检查样本分布和未覆盖项。样本入索引后可先支持检索对照，无需等到固定张数。",
          "用独立现场图跑 eval_all.py / bench_t3_pipeline.py，跟踪漏报、误报、不可判定和时延，再决定更新规则、提示词或模型配置。",
          accent=GREEN),
    facts("16  后续规划 · 图像补强和模型训练",
          "甲方沟通版规划  ·  当前运行图的样本迭代部分",
          "后续可接机器人 / 视频多帧、独立元素检测、增强、几何校验、投票，以及 SFT / LoRA 和灰度回滚。样本检索当前已可用。这些规划尚非单图自动运行节点。",
          accent=AMBER),
)


class Diagram:
    def __init__(self, font_path: str):
        self.font_path = font_path
        self.image = Image.new("RGB", (WIDTH, 14000), BG)
        self.draw = ImageDraw.Draw(self.image)
        self.y = 74

    @cache
    def font(self, size):
        return ImageFont.truetype(self.font_path, size)

    def label(self, x, y, value, size, color=INK):
        self.draw.text((x, y), value, font=self.font(size), fill=color, anchor="lt")

    def wrap(self, value, size, width):
        font = self.font(size)
        row = ""
        lines = []
        # Keep script names and numeric thresholds together when they fit.
        tokens = re.findall(r"[A-Za-z0-9_.+/%≥<–-]+|.", value)
        for token in tokens:
            if row and font.getlength(row + token) > width:
                lines.append(row.rstrip())
                row = ""
            row += token if row else token.lstrip()
        if row:
            lines.append(row.rstrip())
        assert all(font.getlength(line) <= width for line in lines), value
        return lines

    def paragraph(self, x, y, value, size, width, color=MUTED):
        for line in self.wrap(value, size, width):
            self.label(x, y, line, size, color)
            y += size + 11
        return y

    def header(self):
        w = SLAB
        self.draw.rounded_rectangle((MARGIN, self.y, MARGIN + w, self.y + 290), 25, fill="#E7EFF9")
        x = MARGIN + 40
        self.label(x, self.y + 34, "化工巡检 · 隐患识别", 34, BLUE)
        self.label(x, self.y + 82, "一张图片的完整处理流程", 72)
        self.label(x, self.y + 178, "桌面对话、任务上传、脚本裁决、二次复核与后续样本回流", 33, MUTED)
        self.label(x, self.y + 236, "2026.11.29  ·  以当前仓库和配置为准  ·  承接《当前运行与样本迭代全流程》竖图与 11.18 甲方沟通版", 25, LIGHT)
        self.y += 326

    def section(self, title, subtitle, accent=BLUE):
        self.label(MARGIN, self.y, title, 43, accent)
        self.y = self.paragraph(MARGIN, self.y + 64, subtitle, 27, SLAB, LIGHT) + 11
        self.draw.line((MARGIN, self.y, WIDTH - MARGIN, self.y), fill=BORDER, width=2)
        self.y += 24

    def layout(self, node, w):
        content_width = w - 78
        title = self.wrap(node.title, 37, content_width)
        source = self.wrap(node.source, 25, content_width)
        body = [self.wrap(row, 31, content_width - 26) for row in node.text]
        height = 60 + len(title) * 49 + len(source) * 36 + sum(len(row) * 42 + 10 for row in body)
        return title, source, body, height

    def card(self, node, x, y, w, height=None):
        title, source, body, own_height = self.layout(node, w)
        height = height or own_height
        self.draw.rounded_rectangle((x, y, x + w, y + height), 20, fill="white", outline=BORDER, width=2)
        self.draw.rounded_rectangle((x, y, x + 10, y + height), 5, fill=node.accent)
        left = x + 35
        cursor = y + 25
        for row in title:
            self.label(left, cursor, row, 37, node.accent)
            cursor += 49
        for row in source:
            self.label(left, cursor, row, 25, LIGHT)
            cursor += 36
        cursor += 8
        for rows in body:
            self.draw.ellipse((left + 2, cursor + 11, left + 10, cursor + 19), fill=node.accent)
            for row in rows:
                self.label(left + 24, cursor, row, 31, MUTED)
                cursor += 42
            cursor += 10

    def arrow(self, x, y1, y2, color=LINE):
        self.draw.line((x, y1, x, y2 - 8), fill=color, width=4)
        self.draw.polygon(((x - 9, y2 - 12), (x + 9, y2 - 12), (x, y2)), fill=color)

    def single(self, node):
        height = self.layout(node, SLAB)[-1]
        self.card(node, MARGIN, self.y, SLAB, height)
        self.y += height

    def next(self, length=49):
        self.arrow(WIDTH // 2, self.y, self.y + length)
        self.y += length

    def decision(self, value, *, incoming=True):
        if incoming:
            self.next(34)
        center = WIDTH // 2
        d = self.draw
        y = self.y
        d.polygon(((center - 400, y + 50), (center, y), (center + 400, y + 50),
                   (center, y + 100)), fill="#E4EEF9", outline="#A2B8D0", width=2)
        size = 30
        self.label(center - self.font(size).getlength(value) / 2, y + 33, value, size, BLUE)
        self.y += 100

    def row(self, nodes, *, split=False, onward=()):
        w = (SLAB - GAP * (len(nodes) - 1)) // len(nodes)
        xs = [MARGIN + i * (w + GAP) for i in range(len(nodes))]
        mids = [x + w // 2 for x in xs]
        center = WIDTH // 2
        if split:
            track = self.y + 21
            self.draw.line((center, self.y, center, track), fill=LINE, width=4)
            self.draw.line((mids[0], track, mids[-1], track), fill=LINE, width=4)
            for mid in mids:
                self.arrow(mid, track, self.y + 48)
            self.y += 48
        height = max(self.layout(node, w)[-1] for node in nodes)
        for node, x in zip(nodes, xs, strict=True):
            self.card(node, x, self.y, w, height)
        self.y += height
        if onward:
            self.connect([mids[i] for i in onward])

    def connect(self, origins):
        center = WIDTH // 2
        track = self.y + 21
        for x in origins:
            self.draw.line((x, self.y, x, track), fill=LINE, width=4)
        self.draw.line((min(center, *origins), track, max(center, *origins), track),
                       fill=LINE, width=4)
        self.arrow(center, track, self.y + 48)
        self.y += 48

    def parallel(self, nodes):
        # The left rail dispatches to both pairs, and the right rail collects both.
        w = (SLAB - GAP) // 2
        mids = [MARGIN + w // 2, MARGIN + w + GAP + w // 2]
        left, right = MARGIN - 23, WIDTH - MARGIN + 23
        first_track = self.y + 19
        self.draw.line((WIDTH // 2, self.y, WIDTH // 2, first_track), fill=LINE, width=4)
        exits = []
        starts = []
        for offset in (0, 2):
            track = self.y + 19
            starts.append(track)
            self.draw.line((left, track, mids[-1], track), fill=LINE, width=4)
            for x in mids:
                self.arrow(x, track, self.y + 45)
            self.y += 45
            self.row(nodes[offset:offset + 2])
            track = self.y + 20
            exits.append(track)
            self.draw.line((mids[0], track, right, track), fill=LINE, width=4)
            for x in mids:
                self.draw.line((x, self.y, x, track), fill=LINE, width=4)
            self.y = track + 8
        self.draw.line((left, starts[0], left, starts[-1]), fill=LINE, width=4)
        self.draw.line((right, exits[0], right, exits[-1]), fill=LINE, width=4)
        self.arrow(WIDTH // 2, exits[-1], self.y + 20)
        self.y += 31

    def footer(self):
        self.y += 31
        self.draw.line((MARGIN, self.y, WIDTH - MARGIN, self.y), fill=BORDER, width=2)
        self.y = self.paragraph(
            MARGIN, self.y + 23,
            "阅读方式：竖向箭头表示处理顺序，横向分支表示同一决策的不同去向或并行任务。分支中的编号指回对应节点。"
            "  ·  后端文件名以 产品代码/后端/src/chem_inspect 为根，前端文件名以 产品代码/前端/src 为根。数据脚本未重复写 产品代码/数据与知识/scripts/data 前缀。",
            25, SLAB, LIGHT,
        ) + 62


def render(font_path):
    out = Diagram(font_path)
    out.header()
    out.section("一  上传、路由与预处理", "以一张桌面巡检图片为主线。固定算法的三方入口见 13。")
    out.single(ENTRY)
    out.decision("02  用户本次要检查什么？")
    out.row(SCOPE, split=True, onward=(0, 1))
    out.single(QUEUE)
    out.decision("04  是否命中已登记的配套样例？")
    out.row(EXACT, split=True, onward=(1,))
    out.single(QUALITY)
    out.decision("质量门禁结果")
    out.row(GATE, split=True, onward=(0,))
    out.y += 26

    out.section("二  从大类找到细节，并行补查", "目录分支先看整图，再分发四条检查路径。")
    out.decision("06  是否使用完整目录？", incoming=False)
    out.row(ROUTES, split=True, onward=(0,))
    out.single(SCAN)
    out.next()
    out.section("07  分发并行检查", "主模型平台适配 llm/maas.py · 当前试点并发 4，目录线程池最多 6。桌面 Worker 单帧共享在线请求预算 50 秒，单次请求超时配置最多 28 秒。", PURPLE)
    out.parallel(CHANNELS)
    out.section("08  细查与校验", "A 的初判可复用或触发细查。B、C、D 按各自的 JSON 契约校验后汇总。", GREEN)
    for node in DETAIL:
        out.single(node)
        out.next()
    out.single(MERGE)
    out.next()
    out.single(PERSIST)
    out.next()
    out.y += 18

    out.section("三  显示、复核与三方输出", "同一份处理结果用于桌面对话和管理员诊断。三方接口自入口分流。")
    out.row(OUTPUTS, split=True, onward=(1,))
    out.single(REVIEW)
    out.y += 33
    out.single(PLATFORM)
    out.y += 65

    out.section("四  样本补入与后续迭代", "这个循环由离线脚本与复核反馈推动。完成更新后，样本与判据回到在线路径。", GREEN)
    for index, node in enumerate(OFFLINE):
        if index == 1:
            out.next()
        elif index > 1:
            out.y += 44
        out.single(node)
    out.footer()
    assert out.y <= out.image.height
    return out.image.crop((0, 0, WIDTH, out.y))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--font", default="/System/Library/Fonts/STHeiti Medium.ttc",
                        help="Path to an installed Simplified Chinese font.")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    render(args.font).save(args.output, optimize=True)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
