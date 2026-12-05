# Orchpact 浏览器组件

编辑器和应用运行页面来自两个独立的 JavaScript 入口。作者界面加载 `app.js`，使用者界面加载 `release.js`。浏览器根据已发布版本的输入类型、标签、展示声明和服务器实际提供的候选与动作绘制页面。两个界面继续使用各自的来源、身份会话和请求令牌。

## 安装与开发

在仓库根目录运行：

```sh
uv sync --frozen
uv pip install ./frontend
```

前端 wheel 包含可直接使用的 HTML、JS、CSS 和图标。构建 wheel 可以使用 `uv build --wheel frontend`。修改 React 源文件时在 `frontend/` 中执行 `npm ci`、`npm test`、`npm run build` 和 `npm run check`。本地调试可将 `ORCHPACT_FRONTEND_DIR` 指向 `frontend/src/orchpact_frontend/assets` 的绝对路径。服务按需查找前端包。独立安装的核心可以编译、执行、恢复工作流和提供 JSON API。

启动服务时省略 `--definition` 会进入工作空间应用目录，可创建空白应用或导入 `.orchflow`。作者在应用外观面板选择主题、布局和文本字段控件，保存后试运行并从记录确认发布。首次安装插件包后，在作者界面的工作空间插件面板选择资源别名、填写插件声明的绑定配置并保存。更新配置时重新提交该版本所需的全部配置。对文本模型，先保存工作空间连接，再选择要绑定的具体连接修订。

工作流库由操作者通过 `plugins install-flow` 安装到工作空间。作者打开「工作流库」，选择已安装版本的公开入口，可以只加入草稿、插入已有连线，也可以作为空白应用的第一个调用并返回结果。草稿保存具体实现的快照，仍需编译和试运行。对新增的调用，应核对节点端口以及调用流程允许的影响。

## 运行时展示声明

```orchflow
presentation {
  version = 1
  theme = contrast
  layout = columns
  fields = { title = line, body = multiline }
}
```

`theme` 可选 `default`（跟随系统）或 `contrast`，`layout` 可选 `stack` 或 `columns`。字段名称须对应入口的文本端口；枚举、记录与文件控件由类型决定。切换主题可在当前表单或审核任务中即时完成。发布保存选定试运行的展示声明；展示有所变化会形成独立发布版本，单独修改展示可保持同一指令摘要。客户端通过 `GET /api/apps/{id}/v/{version}` 取得可渲染的合同，以及各输入分支缺少的资源。操作权限、可用事件、候选绑定与幂等性均由服务端检验。

## 独立 API 客户端

共享部署中以操作者分配的对应来源登录码向该来源 `POST /login` 提交表单字段 `code` 与 `next=/`，携带正确的 `Origin` 并保存响应的安全 cookie。随后在该来源调用 `GET /api/session` 读取 `token` 和 `surface`。向作者服务发起写请求时设置 `X-Canvas-Token`，向应用服务发起写请求时设置 `X-App-Token`，附上同来源 cookie、Origin 和 JSON 请求体。测试用本机应用服务的 `/api/session` 会发放本机读者 cookie。应用服务提供的路由仅限已发布版本。
