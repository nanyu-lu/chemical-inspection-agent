#!/usr/bin/env python3
"""隐患识别 Agent · 业务流程图 v0.4（含分支）。

相对 v0.3 的改动只有一处结构性变化 + 一处事实订正：
- 06 的「适用性预筛」从**硬闸门**改为**排序器**：判无不再终止整帧，
  改为按 confidence 分配名额、低置信强制放行、全空时兜底粗扫；
- 口径订正：`max_calls_per_frame=10` 是自设预算（1 预筛 + 9 子项），
  不是系统上限；45/586 → 65 条判据（56 条 draft）→ 启用 9 条。

画法：
- 中间一条竖直主链（17 步），卡片颜色表示状态；
- 需要展开的步骤在下方画**真正的分支图**：◆ 菱形判断点，
  是/否 各走一条支线（右/左），支线末端是结果框，最后汇回主链；
- 颜色：绿=正向结果，红=降级/失败，琥珀=转人工，蓝=执行动作。

用法：python 产品代码/数据与知识/scripts/diagram/make_agent_final_diagram.py
产物：项目文档/images/隐患识别Agent-最终流程图.png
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

ROOT = Path(__file__).resolve().parents[4]
OUT = ROOT / "项目文档" / "images" / "隐患识别Agent-流程图-v0.4.png"

W = 2480
CX = 1240
CARD_W = 860
CARD = "#1A1A19"
PLAN_CARD = "#1D1A13"
CARD_STROKE = "#3A3A36"
MONO_FG = "#CDCAC2"
OUT_FG = "#B5B1A7"
PHASE_COLOR = {"P1": "#EF9F27", "P2": "#9C9A92", "项目组": "#5DCAA5"}
OK = "#5DCAA5"
BAD = "#F09595"
HUMAN = "#EF9F27"
ACT = "#85B7EB"

NODE_H = {"proc": 106, "dec": 134, "end": 106}
NODE_W = {"proc": 620, "dec": 470, "end": 620}
LANE_X = {0: 0, 1: 700, -1: -700}
VGAP = 48
ROW_PITCH = 168      # 分支区每行的垂直间距（压扁一点，避免整图过长）
BAND_TOP_PAD = 56
BAND_BOT_PAD = 72

# 两条纵向回路通道（在卡片与支线之外，不会被遮住）
GUT_L = 206   # 重拍回路：判不了 → 回到拍摄
GUT_R = 2292  # 人工回路：转人工 → 输出/复核

TONE = {"ok": OK, "bad": BAD, "human": HUMAN, "act": ACT, "": "#8A8578"}


def wrap(text: str, width_px: int, size: int) -> list[str]:
    """按像素宽度粗暴折行（中文按 size 估算）。"""
    lines = []
    cur = ''
    font = f_sans(size)
    for ch in text:
        if cur and font.getlength(cur + ch) > width_px:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def draw_node(
    d: ImageDraw.ImageDraw,
    kind: str,
    x: int,
    y: int,
    w: int,
    h: int,
    text: str,
    tone: str,
) -> None:
    color = TONE.get(tone, TONE[""])
    if kind == "dec":
        pts = [(x + w // 2, y), (x + w, y + h // 2), (x + w // 2, y + h), (x, y + h // 2)]
        d.polygon(pts, fill="#1B1A15", outline=color)
        d.line(pts + [pts[0]], fill=color, width=2)
        lines = wrap(text, w - 170, 26)
        total = len(lines) * 36
        ty = y + h // 2 - total // 2 + 3
        for line in lines:
            d.text((x + w // 2, ty), line, font=f_sans(26), fill="#FFFFFF", anchor="ma")
            ty += 36
        return

    radius = 34 if kind == "end" else 12
    fill = "#17352F" if tone == "ok" else ("#3A1F1F" if tone == "bad" else "#1A1A19")
    d.rounded_rectangle([x, y, x + w, y + h], radius=radius, fill=fill, outline=color, width=2)
    d.rectangle([x + 2, y + 8, x + 8, y + h - 8], fill=color)
    lines = wrap(text, w - 52, 28)
    total = len(lines) * 36
    ty = y + h // 2 - total // 2 + 2
    for line in lines:
        d.text((x + 26, ty), line, font=f_sans(28), fill="#FFFFFF")
        ty += 36


def layout_band(graph: dict, top: int) -> tuple[dict[int, tuple[int, int, int, int]], int, int]:
    """按入边约束排版：支线节点一定排在源节点下方，避免线往上拐。"""
    nodes = graph["nodes"]
    incoming: dict[int, list[int]] = {i: [] for i in range(len(nodes))}
    for src, dst, _label in graph["edges"]:
        incoming[dst].append(src)

    # Explicit rows make sibling branches align and reserve a clear merge row.
    rows = graph['rows']
    pos = {}
    for i, (kind, lane, _text, _tone) in enumerate(nodes):
        w, h = NODE_W[kind], NODE_H[kind]
        pos[i] = (CX + LANE_X[lane] - w // 2,
                  top + BAND_TOP_PAD + rows[i] * ROW_PITCH + (ROW_PITCH - h) // 2, w, h)

    band_bottom = max(y + h for _x, y, _w, h in pos.values()) + BAND_BOT_PAD
    center = [i for i, n in enumerate(nodes) if n[1] == 0]
    last = center[-1]
    _x, exit_y, _w, exit_h = pos[last]
    return pos, band_bottom, exit_y + exit_h


def draw_band(
    d: ImageDraw.ImageDraw, top: int, graph: dict, title: str
) -> tuple[int, int, dict[str, list[int]]]:
    nodes = graph["nodes"]
    pos, band_bottom, exit_y = layout_band(graph, top)

    d.rounded_rectangle(
        [150, top, W - 150, band_bottom], radius=10, fill="#121211", outline="#26261F", width=1
    )
    d.text((172, top + 10), f"分支线路 · {title}", font=f_sans(17), fill="#B5B1A7")

    edge_labels = []
    for src, dst, label in graph["edges"]:
        sx, sy, sw, sh = pos[src]
        tx, ty, tw, _th = pos[dst]
        s_lane, d_lane = nodes[src][1], nodes[dst][1]
        s_kind = nodes[src][0]

        start = (sx + sw // 2, sy + sh)
        finish = (tx + tw // 2, ty)
        if s_lane == d_lane:
            pts = [start, finish]
            label_at = (start[0] + 48, sy + sh + 28)
        elif s_kind == 'dec' and d_lane != 0:
            port = (sx + (sw if d_lane > s_lane else 0), sy + sh // 2)
            pts = [port, (finish[0], port[1]), finish]
            label_at = ((port[0] + finish[0]) // 2, port[1] - 20)
        else:
            gutter = CX + (350 if s_lane > 0 else -350)
            approach = ty - 30
            pts = [start, (start[0], sy + sh + 24),
                   (gutter, sy + sh + 24), (gutter, approach),
                   (finish[0], approach), finish]
            label_at = (start[0] + 48, sy + sh + 22)

        arrow(d, pts, color="#AAA79F", head=True)
        if label and label_at:
            color = OK if label == "是" else BAD
            edge_labels.append((label_at, label, color))

    for i, (kind, _lane, text, tone) in enumerate(nodes):
        x, y, w, h = pos[i]
        draw_node(d, kind, x, y, w, h, text, tone)

    # Render labels last, with a solid backing so no connector can obscure them.
    for (lx, ly), label, color in edge_labels:
        d.rounded_rectangle((lx - 28, ly - 23, lx + 28, ly + 23),
                            radius=8, fill='#121211', outline=color, width=2)
        d.text((lx, ly), label, font=f_sans(30), fill=color, anchor='mm')

    # —— 出口：不留断头。三类：重拍回路 / 人工回路 / 直接返回 ——
    loops: dict[str, list[int]] = {"retake": [], "human": []}
    for category, caption in [('retake', '回到 02 · 重新拍摄'),
                              ('human', '→ 转至 16 · 人工复核')]:
        for idx in graph.get(category, []):
            x, y, w, h = pos[idx]
            d.text((x + 20, y + h + 14), caption,
                   font=f_sans(18), fill=HUMAN)
    for idx in graph.get("exit", []):
        x, y, w, h = pos[idx]
        d.text(
            (x + w, y + h + 8),
            "→ 返回平台 / 前端",
            font=f_sans(17),
            fill="#B5B1A7",
            anchor="ra",
        )
    for idx, note in graph.get("notes", []):
        x, y, w, h = pos[idx]
        d.text((x, y + h + 30), note, font=f_sans(17), fill="#B5B1A7")

    center_nodes = [i for i, n in enumerate(nodes) if n[1] == 0]
    last = center_nodes[-1]
    _x, exit_y, _w, exit_h = pos[last]
    return band_bottom, exit_y + exit_h, loops


def measure_band(graph: dict) -> int:
    _pos, bottom, _exit = layout_band(graph, 0)
    return bottom




GRAPHS: dict[int, dict] = {
    1: {
        "exit": [4],
        "nodes": [
            ("proc", 0, "收到请求：url/type/id 或上传文件", ""),
            ("dec", 0, "是平台通道？", ""),
            ("proc", 1, "GET 下载图片（≤20 MiB，超时−1s）", "act"),
            ("dec", 1, "下载成功？", ""),
            ("end", -1, "返回 500：文件无法下载", "bad"),
            ("proc", 0, "统一为 bytes + point_id", "act"),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "是"),
            (1, 5, "否"),
            (2, 3, ""),
            (3, 5, "是"),
            (3, 4, "否"),
        ],
    },
    3: {
        "retake": [2],
        "nodes": [
            ("proc", 0, "EXIF 方向纠正", "act"),
            ("dec", 0, "质量门禁通过？", ""),
            ("end", -1, "需重拍：1 条事件，0 次模型调用", "bad"),
            ("proc", 1, "分辨率分档：细节 1600 / 常规 1280", "act"),
            ("dec", 0, "命中 ROI 配置？", ""),
            ("proc", -1, "从原图裁剪并放大（≤3×）", "act"),
            ("proc", 1, "用整帧工作图", "act"),
            ("proc", 0, "送模型判定（第 8 步）", "act"),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "否"),
            (1, 3, "是"),
            (3, 4, ""),
            (4, 5, "是"),
            (4, 6, "否"),
            (5, 7, ""),
            (6, 7, ""),
        ],
    },
    6: {
        "human": [5],
        "exit": [3],
        "nodes": [
            ("proc", 0, "逐子项 1 次调用（并发 4，≤9 次）", "act"),
            ("dec", 0, "该点位配了量程？", ""),
            ("proc", 1, "OCR 支路：qwen-vl-ocr 只读数", "act"),
            ("end", 1, "量程表判：超限 / 正常 / 无量程", "ok"),
            ("dec", 0, "该子项调用失败？", ""),
            ("end", -1, "degraded 事件 + 强制人工", "bad"),
            ("end", 0, "进入视觉判定", ""),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "是"),
            (1, 4, "否"),
            (2, 3, ""),
            (4, 5, "是"),
            (4, 6, "否"),
        ],
    },
    8: {
        "human": [4],
        "nodes": [
            ("proc", 0, "qwen3-vl-plus 只看这一个子项", "act"),
            ("dec", 0, "返回合法 JSON？", ""),
            ("proc", 1, "重试 1 次（附「只输出 JSON」）", "act"),
            ("dec", 1, "仍不合法？", ""),
            ("end", -1, "degraded 事件 + 强制人工", "bad"),
            ("end", 0, "present / confidence / bbox", "ok"),
        ],
        "edges": [
            (0, 1, ""),
            (1, 5, "是"),
            (1, 2, "否"),
            (2, 3, ""),
            (3, 5, "否"),
            (3, 4, "是"),
        ],
    },
    11: {
        "human": [2, 6],
        "exit": [4],
        "nodes": [
            ("proc", 0, "读 present / confidence / undecidable", ""),
            ("dec", 0, "undecidable = true？", ""),
            ("end", -1, "不判隐患 + 强制人工", "human"),
            ("dec", 0, "present = false？", ""),
            ("end", 1, "未发现缺陷（不入统计）", "ok"),
            ("dec", 0, "confidence ≥ 0.45？", ""),
            ("end", -1, "不判隐患 + 强制人工", "human"),
            ("end", 0, "判隐患：等级 + 处置 + SOP + 去重", "ok"),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "是"),
            (1, 3, "否"),
            (3, 4, "是"),
            (3, 5, "否"),
            (5, 6, "否"),
            (5, 7, "是"),
        ],
    },
    13: {
        "human": [6],
        "nodes": [
            ("proc", 0, "已判隐患 + bbox", ""),
            ("dec", 0, "触发复核？（平台通道跳过）", ""),
            ("end", -1, "跳过复核（保 15 s 预算）", "human"),
            ("proc", 1, "外扩 25% 裁剪 → 短边 480", "act"),
            ("proc", 1, "换 qwen3.5-omni-plus 只问这一块", "act"),
            ("dec", 0, "复核结果？（不可用→保留+人工）", ""),
            ("end", -1, "不通过：不判隐患 + 等级置空", "bad"),
            ("end", 1, "通过：保留隐患 + 追加复核结论", "ok"),
            ("proc", 0, "进入第 15 步", ""),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "否"),
            (1, 3, "是"),
            (3, 4, ""),
            (4, 5, ""),
            (5, 6, "否"),
            (5, 7, "是"),
            (2, 8, ""),
            (6, 8, ""),
            (7, 8, ""),
        ],
    },
    15: {
        "nodes": [
            ("proc", 0, "结论 + bbox + 原始响应", ""),
            ("dec", 0, "有框且裁剪 ≥8px？", ""),
            ("proc", 1, "按框裁图（外扩 12%）存 crops/", "act"),
            ("proc", -1, "退化为整图存证", "act"),
            ("end", 0, "整帧 bbox 仲裁后写 events + llm_usage", "ok"),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "是"),
            (1, 3, "否"),
            (2, 4, ""),
            (3, 4, ""),
        ],
    },
    16: {
        "exit": [2, 3, 4],
        "notes": [(2, "500 → 平台显示「未识别」→ 重新派拍（回到第 2 步）")],
        "nodes": [
            ("proc", 0, "最终结论", ""),
            ("dec", 0, "平台通道？", ""),
            ("end", 1, "200 + value 0/1；不可判定 500", "ok"),
            ("end", -1, "对话隐患卡片 + 其余折叠 + 看板 / 导出", "ok"),
            ("end", 0, "疑似结果待人工确认（岗位待落实）", "human"),
        ],
        "edges": [
            (0, 1, ""),
            (1, 2, "是"),
            (1, 3, "否"),
            (2, 4, ""),
            (3, 4, ""),
        ],
    },
}


GRAPHS[6] = {
    'human': [13],
    'exit': [7, 11],
    'nodes': [
        ('proc', 0, '整图预筛：输出 present + confidence', 'act'),
        ('dec', 0, '预筛调用成功？', ''),
        ('proc', -1, '失败回退：全部已启用子项（fail-open）', 'act'),
        ('proc', 1, '排序取前 N 名额；<0.70 强制占名额', 'act'),
        ('dec', 0, '名额用尽仍无对象？', ''),
        ('proc', 1, '兜底：9 项合并 1 次整图粗扫', 'act'),
        ('dec', 1, '粗扫命中？', ''),
        ('end', 1, '输出「无适用对象」+ 记 prescreen_skip', 'bad'),
        ('proc', 0, '逐子项 1 次调用（并发 4，≤9 次）', 'act'),
        ('dec', 0, '该点位配了量程？', ''),
        ('proc', 1, 'OCR 支路：qwen-vl-ocr 只读数', 'act'),
        ('end', 1, '量程表判：超限 / 正常 / 无量程', 'ok'),
        ('dec', 0, '该子项调用失败？', ''),
        ('end', -1, 'degraded 事件 + 强制人工', 'bad'),
        ('end', 0, '进入视觉判定', 'ok'),
    ],
    'edges': [
        (0, 1, ''),
        (1, 2, '否'),
        (1, 3, '是'),
        (2, 8, ''),
        (3, 4, ''),
        (4, 5, '是'),
        (4, 8, '否'),
        (5, 6, ''),
        (6, 8, '是'),
        (6, 7, '否'),
        (8, 9, ''),
        (9, 10, '是'),
        (9, 12, '否'),
        (10, 11, ''),
        (12, 13, '是'),
        (12, 14, '否'),
    ],
}
GRAPHS[11] = {
 'human': [2, 4, 7], 'exit': [6],
 'nodes': [
  ('proc',0,'读取 present / confidence / undecidable',''),
  ('dec',0,'无法判定？',''),
  ('end',-1,'不可判定 + 转人工','human'),
  ('dec',0,'present=false 且置信<0.60？',''),
  ('end',-1,'新增：低置信否定转人工','human'),
  ('dec',0,'present=false？',''),
  ('end',1,'未发现该子项缺陷','ok'),
  ('end',-1,'不判隐患 + 转人工','human'),
  ('dec',0,'confidence ≥0.45？',''),
  ('end',0,'判疑似隐患；<0.75 强制复核；附等级与 SOP','ok'),
 ],
 'edges': [(0,1,''),(1,2,'是'),(1,3,'否'),(3,4,'是'),(3,5,'否'),
           (5,6,'是'),(5,8,'否'),(8,7,'否'),(8,9,'是')]
}


for key, rows in {
    1: [0, 1, 2, 3, 4, 5],
    3: [0, 1, 2, 2, 3, 4, 4, 5],
    6: [0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10, 9, 10, 10],
    8: [0, 1, 2, 3, 4, 5],
    11: [0, 1, 2, 3, 4, 5, 6, 8, 7, 9],
    13: [0, 1, 2, 2, 3, 4, 5, 5, 6],
    15: [0, 1, 2, 2, 3],
    16: [0, 1, 2, 2, 4],
}.items():
    GRAPHS[key]['rows'] = rows



# (标题, 徽标, 状态, 类别, 阶段, 明细行, 底部说明, 分支图 key)
STEPS: list[tuple] = [
    ("入口：两条已实现通道", "v0.4", "done", "接入", None,
     ["平台 /detect_single（同步）· 对话页拖拽上传"],
     "内部 /agent/jobs 尚未实现；机器人接入由项目组负责", 1),
    ("机器人 / 相机采集接入", "", "plan", "接入", "项目组",
     ["ROS2 相机桥 + MQTT + 断网 spool（项目组负责，本模块只给接口）"], "", None),
    ("预处理：质量门禁 + 分档 + ROI", "P0 1/2/3", "done", "预处理", None,
     ["5 项门禁 → 需重拍；细节 1600 / 常规 1280；命中 ROI 则裁剪"],
     "门禁不通过 = 1 条事件，0 次模型调用", 3),
    ("图像增强（CLAHE / 去反光）", "", "plan", "预处理", "P1",
     ["暗光提亮、反光抑制（插在门禁与分档之间）"], "", None),
    ("分块 / 瓦片推理", "", "plan", "预处理", "P2",
     ["超大图 / 极远小目标切块 + 局部→全局坐标还原"], "", None),
    ("判定调度：预筛排序器 + 一次一问", "并发 4", "done", "模型", None,
     ["预筛每类出 confidence，排序分配名额；子项独立 prompt，配了量程才 OCR"],
     "v0.4 改：判无不再终止；低置信强制放行；全空兜底粗扫并留痕", 6),
    ("元素化识别（模型只看不判）", "", "plan", "模型", "P1",
     ["只输出元素与框，判定全部交给规则"], "", None),
    ("视觉判定 + 严格契约", "qwen3-vl-plus", "done", "模型", None,
     ["只回 present / confidence / evidence / bbox；extra=forbid"],
     "不猜、不补全", 8),
    ("SFT / LoRA 精调模型", "", "plan", "模型", "P2",
     ["新增抽图 549 张；需分类复核后构造训练集"], "", None),
    ("一致性聚合（3 票 / 双模型）", "", "plan", "后处理", "P1",
     ["同子项多跑几次投票，用一致率替代置信度"], "", None),
    ("规则裁决（判定权在脚本）", "rules.py", "done", "裁决", None,
     ["新增低置信否定拦截；0.45 / 0.60 / 0.75 阈值"],
     "阈值尚未校准；置信度为模型自评，并非准确率", 11),
    ("区域几何配置", "", "plan", "裁决", "P1",
     ["通道多边形、门前 1.5 m、器材期望位"], "", None),
    ("crop-and-verify 二次确认", "P0 6", "done", "后处理", None,
     ["只对已判隐患 + 有 bbox 触发；换 qwen3.5 复核裁剪块"],
     "实测 +4 s；平台通道不启用", 13),
    ("多帧一致性", "", "plan", "后处理", "P1",
     ["连拍 3~5 帧，≥2 帧出现才判隐患"], "", None),
    ("证据 + 落库", "SQLite + Blob", "done", "存储", None,
     ["新增 bbox 仲裁（IoU ≥0.5）；证据图 + events + usage"],
     "整帧仲裁保留同处最高置信；不同位置仍可多隐患", 15),
    ("输出与人工闭环", "三态", "done", "人工", None,
     ["平台 0/1（不可判定 500）· 内部 events · 前端复核"],
     "新增对话链路展示；复核岗位与实际执行待落实", 16),
    ("负样本 + 阈值校准", "", "plan", "裁决", "P1",
     ["正常示例已收集；待标签复核、误报基线与 ROC 校准"], "", None),
]


def main() -> int:
    for key, graph in GRAPHS.items():
        for idx, node in enumerate(graph['nodes']):
            if node[0] == 'dec':
                labels = [label for src, dst, label in graph['edges'] if src == idx]
                assert sorted(labels) == ['否', '是'], (key, idx, labels)
    gap = 62
    top = 356

    card_h = [144 + 27 * len(s[5]) + (26 if s[6] else 0) for s in STEPS]
    band_h = [measure_band(GRAPHS[s[7]]) if s[7] else 0 for s in STEPS]
    step_h = [card_h[i] + (40 + band_h[i] if band_h[i] else 0) for i in range(len(STEPS))]

    main_bottom = top + sum(h + gap for h in step_h) - gap
    band_top = main_bottom + 70
    height = band_top + 96 + 12 * 48 + 130

    img = Image.new("RGB", (W, height), BG)
    d = ImageDraw.Draw(img)

    d.text((150, 66), "隐患识别 Agent · 业务流程图　v0.4", font=f_sans(58), fill=FG)
    d.text(
        (152, 148),
        "v0.4-dev · 2026-11-21 · 主链 17 步；带 ★ 展开 的步骤在下方画成分支线路（◆ 判断 · 是/否 各走一条支线）",
        font=f_sans(23),
        fill=TIME_FG,
    )
    d.text(
        (152, 188),
        "颜色：绿=正向结果　红=降级/失败　琥珀=转人工　蓝=执行动作；卡片左侧色条表示实现状态",
        font=f_sans(21),
        fill="#A8A69E",
    )
    d.text(
        (152, 296),
        "本版唯一结构改动：06 预筛由「判无即终止」改为「排序分配名额 + 低置信强制放行 + 全空兜底粗扫」，"
        "并订正调用预算口径（10 = 自设护栏，不是系统上限）",
        font=f_sans(20),
        fill="#5DCAA5",
    )

    lx = 152
    for label, color in (
        ("已实现", "#5DCAA5"),
        ("待开发 · P1", PHASE_COLOR["P1"]),
        ("待开发 · P2", PHASE_COLOR["P2"]),
        ("项目组负责", PHASE_COLOR["项目组"]),
    ):
        d.rectangle([lx, 236, lx + 8, 262], fill=color)
        d.text((lx + 16, 240), label, font=f_sans(20), fill="#C9C5B9")
        lx += int(d.textlength(label, font=f_sans(20))) + 56

    lx += 20
    for label in ("重拍 → 02", "→ 人工复核 → 16", "→ 返回平台/前端"):
        d.text((lx, 240), label, font=f_sans(20), fill=HUMAN if "回路" in label else "#B5B1A7")
        lx += int(d.textlength(label, font=f_sans(20))) + 44

    sections = []
    y = top
    card_pos: dict[int, tuple[int, int]] = {}
    all_loops: list[dict[str, list[int]]] = []
    for index, step in enumerate(STEPS, start=1):
        title, badge, status, acc, phase, lines, output, gkey = step
        ch = card_h[index - 1]
        card_pos[index] = (y, ch)
        color = PHASE_COLOR[phase or "P1"] if status == "plan" else ACC[acc]
        fill = PLAN_CARD if status == "plan" else CARD
        left = CX - CARD_W // 2
        right = CX + CARD_W // 2

        d.rounded_rectangle(
            [left, y, right, y + ch],
            radius=14,
            fill=fill,
            outline=color if status == "plan" else CARD_STROKE,
            width=2,
        )
        d.rectangle([left + 2, y + 8, left + 12, y + ch - 8], fill=color)

        nx, ny, r = left - 38, y + 40, 23
        d.ellipse([nx - r, ny - r, nx + r, ny + r], fill=CIRCLE, outline=CIRCLE_STROKE, width=2)
        d.text((nx, ny), str(index), font=f_mono(21), fill=NUM_FG, anchor="mm")

        d.text((left + 32, y + 14), title, font=f_sans(29), fill=FG)
        tags = [
            t
            for t in (
                badge,
                f"待开发 · {phase}" if status == "plan" else "",
                "★ 展开" if gkey else "",
            )
            if t
        ]
        tx = right - 16
        for text in reversed(tags):
            tw = int(d.textlength(text, font=f_sans(17))) + 20
            tc = "#8A8578" if text == "★ 展开" else color
            d.rounded_rectangle([tx - tw, y + 54, tx, y + 80], radius=8, outline=tc, width=1)
            d.text((tx - tw + 10, y + 58), text, font=f_sans(17), fill=tc)
            tx -= tw + 8

        ty = y + 96
        for line in lines:
            draw_rich(d, left + 32, ty, line, 19, MONO_FG)
            ty += 27
        if output:
            d.text((left + 32, y + ch - 27), output, font=f_sans(17), fill=OUT_FG)

        if gkey:
            b_top = y + ch + 40
            b_bottom, exit_y, loops = draw_band(d, b_top, GRAPHS[gkey], title)
            sections.append((index, card_pos[index][0] - 16, b_bottom + 16))
            all_loops.append(loops)
            arrow(d, [(CX, y + ch + 4), (CX, b_top + 22)], color=LINE)
            if index < len(STEPS):
                arrow(d, [(CX, exit_y + 4), (CX, b_bottom + gap - 6)], color=LINE)
            y = b_bottom + gap
        else:
            if index < len(STEPS):
                arrow(d, [(CX, y + ch + 6), (CX, y + ch + gap - 6)], color=LINE)
            y += ch + gap

    # —— 两条纵向回路：重拍（左） / 转人工（右） ——
    retake_ys = [cy for loops in all_loops for cy in loops["retake"]]
    human_ys = [cy for loops in all_loops for cy in loops["human"]]

    if retake_ys:
        tgt_y = card_pos[2][0] + card_pos[2][1] // 2
        d.line([(GUT_L, min(retake_ys)), (GUT_L, max(retake_ys))], fill=HUMAN, width=3)
        d.line([(GUT_L, tgt_y), (GUT_L, min(retake_ys))], fill=HUMAN, width=3)
        arrow(
            d,
            [(GUT_L, tgt_y), (CX - CARD_W // 2 - 4, tgt_y)],
            color=HUMAN,
            head=True,
        )
        d.text(
            (GUT_L + 14, tgt_y - 34),
            "重拍回路 → 回到第 2 步重新拍摄",
            font=f_sans(19),
            fill=HUMAN,
        )

    if human_ys:
        tgt_y = card_pos[16][0] + card_pos[16][1] // 2
        d.line([(GUT_R, min(human_ys)), (GUT_R, max(human_ys))], fill=HUMAN, width=3)
        d.line([(GUT_R, tgt_y), (GUT_R, min(human_ys))], fill=HUMAN, width=3)
        arrow(
            d,
            [(GUT_R, tgt_y), (CX + CARD_W // 2 + 4, tgt_y)],
            color=HUMAN,
            head=True,
        )
        d.text(
            (GUT_R - 300, tgt_y - 34),
            "人工回路 → 转人工复核（第 16 步）",
            font=f_sans(19),
            fill=HUMAN,
        )

    d.line([(150, band_top), (W - 150, band_top)], fill=CARD_STROKE, width=2)
    d.text((150, band_top + 24), "当前状态", font=f_sans(28), fill=FG)
    stats = [
        ('快照', '2026-11-21 · v0.4 依据当前代码与配置；实现不等于现场验收'),
        ('范围', '45 项 / 586 子项；写判据 26 类 / 65 条（draft 56、确认 0）；启用 2 类 / 9 条'),
        ('改动', '06 预筛由硬门改排序器；低置信强制放行；全空兜底粗扫 + 记 prescreen_skip'),
        ('实测', '启用 9 项、100 条正样本命中 57%；预筛环节丢 12%（判无 11 + 错类 1）'),
        ('实测', '范围外 679 条：173 条完全静默；111 条有预测但全部归错类'),
        ('预算', '9 条 = max_calls_per_frame(10) − 预筛 1；提上限即扩项，耗时与成本线性上涨'),
        ('保留', '一帧可多隐患；同大类不同位置不合并；重叠框按 IoU 仲裁'),
        ('数据', '第 3–5 批抽取 549 张训练素材；素材量不等于验证覆盖量'),
        ('对外', '/detect_single 路径与单值协议保留；指定子项、跳过预筛及裁剪复核'),
        ('待接', '/agent/jobs、capabilities、inspect 仍规划；机器人接入待项目组'),
        ('后续', '专家确认判据后扩项；兜底粗扫、预筛回归断言、CLAHE、多帧仍待开发'),
        ('边界', '未见新增现场验收或效果报告；不沿用旧测试数作为本轮验证结论'),
    ]
    sy = band_top + 78
    for label, text in stats:
        d.text((152, sy), label, font=f_sans(22), fill="#A8A69E")
        d.text((300, sy), text, font=f_sans(26), fill="#EDEBE6")
        sy += 48

    d.text(
        (150, height - 78),
        "注：① 预筛损耗 12% 为 1499 帧离线回放统计，非现场抽检；② 57% 为带红圈样本上的命中率，是「带标注确认能力」的上限，不是自主发现率；",
        font=f_sans(19),
        fill="#5C5A54",
    )
    d.text(
        (150, height - 48),
        "③ 正常示例已收集但未建立误报基线，精确率/误报率暂无分母；④ 9 条启用子项的等级与处置在 hazard_rules 中缺键，当前一律强制转人工。",
        font=f_sans(19),
        fill="#5C5A54",
    )

    if not OUT.parent.is_dir():
        OUT.parent.mkdir(parents=True)
    img.save(OUT, optimize=True)
    detail_dir = OUT.parent / '隐患识别流程图-v0.4-分区高清'
    if not detail_dir.is_dir():
        detail_dir.mkdir(parents=True)
    for number, section_top, section_bottom in sections:
        img.crop((120, section_top, W - 120, section_bottom)).save(
            detail_dir / f'{number:02d}-分支流程.png')
    print(f"✓ {OUT}  ({img.size[0]}x{img.size[1]}, {OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
