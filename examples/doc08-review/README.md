# DOC-08 补件与独立审核

发起人补交恢复演练材料，独立审核员退回或批准。批准后，用核准的原文生成《备份恢复与升级回退》Word 文档。 [发布和审核教程](https://orchpact.github.io/docs/tutorials/review/)

[OrchFlow 文件](doc08-review.orchflow)声明补件、审核和重审，Word 节点读取批准事件绑定的候选。[示例插件](word-plugin/)随 wheel 打包 Word 模板和示例基线，以工作空间资源别名 `recovery_word` 绑定。

## 离线验收

从产品仓库根目录运行。测试使用一次性 PostgreSQL、本机模型替身和打包后的 Word 插件。浏览器脚本用独立的发起人和审核员会话走完退回、重审及下载。 [开发与验收环境](https://orchpact.github.io/docs/development/)

```sh
ORCHPACT_REQUIRE_POSTGRES=1 uv run --offline --frozen python -m unittest discover -s tests -p 'test_doc08_intervention.py'
ORCHPACT_REQUIRE_POSTGRES=1 uv run --offline --frozen python tests/intervention_browser.py
```
