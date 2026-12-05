# 检查行动项负责人

独立本地插件 `action-owner-check` 实现接口 `meeting.owner.check@1`。输入 `items` 是逐行列出的行动项，每行形如「整理纪要｜负责人：王敏」，分隔符和冒号均支持全角或半角。没有指明负责人时保留该事项，并在负责人位置填「待定」。

每项同时包含任务内容和署名时返回 `complete`。整份清单只有「无行动项」一行时也返回 `complete`。遇到无效行、空署名或「待定」「未指定」「TBD」等占位词时返回 `missing`。此规则检查文本里的署名，署名的事实依据来自会议原文或用户补充。应用可将返回值接到 `MATCH` 的两条分支。

在仓库根目录运行 `uv build --wheel tests/fixtures/plugins/action-owner-check --out-dir artifacts/wheels` 构建安装包，再通过宿主的插件安装和工作空间绑定入口接入。
