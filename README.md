# Orchpact V1

Orchpact 是一个可自托管的可信 Agent 工作流项目。编译器生成指令表，执行器直接读取该产物，从 PostgreSQL 恢复调用帧和等待位置。报告助手支持文本出稿、修改和确认交付，宿主还可绑定独立的 Word 导出插件交付 DOCX。

在「工作空间应用」中可以从空白创建纯文本应用，自行声明入口字段，在画布上连接文本模型、规则插件、人工修订和返回节点。草稿保存于 PostgreSQL。读者页从已发布的工作流读取标题、输入字段及审阅动作。[会议行动项提取器](examples/meeting-actions/README.md) 展示如何检查每条行动项是否有负责人，缺失时等待用户补充，齐全时直接返回。

导入声明了具名记录、枚举或文件入口的工作流后，试运行和发布页会按定义生成对应表单。记录按字段分组，枚举显示可选值，文件选择器显示声明的媒体类型。每个上传文件最多 8 MiB，启动请求的 JSON（含文件编码）最多 32 MiB。

[DOC-08 补件与独立审核](examples/doc08-review/README.md) 展示如何在画布指定补件人、审核角色与处理动作。发起人在应用页提交材料，独立审核员从待办退回或批准，工作流将获准的材料送入 Word 模板。

[首次交付教程](https://orchpact.github.io/docs/v1/)从安装开始，带你启动本机画布、发布报告助手并确认稿件。团队使用 `python -m orchpact serve`，在两个 HTTPS 入口分别登录，运维用 CLI 管理成员、审核岗位、会话和工作空间累计模型额度。

[共享工作空间部署](docs/shared-host.md) · [HTTP 接口](docs/http-api.md) · [执行架构](docs/architecture.md) · [OrchFlow 1 文件规范](spec/orchflow-v1.md) · [参与贡献](CONTRIBUTING.md) · [安全报告](SECURITY.md)

## 交换工作流文件

OrchFlow 1 使用 `.orchflow` 扩展名。一个 UTF-8 文件保存入口、全部子流程、提示词、插件契约、审核策略和端口连线。导出和导入共用现有编译器，离线即可校验。可直接查看[会议行动项提取器](examples/meeting-actions/meeting-actions.orchflow)、[报告助手](examples/report-assistant/report-assistant.orchflow)和[文件规范与独立 App 打开契约](spec/orchflow-v1.md)。

在画布的试运行历史中选择记录，点击「导出所选试运行」即可下载它实际跑过的工作流。打开「工作空间应用」，选择「从文件导入」，选取文件并填写一个新的应用标识。新应用从独立草稿开始，试运行使用当前工作空间的绑定。选中该应用自己的试运行并确认发布后才会生成读者链接。

```sh
uv run --frozen python -m orchpact export examples/meeting-actions/workflow.json -o meeting.orchflow
uv run --frozen python -m orchpact import meeting.orchflow -o meeting.imported.json
uv run --frozen python -m orchpact compile meeting.orchflow
```

## 编译报告助手

需要 Python 3.11 或更高版本和 uv。在本仓库运行以下命令。

```sh
uv sync --frozen
mkdir -p artifacts
uv run --frozen python -m orchpact compile examples/report-assistant/workflow.json > artifacts/report.ir.json
```

编译成功时向标准输出写入 JSON。定义不合法时，诊断写入标准错误，进程返回非零状态。Python 调用方也可以将解码后的定义传给 `orchpact.compiler.compile_workflow`。

## 报告助手

完整应用定义在 `examples/report-assistant/workflow.json`。入口 `report@3` 接收主题、材料和交付格式，调用 `write@2` 生成首稿。选择文本时预览正文；选择 Word 时先通过 `document.word.render@1` 生成文件，再预览该文件。要求修改时，`revise@2` 获取被评论候选的原稿和本轮意见，生成新修订，重新进入同一条预览路径。确认时返回用户实际预览并验收的候选。

| 指令 | 编译后的行为约定 |
| --- | --- |
| `CALL` | 调用固定版本的子流程、内置文本模型或声明的插件接口，将类型正确的结果传给后继端口。 |
| `MATCH` | 对枚举、候选格式标签或事件动作穷举分支。事件动作决定该分支能读取哪些表单字段。 |
| `AWAIT` | 用不可变的稿件引用和正文或文件构造预览候选，声明等待的操作者、动作和绑定字段。 |
| `ACCEPT` | 消费显式确认证据，产生指向当前候选的验收结果。 |
| `RETURN` | 返回符合该次调用输出契约的值。报告助手的顶层出口要求已验收的交付。 |

## 安装插件并绑定工作空间

首次运行 `uv sync --frozen` 只安装核心依赖。在同一个 Python 环境中，构建并安装报告助手需要的独立 wheel。

```sh
uv build --wheel plugins/word-export --out-dir artifacts/wheels
uv run --frozen python -m orchpact plugins install artifacts/wheels/orchpact_word_export-1.0.0-py3-none-any.whl
uv run --frozen python -m orchpact plugins list
```

打开画布的「工作空间插件」，点击「刷新插件」。选择「Word 导出」，保留报告助手声明的资源别名 `word`，点击「绑定到工作空间」。新装的插件可以由运行中的画布直接发现。绑定后，选中一条流程连线即可插入插件调用，连接标题和正文输入，将输出文件连到候选预览。

使用持久数据库时，也可以将 `ORCHPACT_DEMO_DATABASE_URL` 设置为画布使用的专用数据库，执行下列命令。使用临时数据库启动画布时，直接在画布中绑定即可。

```sh
uv run --frozen python -m orchpact plugins bind word-export --workspace report-demo --as word
uv run --frozen python -m orchpact plugins list --workspace report-demo
```

需要解除绑定时运行 `uv run --frozen python -m orchpact plugins unbind --workspace report-demo --as word`。

安装决定宿主能发现哪些实现。绑定决定指定工作空间可以调用哪个实现，保存在 PostgreSQL 中，并固定发行包、版本、入口和内容指纹。已加载的插件升级后，需要重启宿主并重新绑定新版本。日常同步核心依赖时，使用 `uv sync --frozen --inexact` 保留另外安装的插件。

| 工作空间的状态 | 选择文本 | 选择 Word |
| --- | --- | --- |
| 宿主未安装插件 | 可出稿、修改并确认交付 | 运行面板提示缺少绑定 |
| 已安装，工作空间未绑定 | 可照常交付 | 管理面板可发现插件，绑定后才能启动 Word |
| 已绑定兼容版本 | 可照常交付 | 可接线、预览、修改并确认 DOCX |

执行器也按所选格式对编译产物中的资源做启动检查。即使绕过画布，缺少绑定的 Word 请求也会在创建运行记录和调用写作模型之前返回 `binding_unavailable`。

### 开发其他插件

在独立发行包的 `pyproject.toml` 中声明 `[project.entry-points."orchpact.plugins"]`，把插件 ID 指向一个无参数工厂。工厂返回 `orchpact.plugins.Plugin`，声明带版本的接口、具名输入、输出、相关类型、影响和计量单位。`invoke(prompt=..., args=...)` 返回契约所定义的数据。文件插件还可以提供 `present(candidate)`，从已保存的文件产生预览段落。可参照 [Word 导出插件](plugins/word-export/) 的完整实现。

本阶段的插件在宿主 Python 进程内执行，只安装可信的、本地可重试的零费用实现。画布从插件声明生成可用端口，执行器在调用前核对类型、影响上限和工作空间绑定。应用在工作流中声明需要的接口，可以用别名接入兼容实现。

## 执行核心会读到什么

源定义中的画布边以 `to` 指定目标节点，以 `args` 指定各输入端口对应的引用。编译器把节点名解析成指令地址，保留具名端口映射。产物 `orchpact.ir.v1` 包含 13 条报告助手指令，每条都能映射回工作流修订和节点。子调用携带子程序入口和独立的返回续接边。产物保留逻辑资源接口、提示、候选类型、审核策略和原付款人预算；`program_sha256` 标识这份编译结果。

`partitions` 为每组冻结输入保存成功返回类型、允许和实际可达的影响、可达地址，以及启动时要绑定的资源。

| 冻结输入 | 成功返回类型 | 所需资源 |
| --- | --- | --- |
| `format=text` | `Accepted<TextCandidate>` | 文本模型 |
| `format=docx` | `Accepted<WordCandidate>` | 文本模型、Word 渲染插件 |

编译器在每次子调用处检查子流程声明的影响上限。修订子流程用 `requires_event` 声明原稿和意见分别来自同一修改事件的 `subject.source` 与 `fields.note`。验收策略另行要求同一确认事件的确切候选。修订循环每轮经过新的 `AWAIT`。

## 已验证的边界

- 编译测试会改坏真实定义。例如将 Word 边接到文本预览，即使局部端口类型一致，也会在最终返回处报告预期类型、实际类型和错误路径。
- `orchpact.review.validate_action` 使用编译表单与服务端提供的当前等待快照，核对实例、等待、候选、源修订和载荷摘要。操作者身份和操作渠道由服务端提供。两轮内容摘要相同时，旧等待的动作仍会被拒绝。
- PostgreSQL 集成测试核对两轮预览的原稿、实际 DOCX 标题与正文、最终文件字节及摘要。并发测试由第三条连接通过 `pg_blocking_pids` 确认实际锁等待后再放行，并检查数据库中的等待、验收和回执数量。

## 运行离线报告助手

将 `ORCHPACT_DEMO_DATABASE_URL` 设为一个专用 PostgreSQL 数据库的连接串。下面的命令在本地以示例用户 `local-owner`、工作空间 `report-demo` 运行。以下 Word 示例需要先为此工作空间绑定 `word-export`，并使用前面生成的编译产物。

```sh
uv run --frozen python examples/report-assistant/run.py init
uv run --frozen python examples/report-assistant/run.py start artifacts/report.ir.json \
  --topic '研发进展' --material '数据迁移已完成，仍需回归测试。' --format docx --request-key start-1 > artifacts/first.json
uv run --frozen python examples/report-assistant/run.py revise artifacts/first.json \
  --note '补充回归测试范围' --request-key revise-1 > artifacts/second.json
```

从 `second.json` 取出 `run_id`，保存 Word 预览和与之对应的等待凭据。打开 `preview.docx` 查看修订稿后，用这次预览确认。

```sh
run_id=$(uv run --frozen python -c 'import json; print(json.load(open("artifacts/second.json"))["run_id"])')
uv run --frozen python examples/report-assistant/run.py show "$run_id" \
  --output artifacts/preview.docx > artifacts/reviewed.json
uv run --frozen python examples/report-assistant/run.py confirm artifacts/reviewed.json \
  --request-key confirm-2 > artifacts/delivery.json
uv run --frozen python examples/report-assistant/run.py show "$run_id" --output artifacts/final.docx
```

`--format text` 走纯文本路径。启动时为每份新报告分配一个请求键，使用工作空间模型时必须提供。相同输入和启动键可取回同一实例的初稿响应。提交修改或确认时，用相同预览、动作和请求键重发可取回原响应。Python 宿主也可以调用 `Executor.start/get/submit`，从已认证会话传入工作空间、身份和操作渠道。

## 执行与恢复

- 启动时冻结 IR、输入、原付款人和本实例所需的实现版本。选择 Word 时先检查渲染插件绑定，再开始写作。子流程从编译的入口地址开始，返回后通过父帧的续接边传值。
- 在 `AWAIT` 处保存完整调用栈、指令地址、具名端口、不可变候选和开放等待。执行器重启后从数据库读取同一份预览；收到对应动作后继续运行。文件载荷在此版本随候选存入 PostgreSQL，每个文件上限为 8 MiB。
- 每个修改或确认事务先按工作空间和所有者锁定实例，查已有回执，再核对并消费等待。下一等待或验收、执行检查点和响应回执一并提交。同键换内容或渠道会被拒绝。确认直接返回已存预览，即使渲染器已卸载也能交付。
- 离线实现与本地插件可以在事务回滚后重做。调用工作空间模型前，宿主先提交调用编号和预留记录，收到结果后单独保存回执。同一命令恢复时复用已保存的结果。供应商结果未知时，界面会给出调用编号，受信宿主核实后可登记对账终态。
- 运行时每次外部文本模型调用预留 1 个本地预算单位，所有子流程共用实例的 `max_credits`。提纲和撰写各占一次，确认已存稿件无需调用模型。供应商按工作空间模型账户的实际资费结算。

### 核对模型调用

在受信运维终端使用现有部署的 `ORCHPACT_DATABASE_URL`。用界面上的调用编号查出该调用冻结的模型实现编号，再按编号核查供应商的请求记录、原始响应或调查工单。仍在发送的调用要等原请求结束。供应商记录暂时查不到时，保留未知状态和预留额度，继续核实。

```sh
uv run --frozen python -m orchpact model-calls pending --workspace "$workspace" --call "$call_id"
uv run --frozen python -m orchpact model-calls reconcile --workspace "$workspace" \
  --call "$call_id" --implementation "$implementation" --receipt "$provider_receipt" \
  --outcome success --result-file /path/to/private/verified-result.json
```

- `success` 保存核实的原始结果。运行调用提供解码后的 JSON 对象，流程描述生成调用提供含原始消息的 JSON 字符串。登记后使用原命令恢复。
- `not-executed` 和 `rejected` 要有供应商确证未计费。这两种结果释放预留额度。
- `invalid-response` 用于已核实且确实无法按原输出契约使用的供应商响应。它保留预留额度。登记失败回执时填写对应的 `--outcome` 和凭据。登记后可在仍开放的人工等待处选取其他允许的动作，例如确认原稿。

仍需执行原动作时，先重发原命令以取回明确失败。通用工作流页面会提供明确的重试按钮，报告专用页面的修改动作通过 HTTP API 重试。客户端沿用原候选、动作、字段和渠道，使用新的 `request_key`，并将失败响应中的 `failed_call_id` 作为 `retry_failed` 提交。上次尝试中已成功的模型步骤复用原回执。新调用可能计费，继续受原实例和原付款工作空间的预算约束。重试与角色授权仍按原候选及处理人检查。 [HTTP 接口](docs/http-api.md#候选操作渠道和请求键)

回执重复登记必须与原证据和终态完全一致。对账不会发送供应商请求。回执使用供应商标识或核查工单号，结果文件保存在宿主私有目录。

## 运行验收

本机有 `initdb` 和 `pg_ctl` 时，以下命令启动临时 PostgreSQL 集群。可用 `ORCHPACT_PG_BIN` 显式指定服务端二进制目录。配对恢复测试还会从 `PATH` 查找 `pg_dump` 和 `pg_restore`，使用同一套 PostgreSQL 工具最方便。测试结束时关闭集群。

```sh
ORCHPACT_REQUIRE_POSTGRES=1 uv run --frozen python -m unittest discover -s tests -p 'test_*.py'
```

也可以使用本机已缓存的 PostgreSQL 18 Docker 镜像。测试通过回环地址上的随机端口连接专用容器，结束后移除容器。配对恢复测试仍由本机执行，需要在 `PATH` 中安装可用于该服务端的 `pg_dump` 和 `pg_restore`。

```sh
ORCHPACT_TEST_PG_IMAGE=postgres:18-bookworm ORCHPACT_REQUIRE_POSTGRES=1 \
  uv run --frozen python -m unittest discover -s tests -p 'test_*.py'
```

## 打开工作流画布

在仓库根目录运行以下命令，然后打开终端打印的本机地址（默认 [127.0.0.1:8765](http://127.0.0.1:8765/)）。此模式使用本机已缓存的 PostgreSQL 镜像。停止服务时，临时实例随容器移除。需要保留运行记录时，把 `ORCHPACT_DEMO_DATABASE_URL` 指向专用数据库并省略 `--temporary-postgres`。

```sh
uv sync --frozen --inexact
uv run --frozen python examples/report-assistant/canvas.py --temporary-postgres postgres:18-bookworm
```

1. 在主流程选择撰写、修订或 Word 节点，检查具名参数。侧栏可切换到子流程内部。选中一条连线后可在其上插入子流程或插件调用。
2. 流程连线决定下一步执行的节点。打开端口接线模式，将来源节点的结果拖到后继节点的输入；检查器中的选择框也能修改同一个绑定。例如 Word 渲染的 `$out` 应接到 Word 预览的 `file`。坐标保存在本机浏览器，导出的 JSON 只包含工作流定义。
3. 将 `choose.docx` 的目标从 `render` 改成 `wait_text` 并编译。错误会选中导致错误交付的分支。接回 `render` 后重新校验。在工作空间绑定 Word 插件后，点击运行并选择 Word，即可预览、修改并确认。编译后再次改线需要重新校验；已经启动的实例继续使用各自的程序快照。

画布为本机单用户工作台，使用当前工作空间的文本模型和已绑定插件。尚未配置模型时，示例使用本地离线实现。浏览器请求经本机服务调用同一套 Python 编译器和 PostgreSQL 执行器。Word 预览读取候选文件里的实际段落，也可下载源文件检查排版。

## 用自然语言生成画布草稿

在作者画布点击「描述流程」，输入下面任一段描述，点击「生成草稿」。

- 「根据主题和材料写报告，只交付纯文本。用户预览后可以要求修改，确认后交付。」
- 「生成文本或 Word 报告，Word 标题使用报告主题。」
- 「先列提纲，再按提纲写报告。」

第一种会从画布中移除 Word 分支。第二种把 Word 渲染节点的 `title` 输入接到 `$in.topic`。第三种在离线示例的撰写子流程中生成提纲和撰写两个模型节点。打开子流程后，可以看到 `outline.points` 接到 `compose.outline`，并检查撰写节点还读入了主题和材料。可以对纯文本草稿继续描述「恢复文本和 Word 两种格式，Word 标题使用报告主题」。

载入草稿后，进入撰写子流程，点「列提纲」或「撰写稿件」节点，右侧「业务提示词」显示该节点发给模型的任务要求。修订提示词在修订子流程的「修改稿件」节点。可以直接编辑多行文本。工作流中多个节点引用同一段提示词时，编辑只作用于所选节点。重新「编译校验」后可试运行，在「应用发布」确认发布后，用户才会看到新版本。已发布版本和等待确认的稿件沿用各自保存的提示词。

试运行出稿或修订后，关闭运行面板，选择子流程中的模型节点，在「试运行记录」查看最近这次试运行的调用。工作空间模型的记录保留实际发送的完整系统提示词和用户消息、模型返回的原文，以及校验后传给后续节点的输出。要核对提纲连线，可以把「列提纲」输出中的 `points` 与「撰写稿件」输入中的 `outline` 逐行对照。对同一稿件提交多轮修改后，修订节点可以切换查看每次调用。

要比较两版撰写提示词，先试运行一次，再改「撰写稿件」的业务提示词，重新编译。打开「试运行历史」，选中第一次运行并点「复用这次输入」。核对预填的报告主题、参考材料和交付格式，点击「开始运行」。回到历史，选择前后两次试运行和撰写节点，即可并排查看两次实际发给模型的消息、节点输入、原始返回及校验后的输出。输入中的 `outline` 也来自各次实际执行，便于判断提纲有无一同变化。

在满意的那一栏点「选择这次发布」。确认面板显示所选试运行的编号和编译快照摘要。点「返回对比」可继续挑选，点「确认发布此快照」会把那次实际执行的完整工作流发布为固定版本。即使随后改过提示词或连线，也可以直接发布这份快照。发布只读取冻结的指令表，模型调用次数保持不变。读者打开应用链接后，使用自己的材料生成报告。

记录存放在该工作空间的 PostgreSQL 中。离线示例显示本地处理函数实际接收的提示词、输入和返回记录。早期试运行仍可通过运行编号辨认，缺少开始时间时显示「时间未记录」。启用调用记录之前已经执行的步骤没有当时的模型原文，画布会显示空状态。

生成面板会展示与当前画布的差异、完整工作流定义和编译结果。「载入画布」将提案变为当前可改线的工作副本，「保留当前草稿」退出预览。改线后需要重新编译。要发布当前画布，可在「应用发布」中点击「发布当前版本」。

解析器只接受 V1 源定义，使用现有编译器验证五条指令。插件声明来自宿主的应用契约或当前工作空间已绑定的插件。接口不符时，诊断可指向 `resources.word.interface` 和调用它的节点。若把正文接到 Word 预览的文件输入，诊断会标出 `render → wait_word` 连线及 `file` 端口。可载入的错误草稿供作者修订，结构无效的结果保留原画布。

### 配置工作空间文本模型

在作者画布打开「模型设置」，填入完整的 Chat Completions 请求地址（例如 `http://127.0.0.1:8000/v1/chat/completions`）、模型名称，以及服务需要的 API 密钥，然后点击「保存配置」。该服务需支持 `messages` 请求并能按提示返回 JSON 文本。远程端点携带密钥时使用 HTTPS。保存后即可打开「描述流程」生成草稿，载入画布检查连线，编译并试运行。

解析时，模型收到流程描述、当前定义、应用基线和工作空间支持的插件契约。执行时，同一工作空间模型只收到当前模型节点的提示、已接线的输入和结果类型。例如撰写节点收到提纲，修订节点收到所选稿件和修改意见。配置更新后，新实例使用新配置，已启动实例继续使用启动时固定的连接版本。

对于只有一个文本字段的模型输出，宿主可直接把多行正文放入已声明的字段。例如提纲的每一行都保留在 `Outline.points` 中，下一个节点可以读取整份提纲。已有模型仍可返回字段完全匹配的 JSON 对象。包含多个字段或嵌套记录的输出按明确的 JSON 对象结构校验。

如果出稿时模型返回了不符合契约的内容，错误会指出工作流和节点。作者可以在同一浏览器标签页重开原画布、重新编译，再打开运行面板，恢复此前失败试运行的输入。点击「重新生成（可能计费）」会发起一次新的运行。普通请求重放使用已有回执。

修订时，若服务明确拒绝凭据或已返回不符合契约的结果，原预览仍可确认。响应丢失且结果未知时，相同请求只会查询回执，需先核对供应商记录。

密钥由宿主写入私有目录，默认是 `runtime/model-secrets/`，可用 `ORCHPACT_MODEL_SECRET_DIR` 指定。运维备份和恢复时将 PostgreSQL 与该目录配对保存。画布仅显示密钥是否已保存，用户应用无需填写密钥。

### 配对备份与恢复演练

使用不低于服务端主版本的 `pg_dump` 和 `pg_restore`，确保它们在 `PATH` 中。先把流量从源服务移开并确认正在处理的请求已结束，再备份。通过 libpq 的 `PGSERVICE`、私有 `PGSERVICEFILE` 和 `PGPASSFILE` 选择数据库，或设置 `PGHOST`、`PGPORT`、`PGUSER`、`PGDATABASE` 和私有 `PGPASSFILE`。以持有源密钥文件的服务账户执行，备份目录须是仓库外的新目录。命令以同一个 PostgreSQL 快照导出数据库和所有版本引用的模型密钥，并写入用于检查配对的摘要。

```sh
PGSERVICE=orchpact-source uv run --frozen python -m orchpact.recovery backup \
  /private/backups/orchpact-001 --model-secrets /srv/orchpact/model-secrets
```

在隔离环境准备空库和新的密钥路径，再恢复配对备份。恢复命令检查摘要和空库条件，使用单事务导入，恢复后的文件由执行恢复的账户持有。备份和恢复后的目录含密钥和用户数据，访问权限应与源实例相当。另行保管宿主配置、已安装的插件版本和反向代理设置，并在目标环境另行配置 PostgreSQL 角色和授权。

```sh
PGSERVICE=orchpact-restore uv run --frozen python -m orchpact.recovery restore \
  /private/backups/orchpact-001 --model-secrets /srv/orchpact-rehearsal/model-secrets
```

验证恢复库中的发布版本、待审候选和回执，再以恢复的密钥目录启动宿主。切换真实流量前，核对备份点之后已派发的付费调用、成员和角色变更。共享宿主可用 `host sessions revoke-all --workspace <工作空间>` 撤回该空间从备份恢复的会话与登录码，再为核实后的成员发放新码。恢复命令报错时保留目标密钥目录供核对，确认数据库状态后换用另一套空库和路径演练。CI 用本地模型替身实际备份并恢复待审报告，验证旧模型绑定和已存请求回执仍可用。

配对备份恢复到数据库快照时点。对账命令只能处理恢复库仍保存的调用记录。若备份点之后的命令与回执已经丢失，原请求键在恢复库可能被识别为新命令。启用付费流量前，先从源数据库、保留的数据库日志或供应商记录核实其状态，避免自动重放无法核实的旧命令。备份恢复演练使用当前 V1 数据布局。维护旧数据库时，应先在隔离副本验证具体版本、发布快照、待审记录、账号归属和回执，再安排切换。

## 发布并打开报告助手

1. 在画布中点击「编译校验」，再打开「应用发布」并点击「发布当前版本」。第一次发布得到 v1。每个版本都有可以直接打开或收藏的应用链接，例如 `/apps/report-assistant/v/1`。
2. 在用户页填写报告主题和参考材料，选择「纯文本」或「Word 文档」，点击「生成初稿」。若工作空间缺少 Word 绑定，仍然可以选择纯文本。用户页的格式选项来自所打开版本的编译结果。
3. 阅读预览，填写修改意见后点击「提交修改」以生成新稿。点击「确认交付」会验收当前展示的稿件。可以下载预览和交付文件。出稿后地址中包含 `?run=…`，在同一浏览器中收藏该地址，稍后即可继续审阅。启动新报告请使用版本链接或「新建报告」。
4. 发布记录保存完整编译指令表。发布当前画布时，服务器重新编译并核对摘要。从试运行历史确认发布时，服务器核对作者、工作空间、应用、试运行编号和快照摘要，直接采用该次试运行保存的程序。两种入口发布同一份程序都会返回同一版本。旧链接继续运行该版程序，已启动实例继续使用自己的指令和资源快照。

本机示例的画布和用户应用仅监听回环，使用不同端口。画布默认 8765，应用默认使用画布端口加一。用户端提供发布版表单和运行操作。普通报告的浏览器身份由持久的 HttpOnly cookie 恢复，清除 cookie 或换用浏览器后需要使用新的稿件。本机独立审核示例由运维将浏览器登记到稳定账号。团队使用共享宿主的成员账号与可撤销会话。 [共享工作空间部署](docs/shared-host.md)

长期使用时，配置 `ORCHPACT_DEMO_DATABASE_URL` 指向专用的持久 PostgreSQL，固定两个端口。重启后复用原数据库、应用地址和浏览器即可恢复版本与稿件。以下命令使用 8767 和 8768 端口。

```sh
uv run --frozen python examples/report-assistant/canvas.py --port 8767 --app-port 8768
```

团队部署使用 `python -m orchpact serve`。作者端和读者端各使用一个 HTTPS 主机名，管理员可配置成员、一次性登录、会话撤销和累计模型额度。配置与运维命令见[共享宿主部署](docs/shared-host.md)。

## 画布与用户应用的浏览器验收

前端源码在 `frontend/`，仓库包含构建好的浏览器资源。修改前端后可运行以下检查。浏览器验收使用 Playwright Chromium 和上面启动的独立演示服务。首次可在 `frontend/` 内运行 `npx playwright install chromium` 安装浏览器，`CANVAS_URL` 可指定实际端口。

```sh
npm ci --prefix frontend
npm run --prefix frontend build
npm test --prefix frontend
npm run --prefix frontend check
# 在仅安装核心的全新演示环境中运行
CANVAS_URL=http://127.0.0.1:8765 CANVAS_PLUGIN_MODE=unbound npm run --prefix frontend test:plugins
# 安装 wheel 后，在同一尚未绑定的演示空间中运行，此项会绑定 word 并确认交付
CANVAS_URL=http://127.0.0.1:8765 CANVAS_PLUGIN_MODE=bind npm run --prefix frontend test:plugins
# 在已绑定的演示空间中验证画布接线、编译、修改和交付
CANVAS_URL=http://127.0.0.1:8765 npm run --prefix frontend test:browser
# 在独立测试空间发布两个连线不同的版本，检查旧版、在审稿件、新版与 Word 交付
CANVAS_REQUIRE_WORD=1 CANVAS_URL=http://127.0.0.1:8765 npm run --prefix frontend test:releases
# 在独立测试库验证自然语言草稿、可定位的诊断，以及显式确认发布
CANVAS_URL=http://127.0.0.1:8765 npm run --prefix frontend test:parser
```

共享模型验收使用一个全新、尚未配置模型的临时工作空间。另开终端运行 `uv run --frozen python tests/workspace_model_fixture.py --port 8893`，然后运行以下命令。它在临时空间保存本机模型配置，验收画布接线、试运行、显式发布和报告审阅。

```sh
CANVAS_URL=http://127.0.0.1:8765 MODEL_FIXTURE_URL=http://127.0.0.1:8893/v1/chat/completions \
  npm run --prefix frontend test:model
```

试运行历史的浏览器验收也需要全新的临时画布和刚启动的本机测试模型。以下命令会修改撰写节点、复用第一份材料并生成第二稿，逐项核对两份记录，再检查刷新和切换节点后的模型调用计数及发布版本数。

```sh
CANVAS_URL=http://127.0.0.1:8765 MODEL_FIXTURE_URL=http://127.0.0.1:8893/v1/chat/completions \
  npm run --prefix frontend test:history
```

要验收从对比到发布，另启一套空的临时画布和本机测试模型，再运行以下命令。验收会在两次试运行后第三次修改提示词，发布第一份试运行快照，核对发布期间的模型调用计数，并从固定版本链接实际生成报告。

```sh
CANVAS_URL=http://127.0.0.1:8765 MODEL_FIXTURE_URL=http://127.0.0.1:8893/v1/chat/completions \
  npm run --prefix frontend test:trial-publish
```
