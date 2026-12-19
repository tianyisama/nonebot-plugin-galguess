<div align="center">
  <a href="https://v2.nonebot.dev/store"><img src="https://github.com/A-kirami/nonebot-plugin-template/blob/resources/nbp_logo.png" width="180" height="180" alt="NoneBotPluginLogo"></a>
  <br>
  <p><img src="https://github.com/A-kirami/nonebot-plugin-template/blob/resources/NoneBotPlugin.svg" width="240" alt="NoneBotPluginText"></p>
</div>

<div align="center">

# nonebot-plugin-galguess

_✨ 基于本地 VNDB / Bangumi 题库的跨平台多人 GalGame 角色猜谜插件 ✨_

<img src="https://img.shields.io/badge/nonebot-2.4.2+-red.svg" alt="NoneBot 2.4.2+">
<img src="https://img.shields.io/badge/python-3.10+-blue.svg" alt="Python 3.10+">
<img src="https://img.shields.io/badge/alconna-0.62-brightgreen.svg" alt="Alconna">

</div>

## 📖 简介

`nonebot-plugin-galguess` 是一款面向 NoneBot2 的 GalGame 角色猜谜游戏插件。插件整合了 VNDB 与 Bangumi 的作品及角色数据，支持按会社分组出题、多人实时抢答、错误线索提示以及自动谜底结算，并基于 `nonebot-plugin-alconna` 提供跨平台消息适配。

---

## 💿 安装

> **环境要求**：Python `>= 3.10`，NoneBot2 `>= 2.4.2`。
> 插件依赖 `nonebot-plugin-alconna`、`nonebot-plugin-waiter` 和 `nonebot-plugin-localstore`，通过包管理器安装时会自动拉取。

<details open>
<summary>使用 nb-cli 安装（推荐）</summary>

在 NoneBot2 机器人项目根目录下运行：

```bash
nb plugin install nonebot-plugin-galguess
```

</details>

<details>
<summary>使用 pip 安装（PyPI / GitHub / Wheel）</summary>

通过 PyPI 安装：

```bash
pip install nonebot-plugin-galguess
```

也可直接从 GitHub 仓库或本地 Release `.whl` 包安装：

```bash
pip install git+https://github.com/tianyisama/nonebot-plugin-galguess.git
# 或安装下载的 wheel 文件
pip install nonebot_plugin_galguess-0.5.0-py3-none-any.whl
```
安装完成后，在机器人项目的 `pyproject.toml` 中的 `[tool.nonebot]` 节点添加插件：

```toml
plugins = ["nonebot_plugin_galguess"]
```
或在 `bot.py` 中手动加载：

```python
nonebot.load_plugin("nonebot_plugin_galguess")
```
</details>

---

## 📦 题库资源准备

普通用户**无需手动构建题库**，启动机器人后插件会自动完成资源准备：

1. **自动下载与校验**：NoneBot 启动时，插件会在后台检查 localstore 分配的插件数据目录。如本地缺少数据库或图片文件，将依据默认清单从 GitHub Release 自动分片下载运行资源（核心数据库与角色立绘总计约 **760 MiB**）。
2. **断点续传与按需修复**：下载的资源包与解包文件采用 SHA-256 校验，网络中断后重启可自动断点续传；若日后个别图片损坏或缺失，仅重新下载对应分片。若数据库文件损坏，修复前会自动备份至插件数据目录下的 `backups/resource-repair/`。
3. **首次下载提示**：后台下载尚未完成时，触发猜角色指令会提示「资源正在后台检查或下载，请稍后再试」；若准备失败，控制台会记录错误日志并提示排查。资源就绪后无需重启，直接再次发送指令即可游玩。

数据和缓存路径由 [localstore](https://github.com/nonebot/plugin-localstore) 管理。可在启动前用 `nb localstore` 查看根目录，默认插件子目录名为 `nonebot_plugin_galguess`。使用 `LOCALSTORE_USE_CWD=true` 时，默认分别为 `data/nonebot_plugin_galguess/` 和 `cache/nonebot_plugin_galguess/`。

> 若部署环境访问 GitHub Release 较慢，可自行托管完整的运行资源目录与清单文件，并通过 `.env` 中的 `GALGUESS_RESOURCE_MANIFEST_URL` 指定自定义清单地址。

---

## ⚙️ 配置

在 NoneBot2 项目的 `.env`（或 `.env.*`）文件中按需添加以下配置项。**所有配置均有合理默认值，不配置即可直接运行。**


| 配置项                           |  类型  |                                                      默认值                                                      |  取值范围  | 说明                                               |
| :------------------------------- | :-----: | :---------------------------------------------------------------------------------------------------------------: | :---------: | :------------------------------------------------- |
| `GALGUESS_RESOURCE_MANIFEST_URL` |  `str`  | [默认清单](https://github.com/tianyisama/nonebot-plugin-galguess/releases/download/data-2026.12.06/manifest.json) |  HTTPS URL  | 启动时自动下载与修复运行资源的清单地址             |
| `GALGUESS_TIMEOUT`               | `float` |                                                       `60`                                                       | `(0, 600]` | 每局猜题的倒计时时长（秒）                         |
| `GALGUESS_SELECTION_TIMEOUT`     | `float` |                                                       `30`                                                       | `(0, 600]` | 打开会社菜单后，发起者选择会社的限时（秒）         |
| `GALGUESS_MAX_GUESSES`           |  `int`  |                                                        `5`                                                        |  `[1, 20]`  | 每局允许累计猜错的最大次数，达到上限后公布谜底     |
| `GALGUESS_BLUR_RADIUS`           | `float` |                                                       `12`                                                       | `(0, 100]` | 开局展示图片的高斯模糊半径，数值越大画面越模糊     |
| `GALGUESS_SEND_TIMEOUT`          | `float` |                                                       `15`                                                       |  `(0, 60]`  | 单次发送消息、图片或合并转发的超时时间（秒）       |
| `GALGUESS_SUMMARY_LENGTH`        |  `int`  |                                                       `800`                                                       | `[1, 3000]` | 谜底中作品简介的最大显示字数，超出部分以省略号截断 |

### `.env` 配置示例

```dotenv
GALGUESS_TIMEOUT=60
GALGUESS_SELECTION_TIMEOUT=30
GALGUESS_MAX_GUESSES=5
GALGUESS_BLUR_RADIUS=12
GALGUESS_SEND_TIMEOUT=15
GALGUESS_SUMMARY_LENGTH=800

# 可选：自定义运行资源清单地址（如无自托管镜像可保持注释）
# GALGUESS_RESOURCE_MANIFEST_URL=https://github.com/tianyisama/nonebot-plugin-galguess/releases/download/data-2026.12.06/manifest.json

# 可选：仅在手动运行 galguess-sync --bangumi 同步数据时需要，日常运行插件无需配置
# BANGUMI_TOKEN=
```
---

## 🎮 使用说明

### 指令一览

> **注意**：本插件所有指令均固定以 `/` 开头，**不受 NoneBot 全局 `COMMAND_START` 配置影响**。常规平台（如 OneBot、Telegram）均无需 `@` 机器人；QQ 官方机器人群聊按平台规则需 `@机器人` 或点击消息下方的快捷按钮触发。


| 指令                       |  权限  |    范围    | 说明                                                                   |
| :------------------------- | :----: | :---------: | :--------------------------------------------------------------------- |
| `/猜角色`                  | 所有人 | 群聊 / 私聊 | 查看「普通组」会社菜单（2 张图片），选定后开局                         |
| `/猜角色 [ID或会社名]`     | 所有人 | 群聊 / 私聊 | 跳过菜单，直接使用指定普通组会社开局（如`/猜角色1`、`/猜角色 柚子社`） |
| `/猜小众角色`              | 所有人 | 群聊 / 私聊 | 查看「小众组」会社菜单（2 张图片），选定后开局                         |
| `/猜小众角色 [ID或会社名]` | 所有人 | 群聊 / 私聊 | 跳过菜单，直接使用指定小众组会社开局（如`/猜小众角色1`）               |
| `/ID` 或 `/会社名`         | 发起者 | 选会社阶段 | 在菜单有效期内选择目标会社（如`/1`、`/Yuzusoft`）                      |
| `/角色名`                  | 所有人 |  猜题阶段  | 提交猜测的角色名称（如`/朝武芳乃`、`/芳乃`）                           |

> 指令与参数之间的空格可有可无，`/猜角色1` 与 `/猜角色 1` 效果一致。

### 玩法流程

1. **选择会社**：发送 `/猜角色` 或 `/猜小众角色` 获取两张会社列表图。由**发起者本人**在规定时间（默认 30 秒）内发送图中的 `/ID` 或 `/会社名` 即可开始（若名称存在重名，机器人会列出候选项并提示改用 ID）。熟悉目标会社时，也可以直接发送 `/猜角色1` 或 `/猜角色 会社名` 一步开局。
2. **看图抢答**：开局后，机器人会发送一张经过高斯模糊处理的角色立绘，聊天中的所有成员均可通过发送 `/角色名` 参与抢答。
3. **线索提示**：每当有人猜错，机器人会回复当前错误计数（如 `猜错了！(1/5)`），并附带一张从原图随机截取的清晰局部图作为额外提示。
4. **公布谜底**：当有成员答对、累计猜错达到上限或本局倒计时结束时，游戏自动结束并公布谜底，展示角色全名、出自作品、清晰原图、作品简介与 VNDB 详情链接。

### 会社分组与判定规则

- **会社分组标准**（按 VNDB 日本商业开发会社的完整日文原版作品统计，两个分组互不重叠，ID 均从 `1` 开始编号）：
  - **普通组（`/猜角色`）**：至少有一部作品在 VNDB 上达到 **1,000 人**评分的会社（默认题库收录 145 家）。
  - **小众组（`/猜小众角色`）**：至少有一部作品达到 **500 人**评分，且没有任何作品达到 **1,000 人**评分的会社（默认题库收录 108 家）。
  - 选定会社后，出题池包含该会社在当前题库中的**全部可用作品与全部可用角色**。
- **角色名称判定规则**：
  - 支持角色的简体中文名、繁体中文名、日文原名、罗马字/英文名及收录的常见别名。
  - 自动进行繁简转换、全半角统一，并忽略英文字母大小写、空格及标点符号。
  - 支持精确匹配完整名称或别名（包括单字名/单字别名），同时支持至少包含 **2 个有效字符** 的连续片段匹配（例如角色名为「朝武芳乃」时，发送 `/芳乃` 即可判定答对）。
  - 为保证公平与准确，不支持错别字容错或读音/谐音猜测。
- **会话占用规则**：
  - 同一群聊内同时只能进行一局游戏（普通组、小众组以及选会社、猜题阶段共用同一占用）。
  - 不同群聊之间、不同私聊用户之间相互独立，可同时进行多局游戏。

---

## 🌐 平台适配说明

插件通过 `nonebot-plugin-alconna` 的通用消息层实现多平台支持，并针对主流适配器做了专项体验优化：


| 适配器 / 平台                            | 消息与交互表现                                                                                                                                                                                                                    | 注意事项                                                |
| :--------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------ |
| **OneBot V11**                           | 谜底优先通过**合并转发**（群聊/私聊）发送，避免长篇作品简介刷屏；若协议端合并转发失败，自动降级为「原图 + 简短谜底与链接」或纯文本                                                                                                | 菜单两张图片合并在同一条消息中发送，防止刷屏与乱序      |
| **QQ 官方机器人** (`nonebot-adapter-qq`) | 在 QQ 群聊与单聊中自动使用**原生 Markdown** 与**交互式指令按钮**（菜单提供「选择会社id」，猜题提供「填角色 / 再猜一次」，结算提供「再来一次 / 猜其他会社 / 切换分组」）；菜单图片素材自动缓存复用，临时游戏图片发送后自动清理回收 | 需机器人已开通 QQ 官方原生 Markdown 及自定义按钮权限    |
| **其他平台**（如 Telegram 等）           | 优先尝试通用合并转发；不支持合并转发的平台自动回退为「原图 + 角色名 + 出自作品 + VNDB 链接」，不会直接展开长简介刷屏                                                                                                              | 依赖对应适配器对`nonebot-plugin-alconna` 的基础消息支持 |

---

## 🛠️ 进阶：自建与维护题库（可选）

对于绝大多数用户，直接使用启动时自动下载的运行资源即可。若你需要自定义补充作品、修改角色译名，或从上游源自行构建与分发题库，插件一并安装了以下命令行工具：

独立命令行工具通过 `--data-dir` 指定工作目录，以下示例使用 `data/galguess`。如需操作机器人使用的题库，请将该参数指向 localstore 的插件数据目录。

<details>
<summary>展开查看命令行工具与自定义译名说明</summary>

### 1. 按作品增量同步：`galguess-sync`

通过 VNDB API（可选联动 Bangumi API）按指定作品 ID 或投票排名同步题库：

```bash
# 按 VNDB 作品 ID 同步，并联动 Bangumi 补全中文信息与自定义译名覆盖
galguess-sync --vn v16044 v19073 v22230 --bangumi --overrides examples/overrides.json

# 按投票人数同步前 50 部日语作品
galguess-sync --top 50 --bangumi --data-dir data/galguess
```
常用参数：`--data-dir`（数据目录）、`--bangumi`（启用 Bangumi 中文补全，可在 `.env` 中配置 `BANGUMI_TOKEN`）、`--overrides`（自定义译名与映射 JSON，格式参考 [examples/overrides.json](examples/overrides.json)）、`--all-roles`（包含配角，默认仅主角与主要角色）、`--max-image-score`（图片分级上限，默认 `0.4`，范围 `0–2`）、`--delay`（请求间隔秒数，默认 `1.6`）。

注:`galguess-sync` 会重建指定作品的角色关联,默认参数会排除配角,保留配角时需要添加 `--all-roles`

### 2. 全量离线构建：`galguess-bulk`

下载 VNDB 与 Bangumi 官方全量归档并离线构建完整题库（支持自动调用 `rsync` 或 HTTPS 增量同步全部角色立绘）：

```bash
galguess-bulk --data-dir data/galguess
```
支持 `--skip-download`（复用已下载归档）、`--skip-images`（复用已有图片）、`--metadata-only`（仅构建源目录与跨库映射）、`--rsync`（指定 `rsync` 路径）、`--overrides`、`--all-roles`、`--max-image-score`。

### 3. 旧题库中文名修补：`galguess-repair-names`(完整源库专用)

针对早期版本自行构建的本地题库，在不改变原有角色池、作品、图片和会社分组的前提下，自动备份数据库至 `backups/names-0.3.1/` 并增量补全中文名与别名：

```bash
galguess-repair-names --data-dir data/galguess
```
### 4. 导出分片运行资源包：`galguess-release`

从完整本地题库中导出仅包含普通组与小众组会社数据的精简运行包、分片图片压缩包、`manifest.json` 与 `SHA256SUMS`，用于自托管分发：

```bash
galguess-release --data-dir data/galguess --output dist/release-data --tag data-2026.12.06 --repository <owner>/<repo>
```
### 5. 题库完整性校验(完整源库专用)

检验 SQLite 数据库完整性、外键关联及全部角色图片的解码与尺寸一致性：

```bash
python -m nonebot_plugin_galguess.galguess_data.verify --data-dir data/galguess
```
</details>

---

## ❓ 常见问题

- **启动后发送 `/猜角色` 提示「资源正在后台检查或下载，请稍后再试」？**
  首次运行需要从 Release 下载约 760 MiB 的数据库与角色图片，耗时取决于当前网络环境，请稍候片刻后再试；资源就绪后无需重启机器人即可直接开局。如遇下载中断，重启后会自动断点续传。
- **日志提示「猜角色资源准备失败」怎么办？**
  通常由访问 GitHub 网络超时或代理异常引起。请检查运行环境的网络连通性，或通过 `GALGUESS_RESOURCE_MANIFEST_URL` 切换至自托管的 HTTPS 资源清单地址后重启（若数据目录中已生成旧的 `runtime-release.json`，切换清单前请先删除该文件）。
- **为什么修改了 NoneBot 的 `COMMAND_START` 后，本插件依然需要输入 `/`？**
  为保证多平台下群聊抢答与会社选择交互的一致性（避免普通聊天消息误触发作答），本插件指令固定以 `/` 开头，不随全局 `COMMAND_START` 变动。
- **如何调整游戏难度或每局时长？**
  可在 `.env` 中调整 `GALGUESS_BLUR_RADIUS`（增大数值可提高初始画面模糊度）、`GALGUESS_MAX_GUESSES`（控制可猜错次数与局部提示数量）以及 `GALGUESS_TIMEOUT`（调整单局倒计时）。

---

## 📄 数据来源与鸣谢

- 作品与角色元数据来源于 [VNDB](https://vndb.org/d14)（遵循 ODbL / DbCL 许可）与 [Bangumi Archive](https://github.com/bangumi/Archive)。
- 会社菜单渲染内置 `Noto Sans CJK SC` 字体，遵循 [SIL Open Font License 1.1](nonebot_plugin_galguess/assets/OFL.txt)。
- 题库中所涉及的角色立绘版权均归原作者及发行商所有，仅供交流娱乐使用。
- 感谢 [NoneBot2](https://nonebot.dev/)、[nonebot-plugin-alconna](https://github.com/nonebot/plugin-alconna) 与 [nonebot-plugin-waiter](https://github.com/nonebot/plugin-waiter) 提供的开发支持。
