# 绘本讲解视频

上传一本 PDF 绘本或一组截图，可以得到带普通话旁白的 MP4 和逐页讲解稿。工作流把画面和可提取的文字一起交给工作空间模型，无字绘本也可以按画面讲述。[可导入的工作流](picturebook-video.orchflow) · [本地媒体插件](../../plugins/picturebook-media/)

## 在画布中使用

1. 在运行 Orchpact 的主机准备 FFmpeg（含 libx264 和 AAC）和普通话语音。macOS 使用系统的 `say`，Linux 使用带 `cmn` 语音的 `espeak-ng`。PDF 还需要 Poppler 的 `pdfinfo`、`pdftoppm`、`pdftotext`。macOS 可用系统 Vision 识字，Linux 可选装 Tesseract 与中文语言包。
2. 在仓库根目录构建并安装媒体插件和模型插件。宿主需要使用本次更新后的 Orchpact，以支持有序文件列表和图像输入。

   ```sh
   uv sync --frozen --inexact
   uv build --wheel plugins/text-model --out-dir artifacts/wheels
   uv run --no-sync python -m orchpact plugins install artifacts/wheels/orchpact_text_model-1.0.0-py3-none-any.whl
   uv build --wheel tests/fixtures/plugins/picturebook-media --out-dir artifacts/wheels
   uv run --no-sync python -m orchpact plugins install artifacts/wheels/orchpact_picturebook_media-1.0.0-py3-none-any.whl
   ```

3. 在「工作空间应用 → 从文件导入」选择 `picturebook-video.orchflow`，应用标识可填 `picturebook-video`。在「插件」中完成下表的媒体绑定。共享部署由有权管理工作空间资源的操作者绑定。

   | 资源别名 | 安装的插件 |
   | --- | --- |
   | `pages` | `picturebook-pages` |
   | `script_check` | `picturebook-script` |
   | `movie` | `picturebook-movie` |

4. 在「模型设置」选择支持多图输入、中文输出及 Chat Completions 消息格式的模型。保存连接后，在「插件」中将 `writer` 绑定到 `text-model` 并选择该连接修订。运行时书页 JPEG 和逐页提取文字会发送到这个工作空间端点。配音、动画和编码都在宿主完成。一次正常运行调用模型一次，实际费用取决于所配置的模型和页数。
5. 点击「编译校验 → 试运行」，选择一个 PDF，或多选 PNG/JPEG 截图。截图按文件名中的数字排序，提交前可在列表中调整。也可以上传只含截图的 ZIP/CBZ 文件，包内按文件名自然排序。完成后可播放视频，分别下载 MP4 和 UTF-8 文本。试运行快照可通过画布发布给读者。

## 画面与讲解

模型先看完整本书，再逐页写出可以直接朗读的中文，保留角色称呼和故事顺序。每段旁白与一个镜头对应。镜头可以推近、拉远或平移，也可以让原画指定区域的草叶轻摆、水面泛起涟漪。分镜还可以按画面添加雨、雪或萤火。视频根据实际语音时长换页，并留出短暂停顿。

如果模型漏页、打乱编号或给出无效镜头，工作流会停在「校正分镜后继续合成」。提示中包含具体问题和当前分镜稿。逐页修改后提交整份稿件即可继续，校正使用已有模型回执。

每次支持 1 至 32 页。单个上传文件至多 8 MiB，多张截图合计至多 20 MiB。视频最长 10 分钟，编码器按照旁白总时长调整分辨率和码率，以交付至多 8 MiB 的 MP4。长书可按章节运行。

## 离线验收

在仓库根目录执行。端到端测试使用隔离 PostgreSQL、本机模型传输替身、真实的本地配音和 FFmpeg。需要 PostgreSQL 工具可执行，或通过 `ORCHPACT_TEST_PG_IMAGE` 选择本机缓存的 PostgreSQL Docker 镜像。视频测试还需要 `ffprobe`。

```sh
uv run --no-sync python -m orchpact compile tests/fixtures/workflows/picturebook-video/picturebook-video.orchflow
ORCHPACT_REQUIRE_POSTGRES=1 uv run --no-sync python -m unittest discover -s tests -p 'test_picturebook_video.py'
PYTHONPATH=tests/fixtures/plugins/picturebook-media/src uv run --no-sync python -m unittest discover -s tests/fixtures/plugins/picturebook-media/tests
```
