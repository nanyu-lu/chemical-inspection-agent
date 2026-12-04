"""Draw the current desktop and platform image inspection paths as one vertical PNG."""
from pathlib import Path

from make_inspection_decision_tree import (
    AMBER, BLUE, CENTER, GREEN, LINE, PURPLE, RED, Box, Flow,
)

OUTPUT = Path(__file__).resolve().parents[4] / (
    "项目文档/images/化工巡检-单图运行决策树-含照片索引-2026-12-04.png"
)


def lanes(f):
    columns = [
        ("人", "人员、PPE、作业行为", "如从原图裁头肩，补看安全帽"),
        ("机", "设备、管道、部件", "如沿管道定位法兰，再看螺栓"),
        ("料", "物料、容器、存放", "核对包装、放置及可见异常"),
        ("环", "作业环境、现场设施", "核对通道、护栏和现场防护"),
        ("开放检查", "独立扫描当前范围", "报告可见疑点，也可发现漏掉的大类"),
    ]
    centers = (380, 910, 1440, 1970, 2500)
    track = f.y + 15
    top = track + 42
    f.connect(f.point, (CENTER, track), head=False)
    f.connect((centers[0], track), (centers[-1], track), head=False)
    for x, (title, subject, example) in zip(centers, columns, strict=True):
        f.connect((x, track), (x, top))
        end = f.card(x, top, Box(title, subject, PURPLE if title == "开放检查" else BLUE),
                     465, compact=True, height=141)
        f.connect((x, end), (x, end + 36))
        f.card(x, end + 36, Box("检查重点", example), 465, compact=True, height=152)
    bottom = top + 329
    join = bottom + 38
    for x in centers:
        f.connect((x, bottom), (x, join), head=False)
    f.connect((centers[0], join), (centers[-1], join), head=False)
    f.point = (CENTER, join)
    f.y = join + 54


def side_samples(f, target, y):
    x = 582
    width = 760
    cards = [
        Box("本机样本索引｜七批 1,635 条",
            "Worker 每帧读取 inspection-samples.json。原图路径已修复；1,420 条优先用去字图。已核实的专家复核记录也可加入。", PURPLE),
        Box("索引按检查项匹配",
            "保留批次、编号、类型、文字、图片路径、图像签名及核实状态。未能对上编号的历史异常，可成为待核实候选。", PURPLE),
        Box("从同一子项选参考",
            "优先已核实，按图像签名近似度排序；尽量同时选异常和正常示例，最多 3 条案例说明；千问兼容视觉通道最多附 2 张图。", PURPLE),
    ]
    for item in cards:
        end = f.card(x, y, item, width, compact=True)
        if item is not cards[-1]:
            f.connect((x, end), (x, end + 26), color=PURPLE)
        y = end + 26
    exit_port = (x + width // 2, end - 26)
    f.connect(exit_port, (target[0] - 35, exit_port[1]),
              (target[0] - 35, target[1]), target, color=PURPLE, dashed=True)


def render():
    f = Flow(canvas_height=14500)
    f.header("2026.12.04  ·  macOS 0.2.5")
    f.panel("01", "入口与检查范围", "ChatPage.tsx · api/conversation.py · api/app.py · api/detect.py")
    start_y = f.y
    f.step(Box("收到一张图片", "对话选择、粘贴或拖入；任务上传 API；平台固定算法接口。"))
    f.divert("平台固定算法接口？", "是",
             Box("平台独立返回", "校验 type、下载图、预处理与门禁，只查指定子项；按协议返回 0/1 或错误。写审计记录。", PURPLE), side=1)
    scope_y = f.y
    f.split("对话带有关联文字？",
            yes=Box("用文字决定范围", "随图文字或引用上一张图的说明。模型判为整图、指定区域／子项，或需要澄清。"),
            no=Box("整图检查", "纯图片或普通任务上传，直接进入整图。"))
    f.divert("范围明确？", "否",
             Box("保留附件，等待补充", "目标无法定位或检查项不受支持时，询问用户。补充后重新解析。", AMBER),
             side=1, loop_to=(CENTER, scope_y))
    f.step(Box("保存图片并排队", "建立 Task / Frame，记录摘要、时间、指定模型及范围；Worker 领取待处理帧。"))
    f.finish()

    f.panel("02", "样本准备、预处理与质量门禁", "worker.py · sample_library.py · reference_cases.py · imaging.py")
    f.step(Box("准备检查目录与参考索引", "载入 54 大类、651 个配置子项及样本候选。定向检查过滤指定子项；指定区域先从图中截取，结果坐标再回映。", PURPLE))
    fixed = f.divert("整图精确命中配套样例？", "是",
                     Box("保存该照片的配套结论", "按文件或像素摘要命中专用配置，直接沿用配套文字，进入保存。", GREEN), side=1)
    f.step(Box("预处理与质量报告", "保留识别范围内的原分辨率图，生成工作图；检查尺寸、清晰度、亮度、对比度。"))
    quality = f.divert("质量门禁已启用且未通过？", "是",
                       Box("保存失败原因并请补拍", "本帧不调用巡检模型。用户重传图片时从入口重新开始。", RED))
    f.finish()

    f.panel("03", "五路并行识别与目录覆盖", "catalog.py · pipeline.py · _catalog_scan / _catalog_select / _open_inspection")
    f.step(Box("同时启动五路", "前四路定位对应对象、匹配大类；开放检查同时启动。定向范围约束本次五路检查。"))
    lanes(f)
    f.split("发现可关联的正式大类？",
            yes=Box("进入该大类的子项清单", "按批逐项筛查，每批最多 12 个，记录异常、未见异常、不适用或证据不足。"),
            no=Box("在对应维度内独立补查", "未见对象、未匹配大类或未匹配小项时，模型继续按画面可见事实寻找疑点。", AMBER))
    f.step(Box("原图局部补查与开放结果回流",
               "有人、管线、重点区域或小目标线索时裁局部，必要时用重叠切片；坐标映回整图。开放／局部发现未审的大类，补做该类子项筛查。"))
    f.split("有匹配小项及可见证据？",
            yes=Box("保留清单子项与证据", "记录正式编号、具体可见现象及定位。"),
            no=Box("标记实际来源和覆盖状态", "区分大类内无小项、维度内无大类、目录外、目录未查完和证据不足；无可见疑点时记录完成状态。", AMBER))
    f.finish()

    f.panel("04", "按小项细查、读表及局部复核", "sample_library.py · pipeline.py · run_one / check_meter · meter.py · verify.py")
    _, right, bottom, _ = f.question("需要调用模型细查子项？")
    right_x = 2270
    reuse_y = bottom[1] + 26
    f.connect(right, (right_x, right[1]), (right_x, reuse_y))
    f.branch((right[0] + right_x) // 2, right[1], "否")
    reuse_end = f.card(right_x, reuse_y, Box("复用清单首判",
                       "已取得可用初判且无进一步核验条件，沿用该项结果。", GREEN), 730)
    f.branch(CENTER + 45, bottom[1] + 28, "是")
    f.point = bottom
    f.y = bottom[1] + 64
    sample_y = f.y
    target_y = f.y + 80
    f.step(Box("模型细查当前子项",
               "缺首判，或需借助样例核对疑点。待检照片始终在第一张，只对待检图作结论。去字图不可读时，案例文字仍可随请求发送。"), width=780)
    side_samples(f, (CENTER - 390, target_y + 20), sample_y)
    merge_y = max(f.y, sample_y + 620, reuse_end + 42)
    f.connect(f.point, (CENTER, merge_y), head=False)
    f.connect((right_x, reuse_end), (right_x, merge_y), (CENTER, merge_y), head=False)
    f.point = (CENTER, merge_y)
    f.y = merge_y + 50
    f.split("命中配置读表的小项且可用 OCR？",
            yes=Box("从原图截表盘，OCR 读数", "对照小项量程；例如压力表小项用可见刻度区间的 1/3 到 2/3。表盘定位或读数不清则待核实。"),
            no=Box("按普通视觉判定", "未配置读表时不调用 OCR；按本小项判据和可见证据判断。"))
    f.split("疑点需要裁剪复核？",
            yes=Box("定位后裁局部给复核模型", "启用复核且小项允许时执行。复核冲突、无法定位或复核不可用，保留疑点并记待核实。"),
            no=Box("沿用已有查验结论", "跳过无需复核的小项与无疑点结果。"))
    f.finish()

    f.panel("05", "五路汇总、排序、保存与展示", "pipeline.py · arbitrate_outcomes · service.py · worker.py · api/app.py")
    f.step(Box("汇总各路覆盖与证据", "同一位置同一问题去重，清单编号优先；失败、未覆盖或证据不足单独记录。检查完成且未见异常时，给出可见范围内的正常结论。"))
    f.step(Box("排序并保存记录", "严重疑点优先，其次是画面重点、安全设施，再按置信度和稳定顺序排。保存帧、事件、证据、用量与管理员诊断。"))
    save_y = f.point[1] - 60
    f.split("管理员诊断已解锁？",
            no=Box("普通用户｜证据图和一句结论", "单图最多展示 5 条符合证据要求的疑点。用自然语言概括可见问题，避免照搬清单标题。", GREEN),
            yes=Box("管理员｜完整记录与待复核信息", "按五路查看大项、小项、提示词与模型输出、OCR 读数、裁剪复核及覆盖状态。", PURPLE),
            join=False)
    f.finish(stop=True)
    for origin, rail, color in ((fixed, 2804, GREEN), (quality, 76, RED)):
        x = CENTER + (505 if rail > CENTER else -505)
        enter_y = save_y + (20 if rail > CENTER else 0)
        f.connect(origin, (rail, origin[1]), (rail, enter_y), (x, enter_y), color=color)
    f.connect((quality[0], quality[1] + 31), (120, quality[1] + 31), (120, start_y + 50),
              (CENTER - 505, start_y + 50), color=AMBER, dashed=True)
    f.label(132, start_y + 63, "补拍重传", 24, AMBER)
    f.label(120, f.y + 8, "七批样本用于识别时对照与离线评测。标准条款与专家确认按实际资料维护。", 30)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    f.image.crop((0, 0, f.image.width, f.y + 84)).save(OUTPUT, optimize=True)
    print(OUTPUT)


if __name__ == "__main__":
    render()
