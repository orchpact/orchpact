# DOC-08 补件与独立审核

这个应用产出《备份恢复与升级回退》一份 Word。使用者填写项目名称，按提示补交恢复演练的文字材料。独立审核员查看提交的原文，可以写明原因并退回，也可以批准当前材料。批准后，使用者在同一运行页面下载 Word。模型仅起草补件说明。

## 准备和发布

在 Orchpact 仓库根目录执行。先按仓库首页的说明准备专用演示 PostgreSQL，设置 `ORCHPACT_DEMO_DATABASE_URL`，并在工作空间里配置文本模型。

```sh
uv sync --frozen
uv build --wheel examples/doc08-review/word-plugin --out-dir artifacts/wheels
uv run --frozen python -m orchpact plugins install artifacts/wheels/orchpact_doc08_word-1.0.0-py3-none-any.whl
uv run --frozen python -m orchpact plugins bind doc08-word --workspace report-demo --as recovery_word
uv run --frozen python examples/report-assistant/canvas.py
```

1. 技术人员打开控制台的「工作空间应用」，导入同目录的 `doc08-review.orchflow`，应用标识填 `doc08-review`。
2. 选中「补交恢复演练材料」或「按退回意见补件」节点，处理人选发起人，保留 `submit_material`。选中「审核恢复演练材料」，处理人选独立审核员，角色填 `recovery_reviewer`，选择 `return_material` 和 `approve`。节点上的连线分别决定退回、批准后进入哪一步。提交和退回走表单，批准走显式确认。
3. 编译、试运行，再选中试运行并确认发布。试运行到首次补件即可保存待发布的快照。独立审核的端到端演练在固定版本的读者链接上进行。
4. 使用者与审核员分别打开发布链接，从「登记使用身份」取得各自浏览器的公开标识。管理员核实人员身份，用组织里稳定且唯一的账号登记浏览器，再把审核角色授给审核员的账号。以下命令中的浏览器标识和人员账号需替换。同一人换浏览器时登记到原账号。双方登记后刷新页面。

```sh
uv run --frozen python -m orchpact identities link --workspace report-demo --reader 'reader:使用者的64位摘要' --principal staff01
uv run --frozen python -m orchpact identities link --workspace report-demo --reader 'reader:审核员的64位摘要' --principal staff02
uv run --frozen python -m orchpact roles grant --workspace report-demo --actor account:staff02 --role recovery_reviewer
```

## 在发布页走一遍

| 操作者 | 页面操作 | 可以核对的结果 |
| --- | --- | --- |
| 使用者 | 填项目名称并开始运行，第一次提交演练材料 | 页面显示等待审核；保存该运行页面的链接可稍后返回 |
| 审核员 | 打开「审核待办」，刷新并打开该次任务 | 待办显示当前稿，可填写退回理由或批准 |
| 审核员、使用者 | 审核员退回。使用者刷新进度，按页面上的原始理由补交 | 旧任务关闭，新稿进入新的待办。旧链接无法审批新稿 |
| 审核员、使用者 | 审核员打开新任务并批准。使用者刷新进度并下载 Word | 模板第 3 节「恢复抽查」包含项目名称及核准原文。未获核实的客户 RTO / RPO 保留为待核实 |

工作空间角色允许成员审核该空间内发布流程分配给该角色的任务。发起人始终没有自己这次运行的审核权。该发布版本要求管理员登记双方身份。未登记的浏览器可打开应用页查看登记标识，登记前不能发起或处理任务。使用者用另一个已登记到同一账号的浏览器操作，仍受同一自审限制。管理员可用 `roles revoke` 撤回审核岗位。企业宿主接入统一登录时，可将受信的稳定账号直接交给执行器。

## 交付规则与测试

`doc08-review.orchflow` 定义材料、岗位和退回路径。Word 节点取 `$approved.candidate.payload`，它指向审核事件绑定的候选。模板、示例项目基线和实现均随 `word-plugin` 的 wheel 安装并由宿主校验内容指纹。模板保留企业交付项目原有的 S36–S39 字段和版式，S37 追加当前项目的核准材料。这个示例处理文字补件；附件、电子签章、整批十二篇的最终签收有各自的业务契约。

指定本机 PostgreSQL 二进制目录 `ORCHPACT_PG_BIN`，测试将自行创建、清理临时实例。Python 用例离线构建并安装示例 wheel。浏览器用例还需要 frontend 的锁定依赖及匹配的 Playwright Chromium。

```sh
uv run --frozen python -m unittest discover -s tests -p 'test_doc08_intervention.py'
uv run --frozen python tests/intervention_browser.py
```
