# 共享工作空间部署

共享宿主用专用 PostgreSQL 保存运行、发布、账户、会话和模型回执。每个运行进程服务一个工作空间，分别在回环地址监听作者工作台和读者应用。用同一台主机上的 HTTPS 反向代理连接两个入口，给它们配置不同的主机名。已发布应用链接使用配置的读者来源。

本机演示由 `examples/report-assistant/canvas.py` 启动，使用固定作者身份并支持离线模型替身。共享宿主由 `python -m orchpact serve` 启动，要求稳定成员账号和真实模型配置，纯数据流程可在无模型时运行。作者、读者与操作渠道的 HTTP 约定见 [HTTP 接口](http-api.md)。

## 启动

从仓库根目录运行 `uv sync --frozen`。为服务进程设置 `ORCHPACT_DATABASE_URL` 和 `ORCHPACT_MODEL_SECRET_DIR`。前者指向专用持久数据库，后者是由服务账户独占、权限为 0700 的密钥目录绝对路径。使用私有环境配置提供数据库连接串。模型密钥配置后作为独立私有文件保存。

```sh
uv run --frozen python -m orchpact host init
uv run --frozen python -m orchpact host quota set --workspace team --credits 1000
uv run --frozen python -m orchpact host members grant --workspace team --principal editor01 --role admin
uv run --frozen python -m orchpact serve \
  --definition examples/report-assistant/report-assistant.orchflow --workspace team \
  --author-origin https://author.example.org --app-origin https://apps.example.org
```

将 `author.example.org` 代理至 `127.0.0.1:8765`，将 `apps.example.org` 代理至 `127.0.0.1:8766`。如需调整上游端口，使用 `--author-port` 和 `--app-port`。代理应保留客户端的 `Host` 和 `Origin`，由代理终止 HTTPS。每个 HTTPS 虚拟主机可按以下 Nginx 片段配置，并填写对应的本机上游端口。

```nginx
location / {
    client_max_body_size 32m;
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $http_host;
    proxy_read_timeout 180s;
}
```

使用两侧 HTTPS 的 `/healthz` 检查就绪，返回 200 表示数据库可查询且工作空间已设置额度。完整验收还需在作者和读者入口分别登录，验证所需模型、插件、发布和审核。共享部署由管理员在作者工作台保存实际模型配置，Word 导出还需要安装并绑定兼容插件。

`host init` 和 `serve` 都会执行幂等的数据库初始化 DDL。当前部署示例使用专用数据库及具备这些权限的连接。维护已有库时，先用配对备份恢复一个隔离副本，再验证待审实例、旧发布和模型回执。

## 成员与浏览器会话

在受信宿主终端维护成员。使用能代表组织中唯一人员的稳定账号标识。

| 权限 | 可操作的入口 |
| --- | --- |
| `reader` | 使用工作空间的发布应用、查看自己的运行。获得工作流声明的审核角色后，还可处理对应待办。 |
| `author` | 具备读者权限，另可创建自己的草稿、试运行并发布。 |
| `admin` | 具备作者权限，另可在工作台配置模型及绑定插件。成员、会话和额度由受信宿主 CLI 管理。 |

```sh
uv run --frozen python -m orchpact host members grant --workspace team --principal staff02 --role reader
uv run --frozen python -m orchpact roles grant --workspace team --actor account:staff02 --role recovery_reviewer
uv run --frozen python -m orchpact host sessions issue --workspace team --principal editor01 --surface author
uv run --frozen python -m orchpact host sessions issue --workspace team --principal staff02 --surface app
```

管理员通过私密渠道将一次性登录码交给对应成员。作者打开作者工作台，读者打开管理员提供的已发布应用链接，按页面提示登录。登录码 15 分钟内有效且仅能使用一次，签发时固定入口类型。浏览器会话为 12 小时。每台浏览器、每个入口分别领取登录码。作者在读者端验收发布版时，也需要签发该账号的 `--surface app` 登录码。运行归属和独立审核规则按稳定账号执行。保留签发输出中的 `session_id` 以便撤销。将登录码当作临时凭据，避免保存到仓库或日志。

```sh
uv run --frozen python -m orchpact host sessions revoke --workspace team --session-id SESSION_UUID
uv run --frozen python -m orchpact host members revoke --workspace team --principal staff02
uv run --frozen python -m orchpact host sessions revoke-all --workspace team
```

撤销从下一次请求生效。成员撤销及权限变更会作废该成员名下的会话和未使用登录码。移除成员时一并撤销其工作流审核角色。管理员可在恢复旧备份后撤销整个工作空间的会话，再按当前组织名单授权并重新签发登录码。

## 模型额度与恢复

`host quota show --workspace team` 显示累计上限和已预留单位。每次真实模型调用预留一单位，涵盖作者自然语言解析、试运行及读者运行。并发请求共享同一个累计额度，已登记回执可重放。结果未知或已返回无效结果的请求仍计入用量，确认未执行的请求释放单位。单实例的工作流预算仍独立生效。用 `host quota set` 调整累计上限，额度为 0 时停止新增模型调用。供应商实际资费由其账户结算。

配对备份前先在反向代理或运维入口移开流量，确认处理中的请求结束。恢复后核对备份点之后的付费调用和授权变更，撤销旧会话，再给当前成员签发新码。供应商核对和恢复演练见 [核对模型调用](../README.md#核对模型调用) · [配对备份与恢复演练](../README.md#配对备份与恢复演练)。

共享宿主的运行归属使用 `account:<principal>`。本机普通运行的浏览器身份与共享成员身份各自保留，切换模式会建立新会话。当前仓库没有覆盖旧数据库版本升级或批量转换本机浏览器运行归属的验收。保留原环境运行需要继续审阅的旧实例，待隔离验证后再选择数据迁移方案。
