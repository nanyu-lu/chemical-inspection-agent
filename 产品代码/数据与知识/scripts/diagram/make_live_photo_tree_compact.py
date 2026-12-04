"""Draw a compact single-photo flow and its proposed earlier item checks."""
import argparse
from pathlib import Path

from make_inspection_decision_tree import AMBER, BLUE, CENTER, GREEN, PURPLE, RED, Box, Flow

OUTPUT = Path(__file__).resolve().parents[4] / (
    "项目文档/images/化工巡检-单图运行决策树-简版-2026-12-04.png"
)
PROPOSED_OUTPUT = OUTPUT.with_name("化工巡检-单图决策树-三级递进方案-2026-12-04.png")


def five_lanes(flow):
    centers = (380, 910, 1440, 1970, 2500)
    titles = ("人 · 人员作业", "机 · 设备管线", "料 · 物料容器", "环 · 环境设施", "开放检查")
    top = flow.y + 60
    track = top - 32
    flow.connect(flow.point, (CENTER, track), head=False)
    flow.connect((centers[0], track), (centers[-1], track), head=False)
    for x, title in zip(centers, titles, strict=True):
        flow.connect((x, track), (x, top))
        end = flow.card(x, top, Box(title, color=PURPLE if x == centers[-1] else BLUE),
                        460, compact=True)
        flow.connect((x, end), (x, end + 32), head=False)
    bottom = end + 32
    flow.connect((centers[0], bottom), (centers[-1], bottom), head=False)
    flow.point = (CENTER, bottom)
    flow.y = bottom + 52


def early_item_checks(flow):
    request_y = flow.y
    flow.step(Box("第三轮 · 只发命中大项下的小项",
                  "逐项附上判据、案例、是否读表及量程、是否裁切及部位"))
    sample_end = flow.card(565, request_y, Box(
        "七批照片索引", "按大项＋小项编号取对应案例", PURPLE,
    ), 680, compact=True)
    sample_y = (request_y + sample_end) // 2
    flow.connect((905, sample_y), (CENTER - 505, sample_y), color=PURPLE, dashed=True)
    flow.step(Box("按小项要求查验并返回结果",
                  "需要时 OCR 对量程、裁局部；保留结论及证据"))
    flow.split("命中清单小项？",
               yes=Box("保留小项编号、结论和证据", color=GREEN),
               no=Box("在该大项内由模型补查", "记录其他可见疑点；证据不足标待核实", AMBER))


def render(*, proposed=False):
    flow = Flow(canvas_height=10000)
    flow.label(110, 84, "化工巡检 · 单图决策树", 76)
    label = "人机料环 → 54 大项 → 子项与案例  /  方案图 · 2026.12.04" if proposed else "macOS 0.2.5  /  2026.12.04"
    flow.label(112, 188, label, 36, BLUE)
    flow.y = 286

    flow.panel("01", "接图与确定范围", "对话上传／任务接口／平台接口")
    start_y = flow.y
    flow.step(Box("收到一张照片"))
    flow.divert("来自玄创平台的指定子项请求？", "是",
                Box("只查指定小项", "独立返回 0／1 或错误", PURPLE), side=1)
    scope_y = flow.y
    flow.split("有文字指定范围？",
               yes=Box("按指定区域或小项"),
               no=Box("整图检查"))
    flow.divert("范围明确？", "否", Box("追问用户", "补充后重新确认", AMBER),
                side=1, loop_to=(CENTER, scope_y))
    flow.finish()

    flow.panel("02", "样例与质量门禁", "配套样例直出 · 普通照片先检查质量")
    fixed = flow.divert("精确命中配套样例？", "是",
                        Box("使用配套结论", color=GREEN), side=1)
    flow.step(Box("预处理与质量检查", "纠正方向 · 保留原图 · 生成工作图"))
    quality = flow.divert("质量门禁未通过？", "是",
                          Box("保存原因，请补拍", color=RED))
    flow.finish()

    if proposed:
        flow.panel("03", "逐层命中", "人机料环先找对象，开放路同步补漏")
        flow.step(Box("第一轮 · 待检图＋人机料环四类", "返回看得见的维度、对象和位置"))
    else:
        flow.panel("03", "五路并行检查", "四维找对象和大项，开放路独立补漏")
        flow.step(Box("在已确认的范围内派发五路"))
    five_lanes(flow)
    if proposed:
        flow.step(Box("第二轮 · 发 54 个大项导航", "按已找到的对象匹配大项；可同时命中多个"))
        unmatched_group = flow.divert(
            "对象匹配到正式大项？", "否",
            Box("在本维度内开放补查", "有可见疑点就记录，保留维度，待确认归类", AMBER),
        )
        flow.finish()
        flow.panel("04", "命中大项后，先取证再定小项", "案例和查验要求随该大项的小项清单发送")
        early_item_checks(flow)
    else:
        standard_item_checks(flow)
    flow.finish()

    flow.panel("05", "汇总与输出", "证据覆盖 · 去重 · 排序 · 保存")
    results_y = flow.y + 54
    flow.step(Box("汇总结果并核对覆盖", "合并各路结论；证据不足或未查完标待核实"))
    if proposed:
        rail = 150
        flow.connect(unmatched_group, (rail, unmatched_group[1]), (rail, results_y),
                     (CENTER - 505, results_y), color=AMBER)
    flow.step(Box("排序并保存", "严重疑点 → 画面重点 → 安全设施"))
    save_y = flow.point[1] - 56
    flow.split("管理员诊断已解锁？",
               yes=Box("管理员", "完整过程、证据和待核实记录", PURPLE),
               no=Box("普通用户", "证据图＋一句结论，每图最多 5 条", GREEN),
               join=False)
    flow.finish(stop=True)
    for origin, rail, color, direction in ((fixed, 2804, GREEN, 1), (quality, 76, RED, -1)):
        flow.connect(origin, (rail, origin[1]), (rail, save_y),
                     (CENTER + direction * 505, save_y), color=color)
    flow.connect((quality[0], quality[1] + 22), (120, quality[1] + 22),
                 (120, start_y + 34), (CENTER - 505, start_y + 34), color=AMBER, dashed=True)
    flow.label(132, start_y + 48, "重传", 26, AMBER)
    output = PROPOSED_OUTPUT if proposed else OUTPUT
    flow.image.crop((0, 0, flow.image.width, flow.y + 6)).save(output, optimize=True)
    print(output)


def standard_item_checks(flow):
    _, catalog_entry = flow.split("命中清单大项及小项？",
                                 yes=Box("按子项判定", "保留正式编号与证据", GREEN),
                                 no=Box("模型补查", "在当前层级找可见疑点", AMBER))
    region_y = flow.y + 54
    flow.step(Box("按需裁原图、切片补看", "发现漏掉的大类，回补该类小项"))
    flow.connect((CENTER + 505, region_y), (2690, region_y),
                 (2690, catalog_entry[1]), catalog_entry, color=AMBER, dashed=True)
    flow.finish()

    flow.panel("04", "小项细查与查验", "样本参考 · OCR 读表 · 裁剪复核")
    (yes_x, yes_top), _ = flow.split("需要模型细查？",
                                    yes=Box("细查小项", "按需引用同项案例"),
                                    no=Box("复用首判", color=GREEN))
    # Route the reference arrow directly to the right branch.
    sample_x = CENTER
    sample_width = 690
    sample_y = yes_top
    sample_end = flow.card(sample_x, sample_y,
                           Box("七批照片索引", "1,635 条样本 · 1,420 条优先用去字图", PURPLE),
                           sample_width, compact=True)
    arrow_y = min(sample_y + 53, sample_end)
    flow.connect((sample_x + sample_width // 2, arrow_y), (yes_x - 343, arrow_y),
                 color=PURPLE, dashed=True)
    flow.split("小项配置 OCR 读表？",
               yes=Box("裁表盘、读数、对量程"),
               no=Box("使用视觉判定"))
    flow.split("需要裁剪复核？",
               yes=Box("复核局部，分歧标待核实"),
               no=Box("沿用查验结论"))
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--proposed", action="store_true")
    render(proposed=parser.parse_args().proposed)
