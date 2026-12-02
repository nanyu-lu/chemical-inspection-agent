# 产品代码/数据与知识/scripts/ 脚本索引

一次性/运维脚本，按**用途**分目录。全部用 `uv run python 产品代码/数据与知识/scripts/<目录>/<脚本>.py` 跑（`.sh` 用 `bash`）。
脚本内部用 `ROOT = Path(__file__).resolve().parents[4]` 定位仓库根，移动位置时注意层级。

> 日常运行/部署不用这里的脚本：开发启动看 `产品代码/数据与知识/scripts/dev/`，发行打包看 `部署与发布/release/`，
> 最终用户看仓库根目录的 `install.*` / `start.*`。

## data/ —— 数据集采集、清洗、构建

| 脚本 | 作用 |
|---|---|
| `fetch_web_samples.py` | 从公共图源抓候选图 |
| `fetch_hf_public.py` | 从 HuggingFace 数据集抓图（带许可证台账） |
| `curate_web_samples.py` | 候选图审核表生成 |
| `apply_web_review.py` | 应用人工审核结果 |
| `inspect_raw_datasets.py` | 原始图集清点 |
| `prepare_local_dataset.py` | 第一批数据集整理入库 |
| `prepare_batch2_dataset.py` | 第二批数据集整理入库 |
| `build_v2_test_set.py` | 45 项 v2 测试集（`data/datasets/local/45项/测试图片v2`） |
| `build_check_items.py` | 生成试点检查项 YAML |
| `build_sub_item_catalog.py` | 从业主 45 项清单生成 578 条子项目录 |
| `merge_batch_into_check_items.py` | 批次结果合并进检查项 |
| `report_dataset_coverage.py` | 覆盖表统计 |
| `make_decoy_cues.py` | 诱饵提示词实验数据 |
| `make_red_masked.py` | 去红圈/去标注对照图 |
| `make_web_contact_sheet.py` | 网图九宫格预览 |
| `make_test_images.py` | 抽一批图到 `产品代码/数据与知识/assets/样本图-旧4类/` 供演示拖拽 |
| `extract_docx_images.py` | 从业主 docx 训练文档抽内嵌图，生成 `index.csv` + 缩略图对照表（含归类候选） |

## eval/ —— 探针与评测

| 脚本 | 作用 |
|---|---|
| `probe_maas.py` | 千炼网关探针（模型清单、时延、能力） |
| `eval_maas.py` | 真实图逐类检出率评估 |
| `eval_baseline.py` | 45 项基线评测（子项级） |
| `bench_models.py` | 多模型横向对比（旧 4 类） |
| `bench_t1_elements.py` | T1 元素识别对比 |
| `bench_t3_pipeline.py` | T3 全链路对比 |
| `smoke_api.py` | 接口冒烟（上传→识别→看板） |

## diagram/ —— 流程图生成

| 脚本 | 产物 |
|---|---|
| `make_flow_diagram.py` | `项目文档/images/运行流程图.png` |
| `make_final_diagram.py` | `项目文档/images/最终版流程图.png` |
| `make_agent_final_diagram.py` | `项目文档/images/隐患识别Agent-最终流程图.png` |
| `make_current_flow_diagram.py` | `项目文档/images/当前单图运行流程图.png` |
| `make_progress_diagram.py` | `项目文档/images/进度与未完成-2026-11-15.png`（进度+未完成节点图） |

## release/ —— 发行与自检

| 脚本 | 作用 |
|---|---|
| `build_release.sh` | 打源码发行包（tar.gz + zip + SHA256SUMS） |
| `pack_zip.py` | 单目录打包 |
| `write_sha.py` | 生成校验和 |
| `preflight.py` | 交付前自检（Key 泄露、演示库、文件齐全） |

## dev/ —— 本地开发

| 脚本 | 作用 |
|---|---|
| `dev.sh` | 只起后端（热重载） |
| `dev_all.sh` | 前端 + 后端一起起 |
| `init_db.py` | 初始化数据库 |
