# Orchpact

Orchpact 是可自托管的声明式工作流运行时。作者用 `.orchflow` 连接有类型的输入和输出，声明允许的影响、等待和验收条件。Python 核心编译并执行 `CALL`、`MATCH`、`AWAIT`、`ACCEPT` 和 `RETURN`，用 PostgreSQL 保存发布版本、执行进度、候选与回执。模型调用、规则校验、站内任务渠道和文档生成分别通过工作空间的插件绑定接入。

## 安装并验证核心

准备 Python 3.11 或更高版本和 uv，在仓库根目录执行：

```sh
uv sync --frozen
uv run --frozen python -m orchpact compile tests/fixtures/report-assistant/report-assistant.orchflow
```

编译输出包含输入分区、允许的影响、必需资源和指令表。编译阶段可离线运行，无需数据库、模型或浏览器。启动共享宿主时，给 `ORCHPACT_DATABASE_URL` 配置专用 PostgreSQL 数据库，运行 `python -m orchpact host init`。用 `python -m orchpact serve --help` 查看工作空间及作者、读者 HTTPS 入口参数。省略 `--definition` 时从空白应用清单开始。配置登录及授权后，可以通过 CLI/API 管理和运行工作流；需要浏览器时安装独立的 [前端组件](frontend/README.md)。

## 安装能力并明确授权

每个插件目录都是可独立构建的 Python 发行包。用 `uv build --wheel plugins/field-rules --out-dir artifacts/wheels` 构建某个包，再用宿主的 `python -m orchpact plugins install <wheel路径>` 安装。用 `python -m orchpact plugins list` 核对宿主发现的入口。需要时给工作空间绑定别名，例如：

```sh
uv run --no-sync python -m orchpact plugins bind nonempty-text --workspace team --as check
```

同一安装可以服务多个工作空间。接入密钥、模型连接修订及 DOCX 模板属于安装配置，画布连线传递本次业务数据。将安装配置保存为私有 JSON 后，可用 `--config 文件名` 绑定。确认发布某次试运行时，保存指令、演示时的绑定修订及页面呈现定义。只在其他输入分区用到、且此次未固定的绑定，需要重新试运行并发布相应版本。撤销工作空间授权后，后续执行无法借旧快照继续调用该插件。

| 发行目录 | 报告助手工作空间别名 | 配置和端口 |
| --- | --- | --- |
| [text-model](plugins/text-model) | `writer → text-model` | 保存模型地址、标识和可选凭据，绑定时以 `connection` 引用工作空间的模型修订。节点提供提示词、材料和结果记录类型。 |
| [field-rules](plugins/field-rules) | `check → nonempty-text` | 可设置问题字段名 `field`。运行时接收待检查的值，返回 `verdict` 和逐字段的 `issues`。 |
| [local-inbox](plugins/local-inbox) | `inbox → local-inbox` | 启用站内渠道。等待节点决定接收人、可用动作和候选。核心按登录身份核对回传事件，并在同一事务内消费。 |
| [word-export](plugins/word-export) | `word → word-template` | 绑定的 `template` 文件包含 `{{title}}` 和 `{{body}}` 槽位。运行时只传标题和正文，返回已填充的 DOCX。 |

`.orchflow` 子流程也可作为版本化库导入。宿主在编译前解析公开入口和依赖，运行时执行固定下来的子流程。跨工作空间导入时在目标空间选择本地能力绑定。[插件契约与工作流库示例](plugins/README.md)

新应用按执行回执恢复外部调用。供应商结果未知时，保留原调用号等待核实。历史上启用了额度限制的部署可选装 [legacy-metering](compat/legacy-metering) 维护既有限额；全新部署的四插件报告流程无需配置额度。

## 本地验收应用

[四插件报告助手](tests/fixtures/report-assistant/report-assistant.orchflow)是首个显式导入的参考应用。材料不足时先补件，出稿后可以修订；选择 Word 时先渲染，再对预览过的文件确认交付。下列命令用合成材料、回环模型服务和一次性 PostgreSQL 实例跑三批报告：

```sh
ORCHPACT_REQUIRE_POSTGRES=1 uv run --frozen python -m unittest discover -s tests -p test_four_plugin_report.py -v
```

[原报告流程](tests/fixtures/workflows/report-assistant)、[会议行动项](tests/fixtures/workflows/meeting-actions)、[DOC-08 独立审核](tests/fixtures/workflows/doc08-review)和[绘本讲解视频](tests/fixtures/workflows/picturebook-video)保存在本地回归材料中。绘本用例覆盖 PDF、按序截图、分镜修正、语音与视频合成。宿主安装包只包含运行所需的 Python 模块。

更多开发和部署说明见[贡献指南](CONTRIBUTING.md)、[官方文档](https://orchpact.github.io/docs/)及[安全报告渠道](SECURITY.md)。
