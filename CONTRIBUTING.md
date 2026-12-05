# 参与贡献

源码位于 `src/orchpact`。使用 Python 3.11 或更高版本和 uv，在仓库根目录执行 `uv sync --frozen`。业务规则放在工作流定义里。修改执行行为时，检查工作空间隔离、快照和候选绑定。可能计费的调用还需保留原付款方、请求幂等和回执恢复。

## 本地验证

用隔离 PostgreSQL 和本机模型替身运行验收。准备 `initdb`、`pg_ctl`、`pg_dump` 和 `pg_restore`。如 PostgreSQL 工具未在系统路径，将其二进制目录加入 `PATH`。

```sh
ORCHPACT_REQUIRE_POSTGRES=1 uv run --frozen python -m unittest discover -s tests -p 'test_*.py'
```

如果使用已有本地 Docker 镜像，可设置 `ORCHPACT_TEST_PG_IMAGE=postgres:18-bookworm` 切换到一次性容器。源码中的应用流程与专用插件位于 `tests/fixtures`，产品插件在 `plugins`。

修改画布源码后，在 `frontend/` 执行 `npm ci`、`npm test`、`npm run build` 和 `npm run check`，将相应构建产物随源码一起提交。浏览器验收和插件测试使用一次性数据库及合成输入。[开发与验收](https://orchpact.github.io/docs/development/)

提交使用 Conventional Commits。保留第三方许可说明，确保凭据、用户内容、上传和运行状态留在版本控制之外。安全问题请使用[安全报告渠道](SECURITY.md)。
