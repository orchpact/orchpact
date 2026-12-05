# Word 文档插件

`orchpact-word-export` 是独立的 Python 发行包。两个入口都接收非空文本 `title`、`body`，返回带 DOCX MIME 和文件字节的 `Docx`。预览读取生成时保存的文件。

| 工作空间入口 | 接口 | 配置 |
| --- | --- | --- |
| `word-template` | `document.word.template@1` | 安装配置 `template` 提供 DOCX 的 `media_type` 和 base64 编码的 `data`。主文档正文或表格段落需包含 `{{title}}` 和 `{{body}}`。绑定时校验槽位。 |
| `word-export` | `document.word.render@1` | 可零配置。生成首段为标题、正文分段的通用文档。 |

在仓库根目录执行 `uv build --wheel plugins/word-export --out-dir artifacts/wheels`。将 wheel 安装至宿主的 Python 环境后，为报告助手所在工作空间把 `word` 别名绑定到 `word-template`，同时选择模板。更换模板会产生新的配置修订。

这个插件使用 Python 标准库在本地处理 Office Open XML。运行时输入、恢复方式与工作流库用法见[插件契约](../README.md)。
