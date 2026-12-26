# 用清单核对本地音乐

[返回首页](../README.md) · [设置 Primuse](primuse.md) · [下载示例 CSV](../examples/catalog.csv)

只想播放已有音乐，直接看 Primuse 教程即可。这里的脚本适合需要盘点文件、对照收藏清单或批量生成歌单的人。所有命令都在仓库根目录执行，工具按自身所在位置定位曲库。

## 1. 准备环境

以 macOS、Python 3.12 和 [uv](https://docs.astral.sh/uv/) 为例。已有环境可以复用。使用 Homebrew 的新用户可先运行 `brew install uv ffmpeg`。FFmpeg 包提供 `ffmpeg` 和 `ffprobe`。

```sh
mkdir -p Library Archive Inbox Playlists
uv venv --python 3.12 .venv
.venv/bin/python -B tools/music.py --help
```

离线扫描、按清单生成歌单和基本入库可用标准库与 FFmpeg 运行。需要繁简转换、完整测试或联网组件时，再安装[锁定的依赖](../requirements.txt)。这些版本在 macOS 上使用，其他平台的二进制包可用性可能不同。

```sh
uv pip install --python .venv/bin/python -r requirements.txt
uv pip check --python .venv/bin/python
.venv/bin/python -B -m unittest discover -s tests
```

## 2. 用虚构数据试跑

**仅在没有原清单的新仓库中复制示例。** 根目录须恰好有一份名为 `QQ音乐歌单*.csv` 的 UTF-8 文件，保留表头和至少一行数据。工具不需要登录 QQ 音乐。其他来源的清单也可以整理成相同列格式。

```sh
cp -n examples/catalog.csv QQ音乐歌单_示例.csv
.venv/bin/python -B tools/music.py scan
.venv/bin/python -B tools/music.py playlists
```

在空库里应看到 **3 行、2 个歌曲链接、2 首缺失、0 个已关联播放文件**。「清晨」同时属于通勤和周末，两个歌单的预览都应为 0 首。只要没加 `--apply`，预览不会写入 M3U8。

换用真实数据时，直接编辑根目录的示例副本，或先将它移出根目录。请把私人数据留在根目录的清单里，`examples/catalog.csv` 是公开文件。

| 列 | 如何填写 |
| --- | --- |
| 歌单、序号 | 每个收藏位置一行。序号填整数，按升序排列 |
| 歌名、歌手、专辑 | 保留原名和版本信息，例如现场、指弹。同名不同录音要分开 |
| 歌曲链接 | 每个录音使用稳定、非空的唯一链接。同一录音跨歌单复用链接、曲目信息、状态和路径 |
| 也在这些歌单 | 供阅读。实际归属由各行的「歌单」决定 |
| 入库状态 | 未找到填「缺失」，尚待确认填「待核版」，确认后填「已有」，明确跳过填「不收录」 |
| 播放文件相对路径 | 已有文件填如 `Library/示例乐队/第一张专辑/01 - 清晨.m4a`，使用正斜杠。缺失时留空 |
| 播放版格式、平均码率 (kbps)、采样率 (Hz)、版本说明 | 保留这些列，初始可留空。入库时写入实测值及说明 |

## 3. 读懂核对报告

`scan` 离线检查 `Library/` 和 `Archive/`，不处理 `Inbox/`。首次扫描用 ffprobe 读标签、FFmpeg 解码首条音轨，较大的库需要一些时间。后续复用 `logs/inventory-v1.json`。需要完整复核可运行 `.venv/bin/python -B tools/music.py scan --refresh`。

输出首行是本次 `logs/scan-*/` 目录。退出码 0 表示完成，1 表示执行失败，2 表示扫描有缺口。先确认 `统计.json` 中「扫描完整」为真且「问题」为空，再看以下报告。

| 文件 | 重点 |
| --- | --- |
| `全部曲目.csv`、`重复引用.csv` | 按歌曲链接汇总状态，保留跨歌单引用和序号 |
| `缺失.csv`、`待核版.csv` | 区分尚未找到、路径失效、版本存疑和记录冲突。「不收录」不会列入缺失 |
| `文件盘点.csv`、`相同音频.csv` | 检查标签、编码、时长、采样率、声道和解码摘要 |

已确认、路径有效且能解码的播放文件才计入「已有」。只有归档、歌名相同或存在外部链接都不足以确认版本。解码一致分组只供复核，转码、剪辑或音量变化会影响比对。扫描只写报告和缓存，不改清单、歌单和音频。

## 4. 预览入库，再执行

把有权使用的本地音频放进 `Inbox/` 顶层，先核对内嵌曲名、艺人、专辑和实际版本。已在 `Library/` 里的文件可直接在清单填写已确认的状态和路径，无需再移动。

```sh
.venv/bin/python -B tools/music.py import
```

检查本次 `logs/import-*/` 中的 `入库方案.csv` 和 `入库问题.csv`，仅在有对应记录时生成。工具根据标签匹配清单，按艺人、专辑和曲序规划路径。当前面向有损播放版，优先 256–340 kbps，允许部分区间外的有损文件通过 96–400 kbps 的复核。无损原件请另行管理。

### 可选的入库标签检查

安装锁定依赖后，可在根目录保存仅供本机使用的 `import-tags.local.json`。没有配置时，入库工具沿用原标签。以下示例将英语代码统一为自定显示名，并接受无语言的独奏录音。

```json
{
  "languages": {"eng": "英文", "en": "英文"},
  "genres": ["独奏"],
  "overrides": {}
}
```

`languages` 的目标值也会直接通过。没有语言时，只有 `genres` 中确认过的流派可直接通过。含糊或缺失的分类会进入问题报告，保留在 Inbox。核实后可在 `overrides` 用报告中的完整文件 SHA-256 作键，值如 `{"language": "英文"}` 或 `{"language": "", "genre": "独奏"}`。省略字段保留其原有处理方式，空字符串明确清除该字段。不要按歌名或艺人推断语言。

预览会列出原值、目标值和写入计划。`--apply` 对需要修改的 MP3、M4A 和 Ogg 文件先写临时副本，回读语言、流派及其他标签，并比对解码音频。验证不通过时停止移动。MP3 用 TLAN 和 TCON，M4A 用 iTunes 自由格式 LANGUAGE 和 ©gen，Ogg 用 LANGUAGE 和 GENRE。ID3v2.3 规定 TLAN 使用三字母语言代码，中文显示名适用于已验证按文本匹配的播放器，其他播放器的支持可能不同。

### 执行入库

**先备份原文件、清单和歌单。** 确认目标路径、录音版本和同链接的所有行都正确后，再运行下列命令。`--apply` 会重新计算方案，存在问题项时仍可能处理其余可入库文件。整批操作没有自动回滚。

```sh
.venv/bin/python -B tools/music.py import --apply
.venv/bin/python -B tools/music.py scan
.venv/bin/python -B tools/music.py playlists
```

入库会移动音频和同名歌词，回填 CSV，并更新已有 M3U8 中对应的 `../Inbox/` 引用。复核扫描结果和歌单预览的「已覆盖」「未分组」「未入库」后，再写出歌单。

```sh
.venv/bin/python -B tools/music.py playlists --apply
```

工具在 `Playlists/` 下生成 UTF-8 歌单，路径相对歌单文件，例如 `../Library/示例乐队/第一张专辑/01 - 清晨.m4a`。每份歌单内按路径去重，跨歌单保留。扫描异常或「已有」路径失效会停止写入。**同名目标会被替换，包括只有表头的空歌单**，其他自建歌单不会自动删除。生成后按 [Primuse 教程](primuse.md) 导入并检查匹配结果。

## 5. 可选的歌单分组

默认每个 CSV 歌单生成一份同名 M3U8。要合并或改名，在根目录新建仅供本机使用的 `playlists.local.json`。例如将两个示例歌单合并为「日常」，并另外保留「周末」。

```json
{
  "sources": {
    "日常": ["通勤", "周末"],
    "周末": ["周末"]
  }
}
```

配置后只生成左边列出的目标，依次追加右边各来源的曲目。歌单名使用普通文件名，避免斜杠、冒号、隐藏文件名及仅大小写不同的重名。修改规则后先预览，旧名称对应的文件需自行核对。

若要拆分器乐收藏，可加 `"split_instrumental": true`，并同时为「吉他」和「轻音乐」配置相同的来源数组，例如 `["纯音乐", "指弹选集"]`。此模式把「纯音乐」按曲名和艺人分类，其他列入这两个数组的来源视为吉他合集，明确标注的钢琴独奏优先归轻音乐。还会追加清单外可识别的吉他和钢琴独奏。用 `"guitar_exceptions": [["示例艺人", "示例曲名"]]` 可指定跟随吉他合集的例外。

## 6. 联网范围

日常扫描、入库和生成歌单均不需要联网。以下功能需要完整依赖。

- `.venv/bin/python -B tools/music.py check-musicdl` 仅用 Wikimedia Commons 的 [CC0 测试音](https://commons.wikimedia.org/wiki/File:440_Sine_wave.ogg) 检验依赖、传输与解码，完成后清理样本。
- `fetch` 读取最近一次扫描的缺失清单。**即使使用 `--dry-run` 也会向第三方服务发送搜索词**。仅用于有明确获取授权的内容，遵守服务条款。默认会尝试获取候选并校验，合格文件进入 `Inbox/`，结果写在 `logs/fetch-*/下载结果.csv`。版本和来源仍需人工确认。可用 `.venv/bin/python -B tools/music.py fetch --help` 查看筛选参数。

报告可能包含完整曲目、路径和搜索结果。清理旧报告时可保留最近一次完整扫描、仍在核对的入库记录和扫描缓存。不要把含有个人信息的报告原样附到公开 Issue。
