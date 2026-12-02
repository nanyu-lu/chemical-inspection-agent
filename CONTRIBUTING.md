# 参与化工巡检项目

当前以本地 `main` 和 GitHub `origin/main` 为共享主线。需要新建分支时，先与仓库负责人确认用途、名称和基线。

| 内容 | 目录 |
| --- | --- |
| 后端、Agent 编排和接口契约 | `src/chem_inspect/` |
| 前端和 Web 构建 | `web/` |
| 判定配置及规则 | `config/` |
| 回归测试与离线评测 | `tests/`、`scripts/eval/` |
| 桌面打包与交付 | `packaging/`、`scripts/release/`、`docs/04-对接与交付/` |
| 产品、架构和项目记录 | [文档索引](docs/README.md) |

按 [README](README.md) 配置环境。Python 改动运行对应的 `pytest` 测试，Web 改动在 `web/` 下运行 `npm run build`。提交前检查 `git diff --check` 及暂存文件范围。

共享变更包含相关源码、配置模板、锁文件和文档。密钥通过本地环境或配置注入，样本共享按来源授权确认。
