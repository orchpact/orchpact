# 会议行动项提取器

输入会议原文，输出逐行排列的行动清单。登记了负责人的清单直接返回。存在缺项时，用户看到当前稿件，补充负责人后再交给模型修订。修订结果经过同一项规则，仍有缺项就再次等待。提取和修订提示词在 [工作流定义](workflow.json) 的 `prompts` 中。

## 从空白画布搭建

在作者画布的「工作空间应用」中创建空白应用，填写应用名称「会议行动项提取器」、应用标识 `meeting-actions`、输入字段 `transcript` 和输入名称「会议原文」。配置工作空间文本模型后，试运行和读者运行都会使用该配置。

在宿主中安装 [检查行动项负责人](../../plugins/action-owner-check/README.md) 的独立包。新安装环境可在仓库根目录执行：

```sh
uv build --wheel plugins/action-owner-check --out-dir artifacts/wheels
uv run --frozen python -m orchpact plugins install artifacts/wheels/orchpact_action_owner_check-1.0.0-py3-none-any.whl
```

打开「工作空间插件」，将「检查行动项负责人」绑定为 `owners`。依次添加四个节点。

| 画布工具 | 节点标识 | 填写内容 |
| --- | --- | --- |
| 添加文本模型 | `extract` | 输出字段 `items`。业务提示词取工作流的 `prompts.extract`，要求逐条输出「行动内容｜负责人：姓名」，缺失时标「待定」。 |
| 添加规则分支 | `check` | 选择工作空间绑定的 `owners` 插件和模型生成的文本稿件类型。 |
| 添加直接返回 | `result` | 返回接入端口的文本。 |
| 添加人工修订 | `revision` | 修订提示词取 `prompts.revision_edit`。模型读取会议原文、待修订稿和用户补充，保留其他行动项。 |

在画布拖动端口，或在连线面板选择起点、终点与端口。连接如下：

| 输出 | 输入 | 传递内容 |
| --- | --- | --- |
| 应用输入的 `transcript` | `extract.input` | 用户填写的会议原文 |
| `extract.items` | `check.items` | 提取稿里的全部行动项 |
| `check.complete` | `result.value` | 规则通过，返回本轮被检查的文本 |
| `check.missing` | `revision.source` | 保存当前候选稿并等待用户补充 |
| `revision.items` | `check.items` | 复查修订后的新稿 |

点击「编译校验」和「试运行」。例如，先输入「周禾整理回访记录，林青发送行动清单。」再试「周禾整理回访记录，发送行动清单的负责人会上没定。」第二份应进入修订，在文本框补充「发送行动清单的负责人为林青。」后提交。规则核对每一项是否有明确署名。署名的事实依据来自会议原文和用户补充。

选中满意的试运行，点击「发布试运行快照」，核对编号和摘要，再点击「确认发布此快照」。读者从固定版本链接填写自己的会议原文。等待修订时，可在同一浏览器重新打开稿件链接继续操作。

## 把一次试运行导入为新应用

在试运行记录中选中要保留的版本，点击「导出所选试运行」。下载的 `.orchflow` 保留那次运行的提取与修订提示词、规则接口和全部连线。即使随后改过提示词或保存了别的连线，也可以再选中原记录导出。

打开「工作空间应用」→「从文件导入」，选取下载的文件，将新应用标识填写为 `meeting-actions-copy`，点击「导入为新应用」。打开提取节点和修订节点可以逐项核对提示词。用当前工作空间的文本模型和 `owners` 绑定运行新草稿，选中满意的试运行后再确认发布。若在另一个工作空间使用，请先配置该空间的文本模型并绑定负责人检查插件。

## 离线验收

`tests/meeting_browser.py` 创建临时数据库、安装临时规则 wheel 并启动本机模型替身。Chromium 实际完成空白创建、接线、试运行、发布、读者修订和报告助手交付。浏览器和前端依赖按仓库 README 准备好后，可用本地 PostgreSQL 二进制或缓存的测试镜像运行。

```sh
ORCHPACT_REQUIRE_POSTGRES=1 ORCHPACT_TEST_PG_IMAGE=postgres:18-bookworm \
  uv run --frozen python tests/meeting_browser.py
```
