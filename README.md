# Orchpact

Orchpact 是可自托管的工作流运行时。它编译 OrchFlow 定义，将程序、执行进度、候选与调用回执保存到 PostgreSQL。作者可以在画布试运行并发布固定版本，读者可以启动运行、请求修订和确认交付。

## 安装与验证

准备 Python 3.11 或更高版本及 uv，在仓库根目录执行：

```sh
uv sync --frozen
uv run --frozen python -m orchpact compile examples/report-assistant/report-assistant.orchflow
```

编译成功时输出 `orchpact.ir.v1` JSON。安装依赖后即可离线编译。启动本机画布并完成首次交付的步骤见 [安装与首次交付](https://orchpact.github.io/docs/getting-started/)。

## 文档

官网维护工作流教程、接口规范、运维手册和项目规划。 [官方文档](https://orchpact.github.io/docs/) · [项目规划](https://orchpact.github.io/docs/roadmap/)

## 示例

- [报告助手](examples/report-assistant/report-assistant.orchflow)生成文本或 Word，支持预览、修订和确认。
- [会议行动项提取器](examples/meeting-actions/README.md)检查负责人的登记情况，并在缺项时要求补充。
- [DOC-08 补件与独立审核](examples/doc08-review/README.md)演示补交、退回重审及经批准后的 Word 交付。

源码位于 `src/orchpact`。本地测试及提交约定见 [贡献指南](CONTRIBUTING.md)。疑似漏洞请按 [安全报告](SECURITY.md) 私下联系维护者。
