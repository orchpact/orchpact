# 能力插件与工作流插件

## Python 能力包

每个能力包独立构建成 wheel，通过 `[project.entry-points."orchpact.plugins"]` 注册工厂，工厂返回 `orchpact.plugins.Plugin`。宿主安装可信 wheel 后，管理员在指定工作空间把一个入口绑定到一个资源别名。同一个能力可在不同别名下绑定不同配置。应用通过接口与端口声明所需能力。

| 契约 | 定义 | 例子 |
| --- | --- | --- |
| 安装输入 | `install_inputs` 声明字段类型、标签、是否必填、可选的默认值或选项。文件声明 MIME。管理员提交配置后由 `configure(config)` 验证，返回可调用的已配置处理器。 | 文本模型绑定工作空间已有的连接修订，Word 绑定带槽位的模板。 |
| 运行输入与输出 | `inputs`、`output`、`types` 声明数据契约，工作流的 `CALL` 连线按这些类型检查。在模型接口上，每个调用单独声明业务提示词和结果类型。 | 规则接收本次提交的文本，Word 接收本次稿件的标题和正文。 |
| 影响与恢复 | `effects` 指明该插件可能产生的影响，调用方必须声明允许这些影响。`recovery="replay_safe"` 是本地插件的默认值，表示可在事务回滚后重放。本地规则、Word 渲染、站内待办链接采用这种方式。`recovery="provider_receipt"` 须由支持持久回执的文本模型接口显式声明。| Word 需要 `plugin.word` 和 `artifact.create`。模型的外部结果不明时进入对账。 |

`plugins bind <入口> --workspace <工作空间> --as <别名> --config <私有 JSON 路径>` 验证安装输入。工作空间不同、接口不匹配、文件无效、参数名称混用，都会在绑定或编译时报告。已配置实现用 wheel 内容指纹和规范化配置摘要标识。旧配置可供固定了该修订的运行恢复，条件是同一工作空间仍授权相同别名和 wheel。目录响应展示安装字段描述和修订标识，导出的工作流保留接口需求。

| 首版能力 | 安装时 | 运行时 |
| --- | --- | --- |
| `text-model` | `connection` 引用当前工作空间的模型连接修订 | 调用节点声明提示词、业务参数与预期记录，模型插件提交请求并交回结果 |
| `nonempty-text` / `enum-text` | 可填写 `field` 为问题定位命名，默认 `value` | `value` 为待检文本；枚举检查还接收逐行排列的 `allowed`。返回 `FieldCheck`，`verdict` 为 `pass` 或 `needs_input`，`issues` 含字段和原因 |
| `local-inbox` | 为工作空间绑定渠道别名 | `AWAIT` 使用 `channel`，打开与等待和候选绑定的站内回执入口；执行核心持久化等待点并校验回执 |
| `word-template` | 绑定 `template` 文件，JSON 结构为 `{"template":{"media_type":"application/vnd.openxmlformats-officedocument.wordprocessingml.document","data":"<base64>"}}` | 接收非空 `title` 和 `body`，填充正文中的 `{{title}}` 和 `{{body}}`，输出带固定 MIME 的 DOCX 文件。绑定时检查两个槽位，支持同段落跨文字片段的占位符 |

## 从试运行导出可复用的子流程

在画布上选中一次试运行，使用“导出所选试运行”保存应用快照。下面以报告助手的出稿子流程为例，把已导出的 `report.orchflow` 提取成独立插件文件：

```sh
python -m orchpact export-plugin report.orchflow --workflow write@2 --package report-writing@1 --entry draft -o writing.orchflow
python -m orchpact plugins install-flow writing.orchflow --workspace team
```

`draft` 是调用方可见的入口。导出器携带它调用的私有子流程、提示词、端口类型及资源声明；工作空间授权和模型凭据留在各自部署。写入已有文件会报错。

## 用 .orchflow 封装子流程

一个文件声明一个应用或一个工作流库。库名与子流程均带整数版本。只可通过 `exports` 声明的名称从其他文件调用。以下是完整可编译的库文件 `text-kit.orchflow`。

```text
orchflow 1
plugin text-kit@1 { exports = { echo = return-text@1 } }

flow return-text@1 {
  inputs = { value = Text }
  output = Text
  effects = { allow = [read.args] }
  entry = done
  node done { RETURN $in.value }
}
```

应用文件 `memo.orchflow` 显式导入该版本和公开入口。可以给同一工作空间安装 `text-kit@2`，使用 `@1` 的调用继续使用原版。

```text
orchflow 1
app memo { entry = main@1 }
use echo@1 { package = text-kit@1 export = echo }

flow main@1 {
  inputs = { material = Text }
  output = Text
  effects = { allow = [read.args] }
  entry = enter
  node enter { CALL echo@1(value=$in.material) -> done(value=$out) }
  node done(value=Text) { RETURN $value }
}
```

可用以下命令在项目根目录验证本地文件，或登记到已初始化的工作空间。工作空间命令读取环境变量 `ORCHPACT_DATABASE_URL`。

```sh
uv run --frozen python -m orchpact compile memo.orchflow --library text-kit.orchflow
uv run --frozen python -m orchpact plugins install-flow text-kit.orchflow --workspace team
uv run --frozen python -m orchpact plugins list-flows --workspace team
uv run --frozen python -m orchpact compile memo.orchflow --workspace team
```

`--library` 可重复以提供完整的本地依赖集。使用工作空间注册表时按依赖顺序安装库。注册表中的版本不可覆盖，相同内容可重复安装。可在 `use` 块添加 `digest = "<list-flows 返回的 SHA-256>"` 显式核对内容。

链接器分别检查每个文件的声明并解析传递依赖，给库内流程、提示词和验收策略添加由版本内容决定的名称。类型和资源别名保留名义契约，同名时定义必须完全一致。引用方使用自定义端口类型时也应声明该类型。使用审核的多个文件必须约定相同的审核契约。链接完成后，普通编译器沿每一条调用边检查端口、影响和验收规则。

从画布的应用导入入口选择 `memo.orchflow` 时宿主使用当前工作空间的库。草稿保存已展开的可编辑定义，库内工作流成为普通子流程。选中试运行并导出时得到该次实际使用的完整源定义。可直接移到另一工作空间，目标环境只需为其原生能力建立本地绑定。安装工作流库仅解析声明数据，编译和执行沿用同一套五条指令。

也可以先建空白应用，在画布的工作流库列表中选择版本和公开入口，再接入输入输出。选择时核对包的内容摘要，放入草稿的是该入口用到的私有子流程、类型、提示词、审核规则和资源契约。重复选择相同入口会沿用已有定义。如果已在草稿中修改过同名定义，画布会显示冲突并保留修改。管理员可单独为资源别名建立本地绑定。
