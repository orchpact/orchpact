# OrchFlow 1 文件规范

**一个 `.orchflow` 文件描述一个可运行的 Orchpact 应用。** 文件有一个入口，可以包含多个按版本命名的子流程。作者可以把文件交给另一位用户，对方在自己的工作空间绑定文本模型和所需插件后即可执行。本文定义交换格式、离线验证方法，以及后续独立 App 的打开行为。

## 用一个最小文件说明语法

下面是一个完整应用。读者看到「输入文字」文本框，运行后收到原文。这个流程的资源需求为空。

```text
orchflow 1

app echo {
  title = "原文返回"
  entry = main@1
  input_labels = { text = "输入文字" }
}

budget { payer = instance.original_payer scope = instance_and_descendants max_credits = 1 }

flow main@1 {
  inputs = { text = NonemptyText }
  output = NonemptyText
  effects = { allow = [read.args] }
  entry = finish

  node finish {
    RETURN $in.text
  }
}
```

## 文件标识与边界

| 项目 | 约定 |
| --- | --- |
| 扩展名与版本 | `.orchflow`，首两个有效词为 `orchflow 1`。编码为 UTF-8，无 BOM。未知版本报错。 |
| 语言和程序身份 | 文件头的 `1` 是语法版本。形如 `main@1` 的名字固定子流程版本，插件接口名固定契约版本。工作空间另行分配应用发布版本。 |
| 文件内容 | 应用与入口、全部子流程、类型、提示词、具名连线、逻辑资源、预算、影响、审阅动作与验收策略。 |
| 核心执行身份 | 使用同一版本编译器生成的 `program_sha256`。注释和格式变化不改变这个摘要。已编译程序中保留的提示词、契约等也参与摘要。摘要用于比对内容，发布者身份需要另行认证。 |
| 本地数据 | 模型地址和密钥、插件实现和实际绑定、支付授权、运行记录、候选稿、提交过的事件和文件交付物均由本地实例管理。提示词、标题等作者写入定义的字面文本会随文件分享。 |
| 画布 | 节点名、分支、端口和传值属于文件。第一版重新打开时按图布局，坐标、缩放、折叠状态属于编辑器偏好。 |
| 资源上限 | 单文件最多 2 MiB，嵌套数据容器最多 64 层。打开外来文件的 App 应在可取消且有资源限额的工作任务中验证。 |
| 编译上限 | 汇总最多 512 个节点，各流程节点数乘枚举分区数的总和最多 20,000。入口记录最多嵌套 64 层，展开后的入口字段和记录容器总数最多 20,000。命令行、画布和导入使用同一编译器上限。 |

## 声明与词法

顶层容许前向引用。应用和预算各一份，流程至少一个。`type`、`resource`、`prompt` 和 `flow` 分别在自己的名字空间中唯一。未声明的类型、资源或提示词集合对应空映射。`review`、`policies` 各可出现一次。源对象键序和注释不属于往返契约，数组顺序、可选字段以及字符串内容属于往返契约。

| 声明 | 映射到现有源定义 |
| --- | --- |
| `app 名称 { ... }` | 名称给出 `application.id`，块中给出 `entry` 和可选的 `title`、`input_labels`。 |
| `budget { ... }` | `payer`、`scope`、`max_credits`。原付款人与跨子流程共享预算的规则由现有核心检验。 |
| `type 名称 { ... }` | 具名记录 `record`、枚举 `enum`、文件 `file_media` 或带 `tag/source/payload` 的候选。 |
| `resource 别名 { ... }` | 内置文本模型 `core.text` 或版本化插件接口。保留具名输入、输出、影响、计量单位及可选性；运行时用别名解析工作空间绑定。 |
| `prompt 名称 = 字符串` | 节点引用的业务提示词，逐字符保留。 |
| `review { ... }` 和 `policies { ... }` | 允许的角色、候选类型、绑定字段、操作、证据和验收策略。 |
| `flow 名称@版本 { ... }` | 输入、输出、允许的影响、入口节点、可选事件前置条件和流程内的所有节点。应用入口和 `CALL` 目标都以名字解析。 |

使用 `#` 到行尾的注释。数据映射写为 `{ 键 = 值 }`，列表写为 `[值, 值]`，具名参数写为 `(名 = 值)`。项之间可用空白或逗号。符号名区分大小写。裸词以英文字母、下划线或 `$` 起始，后续可含字母、数字、下划线、点、`$`、`@`、尖括号和连字符。`->` 是独立的连线符号。数据值允许十进制整数与布尔值 `true`、`false`。要表达同名的字符串、带空格的联合类型或条件键 `"format=docx"`，使用双引号。

双引号字符串遵循 JSON 转义。也可用三个双引号包围多行原文，首个连续的三个双引号结束文本，期间的缩进、换行、反斜杠和 `#` 都是内容。需要在文本中包含结束标记时使用 JSON 转义形式。提示词没有变量插值，节点的实际输入由 `CALL` 参数显式提供。

```text
prompt revise = """逐项核对会议原文和本次补充。
保留已确认的负责人，仍缺失的写“待定”。"""
```

下面给出供其他解析器使用的声明文法。大括号出现在引号内时是文件标点，在引号外表示重复；方括号表示可选。词法分析按最长匹配，跳过字符串之外的空格、制表符、换行与注释。一个容器内的最后一项也可带逗号。

```ebnf
document    = "orchflow" "1" { declaration } EOF
declaration = "app" name object | ("budget" | "review" | "policies") object
            | ("resource" | "type") name object | "prompt" name "=" string
            | "flow" name "{" { (flow_field | node) [","] } "}"
flow_field  = ("entry" | "inputs" | "output" | "effects" | "requires_event") "=" value
node        = "node" name [arguments] "{" instruction "}"
instruction = "CALL" name arguments ["prompt" name] ["result" object] edge
            | "MATCH" name "{" { name edge [","] } "}"
            | "AWAIT" name object ["interaction" object] edge
            | "ACCEPT" name "evidence" name "policy" name edge | "RETURN" name
edge        = "->" name arguments
arguments   = "(" { name "=" value [","] } ")"
object      = "{" { name "=" value [","] } "}"
value       = object | "[" { value [","] } "]" | string | integer | boolean | bare_word
name        = bare_word | json_string
string      = json_string | triple_quoted_string
```

## 节点、连线与五条指令

以下是节点体的语法。尖括号里的中文是占位符，方括号表示可选片段。`(...)` 是具名参数，即使为空也写 `()`。节点本身可写 `node 名称 { ... }` 或 `node 名称(端口 = 类型, ...) { ... }`。

```text
CALL <目标>(<实参>) [prompt <名称>] [result { <结果契约> }] -> <后继>(<传值>)
MATCH <引用> { <分支> -> <后继>(<传值>) ... }
AWAIT <表单> { type = <候选类型> source = <来源引用> payload = <预览引用> } [interaction { <处理人和动作> }] -> <后继>(<传值>)
ACCEPT <候选引用> evidence <事件引用> policy <策略> -> <后继>(<传值>)
RETURN <引用>
```

- **CALL** 调用已声明的文本模型、插件别名或本文件内的子流程。模型调用引用业务提示词，并用 `result { type = T store = revision }` 保存类型化稿件。修订用 `derived_from` 关联上一稿。成功值在续接边上称为 `$out`。
- **MATCH** 根据枚举或事件等类型化判别值分支。每条边独立给后继节点的端口赋值。编译器核对分支覆盖和端口类型。
- **AWAIT** 保存带来源的候选和等待点。经运行时认证、绑定到本次等待的用户动作生成 `$event`。
- **ACCEPT** 依据指定策略验证事件与当前候选，得到 `$accepted`。报告助手的「确认定稿」使用显式确认、稿件版本、内容摘要和当前等待点共同校验。
- **RETURN** 将值交给调用方。在应用入口返回时交付给用户。会议行动项检查通过后可直接返回文本。

值引用只有 `$in.字段`、当前节点端口和它们的字段路径，以及相应指令在当前边上产生的值。端口名精确匹配；引用的作用域由编译器检查。例如下面一条指令取出稿件中的文本供插件检查，再把原稿和判定分别接给下一节点。

```text
node check(source = Ref<Text_items>) {
  CALL owners(items = $source.items)
  -> check_match(source = $source, verdict = $out)
}
```

子流程同样经 `CALL write@2(...)` 调用。调用方只能传入声明的参数，返回后只能取得声明的返回值及当前节点自己持有的值。子流程允许的影响、分支资源要求及 `requires_event` 都随文件保留。报告助手据此表达选 Word 才调用 Word 插件、修订必须源自相应事件，以及确认交付类型跟随用户选择。

### 人为介入与独立审核

同一应用可以在不同节点等待不同的人。例如发起人补齐材料后，流程将新材料保存为稿件，再交给有权审核的同事。这两个节点可以使用同一表单声明中的不同动作。

```text
node collect(draft = Ref<Draft>) {
  AWAIT review { type = TextCandidate source = $draft payload = $draft.body }
    interaction { actor = owner label = "补交材料" actions = [submit] }
    -> route_submission(event = $event)
}
node inspect(draft = Ref<Draft>) {
  AWAIT review { type = TextCandidate source = $draft payload = $draft.body }
    interaction { actor = reviewer role = operations label = "审核材料" actions = [approve, send_back] }
    -> route_review(event = $event)
}
```

| 声明 | 契约 |
| --- | --- |
| `actor = owner` | 只允许实例发起人处理，无需角色字段。流程须声明 `wait.owner`。 |
| `actor = reviewer` | 必须填写工作空间角色 `role`，使用字母或下划线起始的静态标识符。服务器根据当前工作空间授权验明身份，且审核员必须与本实例发起人不同。流程须声明 `wait.reviewer`。导入文件携带角色名，具体成员由目标工作空间授权。 |
| `actions`、`label` | 列出本节点允许的非空、无重复动作和面向处理人的任务名称。动作的字段与提交渠道取自顶层 `review.actions`。`MATCH $event.action` 须恰好覆盖本节点的动作，每个分支进入作者指定的后继。 |
| 省略 `interaction` | 等待发起人，并沿用顶层表单的全部动作。 |

进入等待点时，执行器保存编译指令中的处理人契约、候选、来源版本和内容摘要。提交动作时服务端验证身份、动作、字段与提交渠道，并且逐项核对 `instance_id`、`wait_id`、`candidate_id`、`source_revision`、`payload_sha256`。退回后再次补交会经过新的等待点，之前的审核事件不能处理新的稿件。工作流读取 `$event.fields` 可以把退回理由带给发起人，或把新材料交给下一个节点。

浏览器 HTTP 支持 `form` 和 `explicit_confirmation`，从相应动作路径确定渠道。若声明 `interpreted_text`，由宿主提供该渠道的交互和身份。运行时对入口文本、枚举、记录和文件各有独立的值校验，文件通过 MIME 类型和 Base64 内容传递。 [Orchpact HTTP 接口](../docs/http-api.md)

若需要把独立审核生成的显式确认作为正式接收凭证，`ACCEPT` 的策略应声明 `actor = workspace.reviewer` 并引用该确认动作，流程须允许 `accept.reviewer`。发起人确认对应 `instance.owner` 与 `accept.owner`。两种策略都要求确认与当前候选完全绑定。`Accepted<T>` 的只读字段 `candidate` 为已接收的候选，后继可以用 `$approved.candidate.payload` 直接将审核通过的内容交给插件，这项读取需要 `read.review_subject`。

## 导入、导出与诊断

1. 导出读取完整的工作流源定义，用现有编译器验证，再写出规范化 `.orchflow`。导入先确定性解析成 `orchpact.v1` 源定义，再用同一编译器校验。两个方向都在离线环境工作。
2. 交换对象是可编译的完整应用。未接完线的草稿可继续在编辑器保存。缺少本地模型或插件实现不影响文件的静态验证。
3. 语法错误报告文件和从 1 开始的行列。类型、影响、边或候选契约错误由原编译器诊断。转换成功后才写入新的目标文件；已存在的目标路径报错。
4. 从画布导入时，作者提供新应用标识，可另外指定显示名称。通过编译后，宿主创建独立草稿。已占用的标识返回冲突。新副本保留工作流、端口、提示词与资源契约，获得自己的应用身份、试运行历史和发布版本。运行按本工作空间的实际绑定结算。
5. 画布导出的对象是作者选中的试运行。新试运行在创建实例的同一事务保存源码和编译程序。对于仅保存编译指令表的试运行记录，宿主用原指令还原工作流和具名连线。两种来源都重新编译并核对完整指令表与摘要，核对失败时报告错误。导出操作只读取选中记录的程序内容。命令行仍可直接读取作者指定的源文件。

在仓库根目录可执行以下命令。前两行以新的文件名写出，最后一行将可执行指令表写到标准输出。

```sh
uv run --frozen python -m orchpact export examples/meeting-actions/workflow.json -o meeting.orchflow
uv run --frozen python -m orchpact import meeting.orchflow -o meeting.imported.json
uv run --frozen python -m orchpact compile meeting.orchflow
```

## 独立 App 的文件打开契约

以下约定供实现独立 App 时使用。Orchpact 提供 CLI 解析与编译、Web 画布导入，以及宿主发布页打开。

| 用户动作 | App 负责的行为 |
| --- | --- |
| 双击文件或选择「打开」 | 通过 `.orchflow` 文件关联接收文档，读取文件头、解析并编译。成功后展示应用名、入口表单、可选格式与所需能力。打开文档只进行本地静态处理。 |
| 填写表单，点击「运行」 | 按当前输入对应的编译分区检查本地模型和插件绑定，展示缺少的接口及受影响选项。通过后以本地授权和预算创建新实例，冻结程序和绑定，再执行。 |
| 进入人工环节 | 按 `review.actions` 的字段和提交方式生成表单或明确的确认按钮；提交绑定到 `instance_id`、`wait_id`、`candidate_id`、`source_revision`、`payload_sha256`。从本地实例库恢复等待点。 |
| 收到交付 | 按声明的返回类型显示文本或候选；文件按 MIME 类型展示，由本地绑定的插件提供适用的预览和下载。 |
| 编辑、分享或发布 | 图和文本均转换为同一份源定义。文件可另存分享；工作空间发布继续使用作者明确选择的试运行快照。 |

验收以两个完整文档为准。会议应用应保留「提取 → 检查 → 返回或修订 → 复查」的具名数据连线。报告助手应保留一个主流程和两个子流程、文本和 Word 的条件资源、修订来源和精确候选确认。对于同一编译器，两份示例分别满足 `parse(render(source)) == source`，重新编译所得的整张指令表及摘要也与原件相同。[会议行动项提取器](../examples/meeting-actions/meeting-actions.orchflow) · [报告助手](../examples/report-assistant/report-assistant.orchflow)
