"""Render the current single-photo inspection flow as a dark decision tree."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

from make_flow_diagram import BG, FG, arrow, f_sans
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[4]
OUTPUT = ROOT / "项目文档/images/化工巡检单图流程图-树状决策版.png"
COMPACT_OUTPUT = ROOT / "项目文档/images/化工巡检单图流程图-简练版.png"
WIDTH = 2880
CENTER = WIDTH // 2
LEFT = 585
RIGHT = WIDTH - LEFT
INSET = 110
PANEL = "#171716"
BORDER = "#34332F"
LINE = "#A4A29A"
MUTED = "#C4C2B8"
BLUE = "#85B7EB"
GREEN = "#67D6AF"
RED = "#F29999"
AMBER = "#FAC775"
PURPLE = "#C6AFF2"
FILLS = {
    BLUE: "#18222C",
    GREEN: "#173028",
    RED: "#352224",
    AMBER: "#30271A",
    PURPLE: "#241E30",
}


@dataclass(frozen=True)
class Box:
    title: str
    detail: str = ""
    color: str = BLUE


class Flow:
    def __init__(self, canvas_height=28000):
        self.image = Image.new("RGB", (WIDTH, canvas_height), BG)
        self.draw = ImageDraw.Draw(self.image)
        self.y = 90
        self.point = None
        self.panel_top = 0
        self.forks = 0

    def label(self, x, y, text, size, color=FG, anchor="lt"):
        self.draw.text((x, y), text, font=f_sans(size), fill=color, anchor=anchor)

    def lines(self, text, size, width):
        font = f_sans(size)
        result = []
        for paragraph in text.splitlines():
            line = ""
            for token in re.findall(r"[A-Za-z0-9_./+≥%≤×-]+|.", paragraph):
                if line and font.getlength(line + token) > width:
                    result.append(line.rstrip())
                    line = ""
                line += token if line else token.lstrip()
            if line:
                result.append(line.rstrip())
        assert all(font.getlength(line) <= width for line in result), text
        return result

    def connect(self, *points, color=LINE, head=True, dashed=False):
        arrow(self.draw, list(points), color=color, head=head, dashed=dashed)

    def card_height(self, item, width, compact=False):
        title_size = 31 if compact else 39
        body_size = 26 if compact else 30
        title = self.lines(item.title, title_size, width - 56)
        detail = self.lines(item.detail, body_size, width - 56)
        return 45 + (title_size + 8) * len(title) + (body_size + 9) * len(detail)

    def card(self, x, y, item, width, *, compact=False, height=0):
        title_size = 31 if compact else 39
        body_size = 26 if compact else 30
        height = height or self.card_height(item, width, compact)
        left = x - width // 2
        self.draw.rounded_rectangle((left, y, left + width, y + height), 14,
                                    fill=FILLS[item.color], outline=item.color, width=2)
        self.draw.rounded_rectangle((left + 1, y + 9, left + 8, y + height - 9), 3, fill=item.color)
        cursor = y + 20
        for line in self.lines(item.title, title_size, width - 56):
            self.label(left + 26, cursor, line, title_size)
            cursor += title_size + 8
        for line in self.lines(item.detail, body_size, width - 56):
            self.label(left + 26, cursor, line, body_size, MUTED)
            cursor += body_size + 9
        assert cursor <= y + height - 20, item.title
        return y + height

    def diamond(self, x, y, question, width=720, height=154, size=34):
        lines = self.lines(question, size, int(width * .68))
        pitch = size + 8
        assert len(lines) <= 2, question
        points = [(x, y), (x + width // 2, y + height // 2),
                  (x, y + height), (x - width // 2, y + height // 2)]
        self.draw.polygon(points, fill="#25231C", outline=AMBER, width=2)
        for pos, line in enumerate(lines):
            center_y = y + height // 2 + (2 * pos - len(lines) + 1) * pitch // 2
            self.label(x, center_y, line, size, FG, anchor="mm")
        self.forks += 1
        return points

    def branch(self, x, y, text):
        assert text in ("是", "否")
        color = GREEN if text == "是" else RED
        self.draw.rounded_rectangle((x - 29, y - 23, x + 29, y + 23), 7,
                                    fill=BG, outline=color, width=2)
        self.label(x, y, text, 30, color, anchor="mm")

    def header(self, as_of="2026.11.29"):
        self.label(INSET, self.y, "化工巡检 · 隐患识别 Agent", 43, BLUE)
        self.label(INSET, self.y + 70, "一张图片的树状决策图", 83)
        self.label(INSET, self.y + 185, f"{as_of}  ·  当前仓库流程  ·  以桌面整图巡检为主线", 37, MUTED)
        x = INSET
        for text, color in (("执行", BLUE), ("结果", GREEN), ("失败／拒绝", RED),
                            ("人工／决策", AMBER), ("接口／诊断", PURPLE)):
            self.draw.rounded_rectangle((x, self.y + 251, x + 9, self.y + 280), 3, fill=color)
            self.label(x + 19, self.y + 249, text, 30, MUTED)
            x += round(f_sans(30).getlength(text)) + 63
        self.label(INSET, self.y + 307, "沿箭头追踪单图流程。图边彩线连接跨区分支，虚线表示返回补充信息。", 32, MUTED)
        self.y += 390

    def panel(self, number, title, sources, *, separate=False):
        prior = self.point
        self.panel_top = self.y
        y = self.y
        self.draw.rounded_rectangle((INSET, y, WIDTH - INSET, y + 111), 18,
                                    fill=PANEL, outline=BORDER, width=2)
        self.draw.rounded_rectangle((INSET + 20, y + 19, INSET + 101, y + 91), 15,
                                    fill="#233145", outline=BLUE, width=2)
        self.label(INSET + 60, y + 56, number, 35, BLUE, anchor="mm")
        self.label(INSET + 126, y + 18, title, 43)
        self.label(INSET + 128, y + 70, sources, 27, MUTED)
        if prior and not separate:
            self.connect(prior, (CENTER, y))
        self.y += 164
        self.point = (CENTER, y + 111) if not separate else None

    def finish(self, *, stop=False):
        if self.point:
            self.y = max(self.y, self.point[1] + 42)
        for x in (INSET, WIDTH - INSET):
            self.draw.line((x, self.panel_top + 112, x, self.y), fill=BORDER, width=2)
        self.draw.line((INSET, self.y, WIDTH - INSET, self.y), fill=BORDER, width=2)
        self.y += 76
        if stop:
            self.point = None

    def step(self, item, width=1010):
        if self.point:
            self.connect(self.point, (CENTER, self.y))
        bottom = self.card(CENTER, self.y, item, width)
        self.point = (CENTER, bottom)
        self.y = bottom + 54

    def question(self, question):
        if self.point:
            self.connect(self.point, (CENTER, self.y))
        return self.diamond(CENTER, self.y, question)

    def split(self, question, *, yes, no, join=True):
        _, right, bottom, left = self.question(question)
        branch_y = bottom[1] + 16
        ends = []
        for port, x, decision, item in ((left, LEFT, "否", no), (right, RIGHT, "是", yes)):
            self.connect(port, (x, port[1]), (x, branch_y))
            self.branch((port[0] + x) // 2, port[1], decision)
            ends.append(self.card(x, branch_y, item, 686))
        self.y = max(ends) + 52
        self.point = None
        if join:
            for x, end in zip((LEFT, RIGHT), ends, strict=True):
                self.connect((x, end), (x, self.y), head=False)
            self.connect((LEFT, self.y), (RIGHT, self.y), head=False)
            self.point = (CENTER, self.y)
            self.y += 51
        return (RIGHT, branch_y), (RIGHT + 343, (branch_y + ends[1]) // 2)

    def divert(self, question, decision, item, *, side=-1, loop_to=None):
        _, right, bottom, left = self.question(question)
        port, x = (left, LEFT) if side < 0 else (right, RIGHT)
        branch_y = bottom[1] + 17
        self.connect(port, (x, port[1]), (x, branch_y))
        self.branch((port[0] + x) // 2, port[1], decision)
        end = self.card(x, branch_y, item, 686)
        self.point = bottom
        self.y = max(end + 48, bottom[1] + 90)
        self.branch(CENTER + 45, bottom[1] + 42, "否" if decision == "是" else "是")
        outer_edge = (x + side * 343, (branch_y + end) // 2)
        if loop_to:
            self.side_route(outer_edge, loop_to, returning=True)
        return outer_edge

    def side_route(self, origin, target, *, returning=False):
        rail = INSET + 45 if origin[0] < CENTER else WIDTH - INSET - 45
        approach = target[1] - 26
        self.connect(origin, (rail, origin[1]), (rail, approach),
                     (target[0], approach), target,
                     color=AMBER if returning else LINE, dashed=returning)

    def parallel(self, columns):
        xs = [450, 1110, 1770, 2430]
        track = self.y + 21
        self.connect(self.point, (CENTER, track), head=False)
        self.connect((xs[0], track), (xs[-1], track), head=False)
        top = track + 43
        outer_width = 610
        inner_width = 290
        card_h = max(self.card_height(column[0], outer_width, True) for column in columns)
        diamond_y = top + card_h + 38
        final_y = diamond_y + 154
        heights = max(self.card_height(item, inner_width, True)
                      for column in columns for item in column[2:])
        exits = []
        for x, (intro, decision, yes, no) in zip(xs, columns, strict=True):
            self.connect((x, track), (x, top))
            end = self.card(x, top, intro, outer_width, compact=True, height=card_h)
            self.connect((x, end), (x, diamond_y))
            _, right, _, left = self.diamond(x, diamond_y, decision, width=448, height=126, size=30)
            for port, sign, item, label in ((left, -1, no, "否"), (right, 1, yes, "是")):
                bx = x + sign * 153
                by = port[1] + 26
                self.connect(port, (port[0], by), (bx, by), (bx, final_y))
                self.branch(port[0], by, label)
                self.card(bx, final_y, item, inner_width, compact=True, height=heights)
                exits.append(bx)
        bottom = final_y + heights
        merge = bottom + 26
        for x in exits:
            self.connect((x, bottom), (x, merge), head=False)
        self.connect((min(exits), merge), (max(exits), merge), head=False)
        self.point = (CENTER, merge)
        self.y = merge + 53


def render(as_of="2026.11.29"):
    f = Flow()
    f.header(as_of)
    entrances = {}
    transfers = []
    original_card = f.card
    original_panel = f.panel

    def panel(number, title, sources, **options):
        original_panel(number, title, sources, **options)
        entrances[number] = f.y

    def card(x, y, item, width, **options):
        bottom = original_card(x, y, item, width, **options)
        for target in re.findall(r"(?:转|进入) (0[1-9]|10)(?![0-9])", item.title):
            side = -1 if x < CENTER else 1
            transfers.append((target, x + side * (width // 2), (y + bottom) // 2, side))
        return bottom

    f.panel = panel
    f.card = card

    f.panel("01", "图片接入与图文路由",
            "ChatPage.tsx  ·  api/conversation.py · choose_scope  ·  api/app.py")
    f.step(Box("收到一张巡检图片", "选择文件、Ctrl/⌘+V 或拖入对话区。任务 API 也可提交图片。"))
    f.divert("来自三方固定算法接口？", "是",
             Box("转 10 · 三方算法入口", "携带 URL、算法 type、timeout、id，单独按平台协议返回。", PURPLE), side=1)
    f.divert("点位和图片校验通过？", "否",
             Box("拒绝上传，等待重新提交", "对话每次最多 10 张，每张 ≤20 MiB。文件须可解码，点位须有效。", RED))
    scope_route, _ = f.split(
        "对话请求同时带有文字？",
        yes=Box("根据缩略图与文字选择范围", "模型识别整图、指定区域／小项，或需澄清。"),
        no=Box("选择整图巡检", "纯图对话或任务上传直接走整图。"),
    )
    f.divert("范围明确，可以建帧？", "否",
             Box("保存附件，询问具体范围", "收到补充后重新识别图文范围。", AMBER),
             side=1, loop_to=scope_route)
    f.step(Box("本地保存，建立 Task / Frame",
               "EXIF 方向纠正后统一 RGB。记录 SHA-256、模型、范围与时间。任务上传接口在同任务内按摘要去重。"))
    f.finish()

    f.panel("02", "样例匹配、预处理和质量门禁",
            "worker.py  ·  reference_cases.py  ·  imaging.py  ·  pipeline.py · judge_frame_multi")
    f.step(Box("Worker 领取帧，载入当前设置",
               "pending → running。进程恢复时，遗留 running 回 pending。载入目录、模型、点位、ROI、规则和复核设置。"))
    f.divert("整图且精确命中配套样例？", "是",
             Box("返回配套类型和内容 · 转 08", "登记的九张样例按文件或像素摘要识别。本帧跳过巡检模型。", GREEN), side=1)
    f.step(Box("保留原图，生成工作图和质量报告",
               "常规长边 1280 px，细节条件可提至 1600 px。检测短边 ≥320、边缘强度 ≥5、亮度 25–240、对比度 ≥12。"))
    f.divert("门禁开启且质量不通过？", "是",
             Box("提示补拍 · 转 08", "保存质量原因，帧标记 failed。本帧巡检调用为 0，重新拍照后回 01。", RED))
    f.finish()

    f.panel("03", "第一次模型 · 人、机、料、环与画面重点",
            "worker.py  ·  catalog.py · CatalogScan / prepare_text  ·  pipeline.py · _catalog_scan")
    f.divert("明确指定检查小项？", "是",
             Box("按指定子项检查 · 转 05", "指定区域先从原图裁剪，结果坐标最后映回。停用整图目录分支和读表。", PURPLE), side=1)
    f.divert("完整目录可用？", "否",
             Box("走兼容流程 · 转 05／转 08", "有试点项时按需预筛，有候选转 05。无试点项走旧 taxonomy，结果转 08。", AMBER))
    f.step(Box("逐维度观察并标出画面重点",
               "人看 PPE、火线和可见违章。机看管道、设备、仪表、消防与安全设施。"
               "料看化学品容器和存储。环看非常规作业、堆垛及 5S。记录居中正对等重点区、可见文字和切片提示。"
               "大类与正式目录的 45 类对应。"), width=1230)
    f.divert("四个维度的观察完整返回？", "否",
             Box("记录首轮识别未完成 · 转 04", "保留已知类别线索与开放检查。整轮解析失败仍可切片补扫，失败单独留记录。", RED))
    f.split("识别到画面文字？",
            yes=Box("提取文字和位置作上下文", "工作图只遮后加水印和图注。现场铭牌与原始图片保留。"),
            no=Box("使用工作图直接分发"))
    f.finish()

    f.panel("04", "四路并行检查 · 从大类找小项，也从局部补漏",
            "pipeline.py · _catalog_select / _open_inspection / _regional_views  ·  meter.py  ·  llm/maas.py")
    f.step(Box("以当前检查范围并行分发",
               "目录线程池最多 6。在线 Worker 单帧共享请求预算 50 秒，单次请求超时设置最多 28 秒。", PURPLE))
    f.parallel((
        (Box("A 目录逐条筛查", "按命中大类分组，每批最多 12 项。同码试点判据优先，其余用目录判据或条目说明。"),
         "命中适用大类？",
         Box("逐编号判定", "每项记录排除、无对象、证据不足或疑似。", GREEN),
         Box("跳过目录内", "开放与局部继续。", AMBER)),
        (Box("B 整图开放", "独立检查当前整图或指定区域，目录命中时仍执行。失败可在预算内重试一次。", PURPLE),
         "得到合法结果？",
         Box("检查有效", "疑点、无明显异常或画面受限。转 07。", GREEN),
         Box("检查失败", "重试仍失败则记录降级。转 07。", RED)),
        (Box("C 原图局部", "找人后看安全帽、安全带、手套、护目镜、火线及可见操作。找管道后看连接点，也裁安全设施及其他对象。"),
         "达到分块条件？",
         Box("2×2 重叠切片", "重叠 10%，还可加 2 张对象图。转 07。", GREEN),
         Box("有框则裁对象", "最多 6 张，按人/管道/设备轮转。结果转 07。")),
        (Box("D 独立 OCR 读表", "meter_ranges.yaml 配置点位与量程，模型解析数值和单位。", PURPLE),
         "整图且配置量程？",
         Box("启动读表 · 转 07", "按量程裁决。低可信或读不清转核查。", GREEN),
         Box("跳过读表", "保留其余检查。", AMBER)),
    ))
    f.step(Box("并行分发结果 · 目录候选同时进入 05",
               "A 的疑似或证据不足项目可继续细查与裁决（05、06）。读表按量程裁决后到 07。"
               "开放检查每次最多返回 10 条。分块要求原图长边超过工作目标 1.25 倍，且提示切片、无有效对象或对象超限。"
               "点位读表默认置信度门槛 0.60。", PURPLE), width=1540)
    f.split("开放检查发现目录内新大类？",
            yes=Box("补调度该类的逐项筛查", "在当前预算内按 04A 检查该类每个子项，继续核对覆盖。"),
            no=Box("用已有的筛查记录核对"))
    complete = f.divert("各批子项均有唯一判定状态？", "是",
                        Box("记录逐项覆盖", "记录全部应查和已查编号，证据不足也有独立状态。", GREEN),
                        side=1)
    f.step(Box("补查遗漏或重复编号", "只针对没有唯一有效状态的编号补查一次。"))
    f.split("补查后仍有未完成编号？",
            yes=Box("记录目录未完成", "列出缺项编号并保留开放发现，结论仍需核实。", AMBER),
            no=Box("记录补齐后的逐项状态", color=GREEN))
    f.side_route(complete, (CENTER, f.y))
    f.step(Box("将开放发现与目录逐项结果对照",
               "按具体部位和现象区分可见问题、证据不足、调用失败和未见异常。"))
    f.divert("可与已有阳性匹配小项对应？", "是",
             Box("记为匹配小项 · 转 07", "保留大类和小项编号、实际照片现象与证据。", GREEN), side=1)
    f.divert("大类存在且已排清典型小项？", "是",
             Box("有大类、无对应小项 · 转 07", "用模型基于画面给出具体疑点，保留大类编号和来源。", GREEN), side=1)
    f.split("可明确属目录外维度？",
            yes=Box("目录外发现 · 转 07", "用模型描述可见现象，保留目录外来源。", GREEN),
            no=Box("归类待核实 · 转 07", "有可见疑点可保留。目录扫描失败、清单未查完或部分证据不足分别记录。", AMBER),
            join=False)
    f.finish(stop=True)

    f.panel("05", "目录子项细查与模型输出校验",
            "pipeline.py · run_one  ·  check_items.py  ·  roi.py  ·  sample_library.py  ·  contracts.py",
            separate=True)
    f.divert("目录初判可直接复用？", "是",
             Box("使用首判 · 转 06", "已有初判且没有触发 ROI 或样本细查条件。", GREEN), side=1)
    f.split("命中该子项的 ROI 配置？",
            yes=Box("从原图裁出配置区域", "roi.py 裁剪并记录原图位置。细查结果坐标随后回映。"),
            no=Box("使用当前工作图", "若用户已经指定画面区域，沿用用户圈选的范围。"))
    f.step(Box("用对应子项判据做单项检查",
               "sample_library.py 选最多 3 条说明、2 张参考图。保留目录编号，将名称收窄为照片实际部位和单一异常。"
               "只输出本次待检图上的证据。"))
    f.divert("单项输出合法？", "是",
             Box("接收细查结果 · 转 06", "校验字段、类型和范围。若与有可见证据的阳性初判冲突，保留初判并标待核查。", GREEN), side=1)
    f.step(Box("在剩余预算内重试一次", "重试仍执行同一子项。"))
    f.divert("重试输出合法？", "是",
             Box("接收重试结果 · 转 06", "同样检查细查与初判是否冲突。", GREEN), side=1)
    f.split("有可用的目录初判？",
            yes=Box("回退至目录初判 · 转 06", color=GREEN),
            no=Box("生成降级事件 · 转 07", "保留异常原因，进入待核查。", RED), join=False)
    f.finish(stop=True)

    f.panel("06", "脚本规则裁决 · 目录子项",
            "rules.py · decide_sub_item  ·  产品代码/数据与知识/config/hazard_rules.yaml",
            separate=True)
    f.divert("模型明确标记不可判定？", "是",
             Box("不可判定 · 转 07", "记录原因和证据，待人工核查。", AMBER))
    negative = f.divert("模型报告未发现该缺陷？", "是",
                        Box("进入阴性结果判断", "按阴性阈值继续检查。", PURPLE), side=1)
    f.divert("阳性把握 <0.45 且无具体证据？", "是",
             Box("证据不足 · 转 07", "保留记录，进入待核查。", AMBER))
    f.step(Box("生成疑似隐患 · 转 07",
               "目录结果带大类／小项代码。企业判据仍待确认。0.75 也用于部分细查及三方接口。", GREEN))
    f.y += 20
    f.point = None
    f.side_route(negative, (CENTER, f.y))
    f.split("06A  阴性把握 ≥0.60？",
            yes=Box("未见该项异常 · 转 07", color=GREEN),
            no=Box("阴性证据不足 · 转 07", "标待人工核查。", AMBER), join=False)
    f.finish(stop=True)

    f.panel("07", "多路汇合与二次模型复核",
            "pipeline.py · arbitrate_outcomes  ·  verify.py · verify_bbox  ·  roi.py",
            separate=True)
    f.step(Box("汇合 04B/C/D、05 降级和 06 裁决结果",
               "局部及切片的框映回所检图。已有其他结果时，整图的「未见明显异常」通常不另加。读表结果单独汇入。"))
    f.split("同一问题且证据框重叠？",
            yes=Box("合并重复发现", "IoU ≥0.50 或小框包含率 ≥0.70。目录编号优先，原记录保留。"),
            no=Box("分别保留发现", "不同位置或类型分别记录。缺合法框时跳过该步。"))
    f.divert("复核已启用且有效疑点有框？", "否",
             Box("保留当前结果 · 转 08", "指定子项或兼容流程的复核可以在 05 单项内执行。", GREEN))
    f.step(Box("二次模型只核对证据局部",
               "从原图按框外扩 25% 裁切，短边不足 480 px 可放大至 3 倍。复核模型返回确认状态、把握和理由。"))
    f.split("二次模型确认该疑点？",
            yes=Box("保留结果并追加复核通过", color=GREEN),
            no=Box("保留首判，标待人工核查", "复核意见不一致、模型失败或裁图不可用均保留首判。", AMBER))
    f.finish()

    f.panel("08", "证据保存、入库与界面输出",
            "pipeline.py · _save_evidence  ·  service.py  ·  db.py  ·  storage.py  ·  api/app.py  ·  InspectionRecord.tsx  ·  FrameTrace.tsx")
    f.step(Box("接收 02 直返／补拍或 07 汇合结果",
               "证据在各事件生成时保存。圈选区域的坐标在写入前回映上传整图。"))
    f.split("有合法框且裁图短边 ≥160 px？",
            yes=Box("保留可读证据裁图", "证据裁图基于合法定位，事件关联裁图。"),
            no=Box("保留相应输入图", "缺框或裁图过小，回退到工作图或该路输入。"))
    f.step(Box("SQLite 保存全部事件和诊断",
               "保存证据、来源、规则版本与用量。逐步写 Frame.trace_json，更新帧与任务状态。"
               "企业标准或制度条款待补充来源及专家确认。现场依据使用可见现象和证据图。"), width=1250)
    f.split("本帧各路结果均执行成功？",
            yes=Box("单帧已完成", "可能有疑点、未见异常或证据不足。", GREEN),
            no=Box("单帧标记失败", "保留已产出的发现。界面按实际结果提示降级、核实或补拍。", AMBER))
    f.divert("管理员诊断已解锁？", "是",
             Box("管理员查全部发现 · 可转 09", "从设置登录。识别时逐步看诊断，完成后查逐项覆盖、来源、排序、提示词和置信度。", PURPLE),
             side=1)
    f.divert("至少有一条带可见证据的疑点？", "否",
             Box("显示当前结论 · 结束", "有证据局限、检查失败或质量问题时提示核实／补拍。检查有效且未见异常时显示未见异常。", AMBER))
    f.step(Box("按优先条件排可见疑点",
               "依次比较可能严重后果、安全设施、画面重点。满足多条件的发现计一次。"
               "并列按置信度降序、目录编号、画面位置（从上到下、从左到右）、标题和事件 ID 确定顺序。"), width=1250)
    f.split("可展示疑点超过单图上限？",
            yes=Box("展示排序前 5 条以内 · 结束", "读取 hazard_rules.yaml 上限。用户看到问题图片、类型和具体内容。", GREEN),
            no=Box("按顺序展示全部可见疑点 · 结束", "证据不足单独记为待核实，已保存的事件供专家复核。", GREEN),
            join=False)
    f.finish(stop=True)

    f.panel("09", "专家确认与样本回流",
            "BoardPage.tsx  ·  worker.py · reviewed_samples  ·  sample_library.py  ·  产品代码/数据与知识/scripts/data/  ·  产品代码/数据与知识/scripts/eval/",
            separate=True)
    f.split("专家确认该处疑点？",
            yes=Box("确认缺陷，保存正例", "带证据和检查项编号，可供后续参考。", GREEN),
            no=Box("记录驳回理由或补拍", "明确的误报可作反例。缺证据可补拍，回 01。", AMBER))
    f.step(Box("新图片和文字经离线整理后索引",
               "extract_docx_images.py 抽图，build_docx_labels.py / suggest_sub_code.py 辅助标注归类。"
               "ocr_mask_images.py 产出 OCR 与清洁副本。sample_library.py 建立索引。", PURPLE), width=1310)
    f.split("样本可归入当前子项？",
            yes=Box("更新该子项样本", "下一张图在 05 同类细查时可检索对照。", GREEN),
            no=Box("登记目录外候选", "专家定类、编号及判据后，可通过 build_sub_item_catalog.py 更新目录。下一张图回 03。", AMBER))
    f.step(Box("评测后更新目录、判据和模型配置",
               "report_dataset_coverage.py 检查覆盖。eval_all.py / bench_t3_pipeline.py 比较漏报、误报和时延。"
               "SFT / LoRA、独立元素检测、投票、多帧、几何校验均属于后续规划。", PURPLE), width=1310)
    f.finish(stop=True)

    f.panel("10", "三方平台分支 · 从 01 跳入",
            "api/detect.py  ·  产品代码/数据与知识/config/detect_single.yaml  ·  pipeline.py  ·  rules.py",
            separate=True)
    f.divert("算法已启用且可下载图片？", "否",
             Box("返回业务失败", "算法无效、下载失败、超限或文件为空。", RED))
    f.step(Box("同步运行指定的一个子项",
               "映射 9 个算法编码。预处理和脚本判断按该子项运行。该路径跳过目录扫描、开放检查和二次复核。"))
    f.divert("结果有效、可判断且未超时？", "否",
             Box("返回业务失败", "失败或无法判定用业务码 500，数据为空。进入判定的调用有 JSONL 审计。", RED))
    _, positive = f.split(
        "模型报告存在缺陷？",
        yes=Box("进入阳性检查", "还须满足脚本隐患判定和平台阈值。", AMBER),
        no=Box("返回正常值", "HTTP 200 封装业务码 200、值、单位和可用证据图。", GREEN),
        join=False,
    )
    f.side_route(positive, (CENTER, f.y))
    f.split("10A  判为隐患且把握 ≥0.75？",
            yes=Box("返回缺陷值", "业务码 200，附单位和可用证据图。", GREEN),
            no=Box("返回业务失败", "业务码 500，转人工核查。", RED), join=False)
    f.finish(stop=True)

    f.label(INSET, f.y, "代码路径简写以 产品代码/后端/src/chem_inspect 或 产品代码/前端/src 为根。图中置信度为模型自评，用于流程裁决。", 29, MUTED)
    assert f.y + 100 < f.image.height
    assert f.forks >= 22
    print(f"{f.forks} decision nodes")
    margin = 235
    height = f.y + 100
    result = Image.new("RGB", (WIDTH + 2 * margin, height), BG)
    result.paste(f.image.crop((0, 0, WIDTH, height)), (margin, 0))
    draw = ImageDraw.Draw(result)
    routes = sorted({(target, side) for target, _, _, side in transfers})
    colors = (BLUE, PURPLE, GREEN, AMBER)
    for index, (target, side) in enumerate(routes):
        sources = [(x + margin, y) for number, x, y, direction in transfers
                   if (number, direction) == (target, side)]
        lane = sum(direction == side for _, direction in routes[:index])
        rail = margin + (0 if side < 0 else WIDTH) + side * (28 + lane * 27)
        color = colors[(int(target) - 1) % len(colors)]
        destination_y = entrances[target]
        approach = destination_y - (23 if side < 0 else 39)
        first = min(y for _, y in sources)
        last = max(y for _, y in sources)
        arrow(draw, [(rail, min(first, approach)), (rail, max(last, approach))],
              color=color, head=False)
        for x, y in sources:
            arrow(draw, [(x, y), (rail, y)], color=color, head=False)
            draw.ellipse((rail - 5, y - 5, rail + 5, y + 5), fill=color)
        center = CENTER + margin
        arrow(draw, [(rail, approach), (center, approach), (center, destination_y)], color)
    return result


def render_compact():
    f = Flow(canvas_height=9000)
    f.label(INSET, 76, "化工巡检 · 单图识别", 42, BLUE)
    f.label(INSET, 144, "一张图片的简版决策树", 80)
    f.label(INSET, 255, "桌面巡检主线  ·  沿「是／否」箭头查看去向  ·  虚线返回上传", 36, MUTED)
    f.y = 347

    f.panel("01", "上传与预处理", "conversation.py  ·  worker.py  ·  reference_cases.py  ·  imaging.py")
    upload = (CENTER, f.y)
    f.step(Box("上传一张巡检照片", "纯图片走整图检查。图文请求按指定范围检查，范围不清时先询问。"))
    f.divert("整图命中配套样例？", "是",
             Box("生成配套结果 · 转 03 保存", "用登记的问题类型和内容，跳过模型巡检。", GREEN), side=1)
    f.step(Box("检查图片质量", "纠正方向、保留原图，生成用于识别的工作图。"))
    f.divert("质量门禁已通过或关闭？", "否",
             Box("提示补拍", "记录原因，重新上传照片。", AMBER), loop_to=upload)
    f.finish()

    f.panel("02", "找到疑点与归类", "catalog.py  ·  pipeline.py  ·  roi.py")
    f.step(Box("首轮按人、机、料、环看图",
               "定位人员、设备与安全设施，标记画面重点。可见文字作为辅助。"))
    f.split("命中目录中的大类？",
            yes=Box("逐项查该大类，同时开放补查",
                    "漏项补查一次，仍缺项记待核实。", GREEN),
            no=Box("继续开放检查和局部补查",
                   "新发现目录内大类时，再补查该类小项。", PURPLE))
    f.divert("照片中发现可见疑点？", "否",
             Box("生成结论 · 转 03 保存",
                 "检查有效且无发现则显示未见异常。证据不足或检查未完成则待核实。", AMBER))
    matched = f.divert("有匹配的目录小项？", "是",
                       Box("保留原编号", "描述照片中的实际部位和问题。", GREEN), side=1)
    f.split("能确认问题对应目录大类？",
            yes=Box("有大类、无匹配小项",
                    "清单核对完成后保留大类和疑点。未查完则待核实。", GREEN),
            no=Box("开放发现", "确认在目录外时保留来源，归类不明时标待核实。", PURPLE))
    f.side_route(matched, (CENTER, f.y))
    f.step(Box("汇合发现", "校验模型输出，合并同位置、同类型的重复发现。"))
    f.finish()

    f.panel("03", "复核与留存", "verify.py  ·  worker.py  ·  service.py")
    f.split("已启用复核且疑点有框？",
            yes=Box("二次模型核对局部证据",
                    "复核意见不同或复核不可用时，保留首判并标待核查。", PURPLE),
            no=Box("保留现有结论"))
    f.step(Box("保存证据图和全部事件",
               "保存检查来源和诊断记录。企业标准条款待补充及专家确认。", GREEN))
    f.finish()

    f.panel("04", "展示结果与样本回流", "api/app.py  ·  service.py  ·  sample_library.py")
    f.divert("管理员诊断已解锁？", "是",
             Box("管理员可看全部发现",
                 "查看逐项覆盖及诊断。专家复核后可将样本补充到后续对照。", PURPLE), side=1)
    f.step(Box("普通用户按可见证据查看疑点",
               "优先考虑严重后果、安全设施、画面重点。"))
    f.split("可展示疑点超过 5 条？",
            yes=Box("按优先顺序展示前 5 条", "结果卡包含图片、问题类型和可见现象。", GREEN),
            no=Box("显示全部可见疑点或本次结论", "有疑点时展示同样的结果卡。", GREEN),
            join=False)
    f.finish(stop=True)

    return f.image.crop((0, 0, WIDTH, f.y))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compact", action="store_true", help="Render the concise desktop flow.")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--as-of", default="2026.11.29", help="Snapshot date for the detailed header.")
    args = parser.parse_args()
    output = args.output or (COMPACT_OUTPUT if args.compact else OUTPUT)
    output.parent.mkdir(parents=True, exist_ok=True)
    result = render_compact() if args.compact else render(args.as_of)
    result.save(output, optimize=True)
    print(output.resolve(), result.size)


if __name__ == "__main__":
    main()
