# 化工巡检 · 隐患识别 Agent（MVP）

> 场景：化工巡检 —— **甲类危化品仓库 库位合规校验**
> 一期目标：完成隐患识别智能体 MVP，可提交化工专家审查
> 运行形态：**框架本地运行 + 模型走千炼（MaaS，OpenAI 兼容接口）**

## 当前进度

| 阶段 | 状态 |
|---|---|
| D1 工程骨架 / 契约 / 千炼探针 | ✅ 完成（`docs/03-评测与数据/千炼探针报告.md`） |
| D2 隐患标准表 / 规则表 / 建表 | 🟡 骨架已建，判据与条款待专家确认 |
| D3 数据集 | 🟢 **已有 377 张 / 5 类真实图**；缺"无隐患正常图" |
| D4 后端骨架（API + 任务队列） | ✅ 完成 |
| D5 判定流水线（预处理→VL→规则→证据裁剪） | ✅ 完成 |
| D6 测试与降级 | ✅ 28 项单测 + 11 项冒烟 |
| D7 评估脚本 | ✅ 初版（`scripts/eval/eval_maas.py`） |
| D8 前端（上传/任务/看板/统计） | ✅ 完成（React+Vite+TS+AntD） |
| D9 复核/导出/统计 | ✅ 前后端打通 |
| D10 调优 + 专家评审包 | 未开始（待判定标准原文） |

### 首轮真实数据基线（25 张，2026-11-06）

| 类别 | 检出率 | 说明 |
|---|---|---|
| HZ-06 应急出口堵塞 | **5/5 100%** | 最好，可作首个演示类别 |
| HZ-05 消防器材遮挡 | 4/5 80% | 较好 |
| HZ-01 未佩戴安全帽 | 2/5 40% | **短板**，需 YOLO 裁剪放大后复判 |
| HZ-04 消防通道堵塞 | 2/5 40% | "部分占用"判不出 + 跨类误报 |
| HZ-02 人员超员聚集 | 未纳入 | `in_mvp=false`，未进提示词 |

平均时延 9.1s、输入 1392 tokens。完整报告见 `docs/03-评测与数据/测试报告.md`。


### D1 实测结论（2026-11-06）

| 项 | 结果 |
|---|---|
| 鉴权 | ✅ 183 个模型，视觉相关 17 个 |
| base64 内联图片 | ✅ 支持 |
| `response_format=json_object` | ✅ 支持 |
| 视觉时延 / token | 4.1~5.6 s；prompt ≈ 990，completion ≈ 220 |
| OCR 读表 | ✅ 814~929 ms，准确读出 `0.85 MPa` |

探针暴露并已修正 3 个缺陷（详见 `config/models.yaml` 的 `known_issues`）：
**示例值被照抄**、**bbox 是 0~1000 相对坐标**、**置信度普遍过高**。


## 快速开始

```bash
# 1. 依赖（uv 由 pip 安装；Python 3.11 已用 uv 托管，见 .python-version）
uv sync --dev

# 2. 配置密钥（真实 key 只写 .env，切勿提交）
cp .env.example .env && open .env   # 填 MAAS_API_KEY

# 3. 一键启动（后端 + 前端）
./scripts/dev/dev_all.sh
#    前端 http://127.0.0.1:5173     后端 http://127.0.0.1:8000/docs
#    只起后端：./scripts/dev/dev.sh

# 4. 另开一个终端：冒烟测试（建任务→上传→判定→证据→复核→统计→导出）
uv run python scripts/eval/smoke_api.py --base http://127.0.0.1:8000 \
  --image 'assets/业主文档/化工巡检项目文档/yolo调研/模型训练资料/模型训练图片/05_应急出口堵塞/05_0001.jpg'

# 5. 其他
uv run pytest                        # 28 项单测（契约/规则/流水线/端到端）
uv run python scripts/eval/probe_maas.py  # 千炼接口探针
uv run python scripts/eval/eval_maas.py --per-class 5   # 真实图小样本评估
```

### 前端页面（React 18 + Vite + TS + AntD 5）

| 页面 | 路径 | 功能 |
|---|---|---|
| 上传巡检 | `/upload` | 选点位 → 拖拽多图 → 提交识别（显示点位应有设施与本次检查项） |
| 巡检任务 | `/tasks` | 任务列表 + 进度条，5 秒自动刷新 |
| 任务详情 | `/tasks/:id` | 逐帧结果卡片、证据图、去复核跳转 |
| 隐患看板 | `/board` | 筛选（点位/类别/状态）+ 证据缩略图 + 确认/驳回（驳回必选原因）+ 详情抽屉 + 导出 CSV |
| 统计 | `/stats` | 帧数/隐患/待复核/降级/时延/Token + 按类别与点位分布 |


### 接口一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 运行模式、模型、是否 Mock |
| GET | `/api/v1/config` | 隐患类别、点位、阈值（前端下拉用） |
| POST | `/api/v1/tasks` | 建巡检任务（`point_id` 必填） |
| POST | `/api/v1/tasks/{id}/frames` | 上传图片（multipart，多文件，sha256 去重） |
| GET | `/api/v1/tasks/{id}` | 任务进度 + 每帧事件 |
| GET | `/api/v1/events` | 隐患列表（点位/类别/状态筛选） |
| GET | `/api/v1/events/{id}` | 事件详情 + 复核历史 |
| POST | `/api/v1/events/{id}/review` | 确认/驳回（驳回必带 `reason_code`） |
| GET | `/api/v1/stats` | 类别分布、待复核数、token 与平均时延 |
| GET | `/api/v1/export/events.csv` | 导出隐患台账 CSV（UTF-8 BOM，Excel 直开） |
| GET | `/files/...` | 证据图/原图静态访问 |

### 45 项试点（CI-06 法兰 / CI-11 防爆电气）

- 开关：`CHECK_ITEMS_PILOT=true|false`（见 `.env.example`）
- 配置：`config/pilot_check_items.yaml`、`config/baseline_criteria.yaml`
- 一帧最多 9 个子项调用，每个子项独立一条事件；`/api/v1/tasks/{id}` 的 frame 新增 `events` 数组
- 事件新增 `check_item_code` / `sub_item_code` / `check_item_name` / `detection_mode`
- 详细说明：`docs/04-对接与交付/试点接入-45项-CI06-CI11.md`
- 当前只接入 2/45 项；其余 43 项仍 `enabled: false`


## 目录结构

协作约定见 [CONTRIBUTING.md](CONTRIBUTING.md)，自动化协作指引见 [AGENTS.md](AGENTS.md)。产品代码按 Python 与前端工具链分布在 `src/chem_inspect/` 和 `web/`。部署与发布入口在 `packaging/`、`scripts/release/` 和根目录启动脚本。完整文档索引见 [docs/README.md](docs/README.md)。

```
config/
  models.yaml            千炼模型与接口事实（探测结果回填）
  hazard_taxonomy.yaml   隐患类别 + 判定标准 + 视觉可判性（MVP 范围依据）
  hazard_rules.yaml      阈值 / 等级映射 / 处置建议 / 去重
  points.yaml            点位（库位）清单与应有设施 —— prompt 上下文来源
src/chem_inspect/           后端源码
  contracts/models.py    跨阶段不变量：InspectionFrame / HazardEvent / ReviewAction
  settings.py            配置（.env）
  llm/                   Port + 千炼适配(Qianfan/Maas) + Mock
  prompt.py              提示词从 taxonomy 生成（改 YAML 即生效）
  rules.py               阈值三分支、等级/条款映射
  imaging.py             EXIF / 压缩 / 证据裁剪
  storage.py             本地 BlobStore（后期可换 MinIO）
  pipeline.py            单帧判定：预筛 → 逐子项 → 复核 → 仲裁
  worker.py              DB 任务表 worker
  service.py             持久化 / 去重 / 统计 / 导出
  db.py                  tasks / frames / events / reviews / llm_usage
  api/app.py             REST 接口 + 静态文件

web/                       前端源码（React 18 + Vite + TS + AntD 5）
  src/pages/             对话式主界面 ChatPage + 任务/看板/统计

config/                    判定配置：检查项、判据、分类、阈值、模型
tests/                     单元 / 契约 / 端到端
packaging/                 PyInstaller spec、DMG、Inno Setup

docs/                      【用途】我方产出的文档
  01-方案与架构/           技术方案、流程图、单图线路图
  02-进度与计划/           开发进度、后续方向、会话续接、执行记录
  03-评测与数据/           测试报告、探针报告、基线、覆盖表、对照实验
  04-对接与交付/           融合接口、玄创对接、试点接入
  05-历史归档/             MVP 计划、AI 操作流程、旧操作手册
  06-外部资料/             【来源】业主/第三方给的协议、正文、截图
  images/                  文档用图（各流程图 png）

scripts/                   【用途】一次性脚本，按用途分目录
  data/                    采集 / 清洗 / 建数据集 / 目录与覆盖表
  eval/                    探针 / 基线 / 评测 / 冒烟
  diagram/                 流程图生成
  release/                 发行打包、自检、校验和
  dev/                     本地开发启动、初始化

assets/                    【来源】外部提供或试拍素材
  业主文档/                业主给的资料（体积大，不入库）
    化工巡检项目文档/      飞书云文档导出快照（45 项清单、yolo 调研、架构…）
    训练素材/             第 1~5 批训练素材（2 个照片 zip + 3 份 docx）
    技术协议与指标/        技术协议、量化指标与巡检位置表（验收口径）
  样本图-旧4类/            旧 HZ-01~06 试拍图，演示与基线用

deliverables/              【用途】对外交付产物（按日期）
  2026-11-08-45项数据/     45 项数据交付包 + 同名 zip

secrets/                   API Key 等明文凭据（永不入库）

data/  logs/               运行时数据与日志（不入库）
install.* start.* stop.* healthcheck.sh   发行入口脚本（release 包根目录需要）
```


## 网关切换：千炼 ｜ opencode-go

两个网关都是 OpenAI 兼容接口，切一行 `LLM_PROVIDER` 即可，代码不用改。

```bash
# .env
LLM_PROVIDER=opencode              # maas（默认，千炼）| opencode（opencode-go 订阅）

# opencode-go（注意 base 必须带 /zen/go/v1）
OPENCODE_API_KEY=oc_sk_xxx
OPENCODE_BASE_URL=https://opencode.ai/zen/go/v1
OPENCODE_VISION_MODEL=qwen3.8-flash
OPENCODE_VERIFY_MODEL=qwen3.8-max
OPENCODE_OCR_MODEL=qwen3.8-flash
```

两条 opencode 专属注意点（已在客户端内置，不必手工加）：

- 必须带 `User-Agent: opencode/0.15.0`，否则 Cloudflare 返回 `403 error code: 1010`；
- 必须带 `x-opencode-session`，否则网关返回 `400 MissingSessionID`。

`config/pilot_check_items.yaml` 与判据不变，换的只是底层模型。

## 打包交付（Mac + Windows 同一个包）

```bash
./scripts/release/build_release.sh          # 版本号取自 pyproject.toml
./scripts/release/build_release.sh 0.1.1    # 或指定版本
```

产物：`dist/chem-inspect-v<版本>-mvp.tar.gz`（macOS，保留可执行位）、`.zip`（Windows 资源管理器直接解压）、`SHA256SUMS`

构建脚本会自动完成：前端预构建 → 白名单拷贝（**不含 `.env`/`data/`/`node_modules`**）→ 自检（文件齐全、无演示库、无明文 Key）→ 双格式压缩 → 校验和。

交付包根目录提供 `交付说明.md`，源文件见 [交付说明](docs/04-对接与交付/交付说明.md)；脚本层统一由 `tools/manage.py` 驱动，Mac 用 `*.sh/.bat`，Windows 用 `*.bat/*.ps1`。

> 运行期**不需要 Node**（前端已构建并由后端托管），也**不需要 nginx**（单端口 8000）。
> 目标机没有 Python 3.11+ 时，安装脚本会用 uv 自动拉一个（需联网）。

## 桌面版打包（DMG / EXE，评委双击即用）

**macOS：一条命令，本地只留一份**

```bash
bash packaging/install_app.sh          # 版本号取自 pyproject.toml
bash packaging/install_app.sh 0.2.1    # 或指定版本
```

脚本做四件事，跑完仓库里**不残留 build/ dist/**：

| 步骤 | 动作 |
|---|---|
| 1 | `pyinstaller packaging/chem.spec` → `build/dist/化工巡检.app`（临时） |
| 2 | `packaging/make_dmg.sh` → `~/Applications/化工巡检-v<版本>-<arch>.dmg` |
| 3 | 退掉老进程 → `mv` 覆盖 `~/Applications/化工巡检.app`（**mv 不 cp**，避免两份） |
| 4 | `rm -rf build dist` |

最终固定只有两份产物，都在 `~/Applications`：

```text
~/Applications/化工巡检.app                     ← 唯一可运行副本
~/Applications/化工巡检-v0.2.0-arm64.dmg         ← 唯一安装包
```

> 约定：不在桌面/文稿放第二份 App 或 dmg，也不长期保留 `build/`、`dist/`。
> 需要单独打 dmg 时可只跑 `bash packaging/make_dmg.sh`（前置：`build/dist/化工巡检.app` 已存在）。

**Windows 安装包（必须在 Windows 上）**

```bash
uv run pyinstaller packaging/chem.spec --noconfirm --distpath build\dist --workpath build\work
choco install innosetup -y
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\setup.iss   # → 化工巡检-Setup-<版本>.exe
```

**CI**：`.github/workflows/desktop.yml` —— 只在打 tag 时触发，三平台并行（macOS arm64 / macOS x86_64 / Windows），每个平台都会先跑一次「冻结包启动自检」再出包，最后汇总到 GitHub Release。

| 关键设计 | 说明 |
|---|---|
| 数据与资源分离 | 打包后数据写 `~/Library/Application Support/ChemInspect`（Win: `%APPDATA%\ChemInspect`），bundle 内只读，见 `src/chem_inspect/paths.py` |
| 同进程跑服务 | `tools/launcher.py` 用 `uvicorn.Server` + 后台线程，关窗口即结束，无孤儿进程 |
| Key 不外带 | 首次启动弹窗输入，存用户目录 `config.json`（600），**不打进二进制、不进 git** |
| 签名现状 | 未购买证书：mac 仅 ad-hoc 签名，Windows 无签名 → 首次打开需"右键打开 / 仍要运行"，见 `packaging/首次打开说明.txt` |

## 三条硬约定（改动需走评审）

1. **契约冻结**：`contracts/models.py` 只允许向后兼容地新增可选字段；`schema_version` 同步递增。
2. **等级与条款不由模型决定**：`level`、`sop_ref` 只能来自 `config/hazard_rules.yaml` 与 `config/hazard_taxonomy.yaml`。
3. **无证据不入库**：`verdict.evidence_crop_uri` 为空的事件不得进入看板，只能转人工。

## 安全提示

- `secrets/*.csv` 内含**明文 API Key**，已加入 `.gitignore`；建议在使用后**重置该 Key**（控制台重新生成）。
- 现场图片出公网前请确认企业数据安全要求；MVP 支持「只上传裁剪区域」的配置项（后续实现）。

## 待补材料（阻塞项）

| # | 材料 | 用途 | 负责 |
|---|---|---|---|
| 1 | 6 类隐患的**判定标准原文 + 条款号** | 填 `hazard_taxonomy.yaml` / prompt 判据 | 陈存银 |
| 2 | **点位/库位清单 + 应有设施** | 填 `points.yaml`，是"遮挡/堵塞"类可判的前提 | 陈存银 |
| 3 | **现场样图 3 张**（探针）+ 150~300 张（评估） | 效果验证 | 陈存银 |
| 4 | 隐患台账 / 隐患单样表 | CSV 导出字段对齐 | 项目组 |
| 5 | 表计量程与正常范围 | 读表模块判超限 | 陈存银 |

## 在界面中替换 API 和模型

左侧「设置」可填写 OpenAI 兼容 API 基础地址、API Key、默认巡检模型、OCR 模型和复核模型，并可关闭裁剪复核。密钥留空会保留已保存值。保存后新启动的处理使用新连接，配置保存在数据目录的 `api-settings.json`（仅本机用户可读），重启后继续生效；界面配置优先于环境变量。

「测试 API 连接」使用表单中的配置发送一张内置色块图，验证默认巡检模型能否接收图片并返回回复；测试不保存配置，不上传巡检照片，也不验证 OCR、复核模型或完整业务效果。

对话输入框右下方可直接输入或选择模型名称。提交图片时会固定这次的模型，写入帧记录；切换输入框的模型不改变已提交帧。运行中的识别持有独立连接快照，不会在半途混用新配置。

### 管理员诊断

普通用户可在对话巡检和巡检任务中查看巡检状态及最终结论。部署人员可在运行后端的操作系统账号下，用项目虚拟环境执行 `python -m chem_inspect.api.diagnostics`，为实际运行的数据目录设置诊断密码。密码以哈希形式保存在该数据目录的 `diagnostics-password` 中。重启应用后，在「设置 → 管理员诊断」解锁，即可在每帧结果旁自动查看完整记录，运行时逐条更新。每次解锁有效期为 30 分钟，也可以在设置中主动锁定。数据目录及服务端文件的访问由部署主机的操作系统权限控制。

本机桌面版可在「设置 → 管理员诊断 → 设置管理员密码」首次配置，即时生效。请由部署人员在交付前完成初始化。macOS 桌面版也可用 `CHEM_INSPECT_HOME="$HOME/Library/Application Support/ChemInspect" .venv/bin/python -m chem_inspect.api.diagnostics` 配置。

### 全目录巡检与参考样本

对话整图巡检和内部图片任务通过完整目录召回相关大项及候选子项。模型提取当前图像中的文字，后加图注可遮挡，现场文字保留。候选子项分别核查，并在同一检查范围内补充开放识别。目录和历史样本用于辅助识别，结论以当前待检图的可见证据为准。平台指定子项接口继续使用原有同步协议。

批量导入时，运行 `python -m chem_inspect.sample_library <批次目录>`。目录可按「第一批」「第二批」等组织，支持现有 `index.csv`、`labels.csv`、`mask_report.csv` 和 `sample_ocr.json`。索引保存在运行数据目录，引用原样本路径。macOS 桌面版导入时使用 `CHEM_INSPECT_HOME="$HOME/Library/Application Support/ChemInspect"`。更新样本后重新生成索引即可供新任务使用。专家在看板确认的问题和明确驳回为误报的案例也会进入后续检索。
