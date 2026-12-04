# 会议行动项提取器

从会议原文生成行动清单。规则检查每项是否有负责人。缺项时，用户补充后再生成并复查。 [从空白画布搭建](https://orchpact.github.io/docs/tutorials/first-workflow/) · [发布与交换工作流](https://orchpact.github.io/docs/tutorials/releases/)

[OrchFlow 文件](meeting-actions.orchflow)可直接导入，[JSON 定义](workflow.json)包含提取、检查和修订节点及提示词。[负责人检查插件](../../plugins/action-owner-check/README.md)以工作空间资源别名 `owners` 绑定。

## 离线验收

从产品仓库根目录运行。浏览器用例使用一次性 PostgreSQL、独立构建的规则 wheel 和本机模型替身。 [开发与验收环境](https://orchpact.github.io/docs/development/)

```sh
ORCHPACT_REQUIRE_POSTGRES=1 uv run --offline --frozen python -m unittest discover -s tests -p 'test_meeting_actions.py'
ORCHPACT_REQUIRE_POSTGRES=1 uv run --offline --frozen python tests/meeting_browser.py
```
