# Orchpact HTTP 接口

这里记录当前本机画布和共享宿主使用的 HTTP 接口，供集成及排查请求。客户端按实际部署版本验证这些行为。读者接口固定到应用发布版 `/api/apps/{app}/v/{version}`。作者接口使用当前宿主的工作空间，内置应用前缀为 `/api`，作者自己的草稿前缀为 `/api/applications/{app}`。路径中的版本是发布记录里的正整数，`run` 是服务器返回的 UUID。工作流源格式另见 [OrchFlow 1](../spec/orchflow-v1.md)。

## HTTP 会话与请求

| 模式 | 作者端 | 读者端 |
| --- | --- | --- |
| 本机演示 | 画布只监听回环，使用宿主配置的一位作者。 | 打开发布页后获得浏览器 cookie。需要独立审核时，运维用 `identities link` 将浏览器登记到稳定账号，并用 `roles grant` 授权审核岗位。 |
| 共享宿主 | 在作者 HTTPS 主机兑换作者端一次性登录码，使用 `author` 或 `admin` 成员权限。 | 在读者 HTTPS 主机兑换读者端登录码。发起人和审核员均以稳定账号操作，审核岗位还须单独授权。 |

共享宿主的 `GET /login` 返回登录页，`POST /login` 接收 `application/x-www-form-urlencoded` 的 `code`、`next`。成功时以 HTTP 303 返回原发布页或入口，并设置本入口的 `Secure`、`HttpOnly` 会话 cookie。跨两个入口使用同一个账号时需要分别签发登录码。两侧的 `GET /healthz` 返回数据库和额度配置的就绪状态，无需登录。完整配置见 [共享工作空间部署](shared-host.md)。

业务 POST 使用 UTF-8 JSON。作者从画布 HTML 的 `canvas-token` meta 标签读取值并发送 `X-Canvas-Token`，读者从发布页的 `app-token` 标签读取值并发送 `X-App-Token`。这两种值用于当前宿主的写请求校验，共享模式还必须携带对应入口的会话 cookie，POST 的 `Origin` 必须与已配置 HTTPS 来源完全匹配。浏览器会自动发送 cookie 和来源。调用方只提交业务输入，身份、工作空间、操作渠道与模型配置由宿主决定。此接口使用宿主会话，程序化受信集成也可以由 Python 宿主向 `Executor` 提供已认证身份。

## 读者 API

以下路径以 `/api/apps/{app}/v/{version}` 开头。浏览器页面入口为 `GET /apps/{app}/v/{version}`。

| 方法和相对路径 | 请求与响应 |
| --- | --- |
| GET 根路径 | 返回 `app_id`、`version`、`program_sha256` 和该版表单。通用表单包含 `inputs`、所用 `types`、标签、动作，报告专用表单包含格式及其资源可用状态。 |
| GET `/me` | 返回当前 `actor_id` 及适用的登记状态。 |
| GET `/inbox` | 返回当前账号在此应用版本开放的审核待办 `items`。 |
| POST `/runs` | 请求为 `{ "inputs": {…}, "request_key": "…" }`。响应包含 `run_id` 及状态，等待时还可能返回候选、绑定和当前动作。离线启动可省略请求键，真实模型启动必须提供。 |
| GET `/runs/{run}` | 读取此版本中的运行、当前候选或最终结果。审核员的访问限于当前可处理任务。 |
| POST `/runs/{run}/actions` | 提交工作流声明的 `form` 动作。 |
| POST `/runs/{run}/confirm` | 提交工作流声明的 `explicit_confirmation` 动作。 |

### 输入值与文件

按表单声明发送全部必需输入。内联枚举只可选择声明的字符串，省略有默认值的内联枚举时由服务端填入默认值。具名枚举也发送其声明的字符串。记录使用 JSON 对象，字段集合必须与记录声明一致，并递归校验嵌套值。文件使用以下对象，`media_type` 要与类型的 `file_media` 匹配，`data` 为标准 Base64 编码的文件字节。文件值最少 1 字节，解码后最多 8 MiB。返回的文件载荷也使用此格式。

```json
{
  "media_type": "text/plain",
  "data": "SGVsbG8="
}
```

启动请求体最多 32 MiB，包含 JSON 与 Base64 编码开销。普通业务请求体最多 2 MiB。导入交换文件时，UTF-8 源文档最多 2 MiB，HTTP 层另给 JSON 转义预留空间。

### 候选、操作渠道和请求键

动作请求包含 `kind`、`binding`、`fields` 及 `request_key`。把当前响应中的 `binding` 原样提交，包含 `instance_id`、`wait_id`、`candidate_id`、`source_revision` 和 `payload_sha256`。没有输入字段的动作使用空对象 `{}`。通用流程按声明的渠道选择端点。报告专用页面使用 `/actions` 提交 `revise`，使用 `/confirm` 提交 `confirm`。浏览器 HTTP 只提供上述两种动作渠道。工作流中声明的 `interpreted_text` 需要宿主集成。

每个新命令生成自己的 `request_key` 字符串。传输失败或结果不明时，保留原键并重发相同命令。服务端核对命令内容与作用域，同键换输入、版本、候选、动作或渠道会被拒绝。新候选到达后，应重新读取其绑定。审核员只能处理当前角色获准的开放等待，发起人无法对自己的运行作独立审核。

对于已经确认失败的人工动作，重新发送原命令以取回 `failed_call_id`。随后可用新 `request_key`、相同候选、动作、字段和渠道，将原失败编号作为 `retry_failed` 提交。此前的成功模型步骤会复用回执，新的模型调用可能计费。通用工作流页面提供此操作。报告专用页面的修改重试需要通过 API。结果仍未知时，先由运维核对供应商记录。详见 [核对模型调用](../README.md#核对模型调用)。

## 作者工作台 API

下表中 `{base}` 为内置应用的 `/api`，或当前作者所有的草稿 `/api/applications/{app}`。只作用于作者自己试运行的路径还会核对应用与工作空间。

| 方法和路径 | 请求与响应 |
| --- | --- |
| GET `/api/applications` | 列出内置应用与当前作者的草稿。 |
| POST `/api/applications` | 以 `id`、`title` 创建空白应用，可指定 `input_name`、`input_label`。 |
| POST `/api/applications/import` | 以 `id`、`document` 导入 `.orchflow` 源字符串，可指定 `title`。 |
| POST `/api/applications/{app}/draft` | 以 `definition`、`revision` 保存草稿。成功返回新修订号。 |
| GET `{base}/workflow` | 返回源定义、资源目录、描述解析能力，草稿还含 `revision`。 |
| POST `{base}/compile` | 以 `definition` 编译，返回程序摘要和资源需求。 |
| POST `{base}/parse` | 以 `description`、`definition` 生成工作流草稿，接入真实模型时须提供 `request_key`。 |
| POST `{base}/runs` | 以 `definition`、`program_sha256`、`inputs` 启动试运行，接入真实模型时须提供 `request_key`。 |
| POST `{base}/runs/failed-start-inputs` | 以 `program_sha256`、`request_keys`（最多 32 项）查询已明确返回无效模型结果的试运行输入。 |
| GET `{base}/runs/{run}` | 读取试运行状态。 |
| POST `{base}/runs/{run}/actions` 或 `/confirm` | 按读者动作的相同格式操作试运行。 |
| GET `{base}/trials` | 返回 `runs`、`next_cursor`，支持 `limit`（1 至 100，默认 25）与 `cursor`。 |
| GET `{base}/trials/{run}/inputs` 或 `/nodes` | 读取冻结输入或模型节点列表。 |
| GET `{base}/runs/{run}/trace/{workflow}/{node}` | 读取该次试运行的节点调用记录。 |
| GET `{base}/trials/{run}/export` | 用 `document` 字符串返回快照的 `.orchflow` 文档。 |
| POST `{base}/trials/{run}/publish` | 提交 `program_sha256` 和 `confirmed: true`，发布已产生预览或已完成的试运行。 |
| GET `{base}/releases` | 列出应用的发布版本。 |
| POST `/api/releases` | 以内置应用的 `definition`、`program_sha256` 发布当前画布。作者草稿使用试运行发布入口。 |
| GET `{base}/model` 或 `{base}/plugins` | 查看模型配置摘要或插件目录。 |
| POST `{base}/model` | 使用 `endpoint`、`model` 设置模型，可提交 `api_key`。共享宿主要求管理员权限。 |
| POST `{base}/plugins/bind` | 以 `plugin_id`、`alias` 绑定已安装插件。共享宿主要求管理员权限。 |

## 响应与诊断

成功的业务请求返回 HTTP 200 和 JSON。常见错误响应带 `error`，执行错误还可能带 `code` 和 `failed_call_id`，编译诊断可带 `diagnostics`。共享登录失效返回 401，来源或操作权限不符可能返回 403。私有资源、错误版本或其他用户的运行通常返回 404。候选过期、幂等冲突或模型结果未知返回 409。请求过大返回 413，内容类型错误返回 415，类型或流程校验失败及实例预算用尽通常返回 422。工作空间累计额度用尽返回 429，所需的工作空间额度未配置时可返回 503。
