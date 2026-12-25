# videread

把 B 站视频 / 本地音视频的语音转写成结构化**自包含 HTML 阅读报告**：一条命令跑完下载、转写、结构规划、逐节写作与渲染，产出单个可以直接丢进浏览器的 `report.html`（无外链 CSS / 图片 / 字体）。

- **8 阶段流水线**：下载 → 音频处理 → 转写 → 规范化 → 结构规划 → 截图（可选）→ 逐节写作 → 渲染
- **断点续跑**：每个阶段的产物落盘即为缓存判据，中断后重跑不重复付费
- **可追溯**：正文段落通过 `data-source-units` 回指转写单元 id
- **可观测**：每次运行写出 `run.trace.jsonl`，逐阶段记录耗时与 token 用量

完整的接口契约、数据 schema 与验收标准见 [docs/videread-开发文档.md](docs/videread-开发文档.md)。

## 效果预览

| 编辑部首页（浅色） | 编辑部首页（深夜印刷间） |
|---|---|
| <img src="docs/screenshots/web-editorial.png" width="100%" alt="编辑部首页"/> | <img src="docs/screenshots/web-editorial-dark.png" width="100%" alt="编辑部首页深色模式"/> |

---

## 快速开始

### 一键启动（Windows）

```
run.bat
```

双击或在命令行执行即可。脚本会依次自检四项：

| 步骤 | 行为 |
|---|---|
| Python | 依次尝试 `py -3` / `python`，缺失则提示安装 Python 3.11+ |
| 虚拟环境 | 优先用 `uv` 创建 `.venv` 并安装依赖（快一个量级；无 uv 回退 pip），已存在则跳过 |
| ffmpeg | 优先项目 `bin\`，其次系统 PATH；都没有则从 npmmirror 下载静态包解压到 `bin\` |
| 配置 | 无 `.env` 时从 `.env.example` 复制并提示填写密钥 |

无参数时默认启动本地 Web 服务并自动打开浏览器（见下方「Web 前端」）；带参数时原样透传给 CLI：

```
run.bat "https://www.bilibili.com/video/BV1xx411c7mD" --mode brief --open
```

### 手动安装

```powershell
py -3 -m venv .venv
.venv\Scripts\activate
pip install -e .
```

`src` 布局，未安装时也可用 `$env:PYTHONPATH="src"` 直接运行。

---

## 配置

复制 `.env.example` 为 `.env`（该文件不入库），按需填写：

| 变量 | 必填 | 说明 |
|---|---|---|
| `ASR_BACKEND` | 是 | `dashscope` / `dashscope-realtime` / `openai` / `local` / `funasr` |
| `DASHSCOPE_API_KEY` | 用 `dashscope*` 时 | 阿里云百炼（Model Studio）API Key |
| `DASHSCOPE_BASE_URL` | 否 | 默认 `https://dashscope.aliyuncs.com/api/v1`；私有化 MaaS 部署可覆盖 |
| `DASHSCOPE_MODEL` | 否 | 默认 `paraformer-v2`；实时后端未含 `realtime` 关键字时自动改用 `paraformer-realtime-v2` |
| `DASHSCOPE_LANGUAGE` | 否 | ASR 语言提示，默认 `zh`；设为 `auto` 时不传该参数、由服务端自动识别 |
| `ASR_MAX_CONCURRENCY` | 否 | 云 ASR 切段并发提交路数，默认 3；切段互相独立，加大可缩短总耗时，注意接口限流 |
| `ASR_REALTIME_SEGMENT_SECONDS` / `ASR_REALTIME_SPEEDUP` | 否 | 仅 `dashscope-realtime` 生效：单条连接推流切段上限（秒，默认 300）与推流倍速（默认 1.0，实测 4.0 稳定且收益见顶；小于 1 夹回 1.0） |
| `FRAMES` | 否 | 截图开关，默认 `0`；开启后按大纲章节定点抽取视频画面（720p 源、缩放宽 960）并以 base64 内嵌报告 |
| `LLM_BASE_URL` / `LLM_API_KEY` | 是 | 任意 OpenAI 兼容网关；预设含 DeepSeek、小米 MiMo、通义千问、Moonshot、OpenAI、OpenRouter、Ollama |
| `LLM_MODEL_PLAN` / `LLM_MODEL_WRITE` | 否 | 结构规划与逐节写作所用的模型名 |
| `LLM_WRITE_CONCURRENCY` | 否 | 逐节写作并发路数，默认 3；各节互相独立，加大可缩短总耗时，注意接口限流 |
| `LLM_TIMEOUT` | 否 | 单次 LLM 调用超时秒数，默认 180 |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_ASR_MODEL` | 用 `openai` 后端时 | 未配置时回退复用 `LLM_*` |
| `LOCAL_ASR_MODEL` / `LOCAL_ASR_DEVICE` / `LOCAL_ASR_COMPUTE_TYPE` / `LOCAL_ASR_LANGUAGE` | 用 `local` 后端时 | 模型规格（tiny/base/small/medium/large-v3，默认 small）、设备（默认 auto）、计算精度（默认 auto）、语言提示（默认 auto） |
| `FFMPEG_BIN` / `FFPROBE_BIN` | 否 | 留空则按 `bin/` → PATH 顺序探测 |
| `PDF_BROWSER_BIN` | 否 | PDF / PNG 长图导出用的浏览器路径；留空自动探测 Edge / Chrome（Windows 10/11 自带 Edge，无需安装） |
| `YTDLP_COOKIES_FILE` / `YTDLP_COOKIES_FROM_BROWSER` | 否 | B 站登录信息，用于需要登录态的视频（如大会员专享；充电专属 / 付费课程不适用，见下方「B 站登录」）。登录态同时决定 B 站 AI 字幕是否可见，见下 |
| `SUBTITLE_FIRST` | 否 | 字幕优先，默认 `1`：平台字幕（含 AI 字幕）覆盖视频时长 ≥50% 时直接由字幕建稿，**跳过音频下载、音频处理与 ASR**；覆盖不足或无字幕自动回退 ASR。cookies 里缺 SESSDATA 导致没抓到字幕时，流水线会给出提示 |
| `REPORT_LANG` | 否 | 报告输出语言，默认 `zh`。支持 `en` / `ja`（未收录代码原样透传给模型）。语言只作用于结构规划、逐节写作与问答的自然语言产出，转写稿保持源语言；zh 之外按「词」计数篇幅。切换语言会自动重出大纲与正文（转写与 ASR 缓存仍有效） |
| `HTTP_PROXY` / `HTTPS_PROXY` | 否 | 同时作用于 `httpx` 与 `yt-dlp` |

优先级：内置默认 → `.env` / 环境变量 → 用户设置（`.llm-settings.json`，Web 设置页写入）→ CLI 参数（后者覆盖前者；投印时按次选择的写作模型与厂商端点只作用于该任务）。

### B 站登录（可选，用于需要登录态的视频）

部分视频需要 B 站登录态才能取得完整内容（例如大会员专享）。想让本工具解析它们：

1. 用**有观看权限**的 B 站账号登录浏览器；
2. 两种方式任选其一：
   - 在浏览器装「Get cookies.txt LOCALLY」一类插件，把 bilibili.com 的登录信息导出为 Netscape 格式的 `cookies.txt` 文件，然后在 `.env` 里填一行 `YTDLP_COOKIES_FILE=D:\路径\cookies.txt`；
   - 或者不导出文件，直接在 `.env` 里填 `YTDLP_COOKIES_FROM_BROWSER=edge`（也支持 `chrome` / `firefox`），工具会自己读取那个浏览器的登录信息（仅用于 yt-dlp 下载；AI 字幕直连接口需要 cookies.txt，见下）；
3. 重启服务生效。

注意：**充电专属视频和付费课程暂不支持解析**——无论是否配置登录信息，预检都会直接拒绝并给出中文提示（见下方「约定与限制」）；普通视频不受影响。

登录态的另一个作用：**B 站 AI 生成字幕（ai-zh / ai-en）只对登录用户可见**。配置好含 SESSDATA 的 cookies 后，带 AI 字幕的视频（口播、知识类最常见）可以直接由字幕建稿——不下载音频、不调 ASR，几分钟的报告几十秒出。设备 cookie（buvid3 等）不算登录；cookies 里没有 SESSDATA 时，流水线在「下载」阶段会提示。导出方法同上，导出前确认浏览器已登录 B 站。

> 注意：**浏览器直读 Cookie（方式二）只供 yt-dlp 下载使用**。B 站 AI 字幕的直连接口只认 `cookies.txt` 里的 SESSDATA，因此想走「字幕优先」请用方式一导出文件；两处都配时优先使用文件。

---

## 用法

```powershell
python -m videread.cli BV1xx411c7mD
```

> 注意入口是 `videread.cli`，项目没有 `__main__.py`，`python -m videread` 会报 `No module named videread.__main__`。
> 安装后也可直接使用 `videread` 命令（`pyproject.toml` 中的 console script）。

| 参数 | 默认 | 说明 |
|---|---|---|
| `url` | — | Bilibili 视频链接或 BV 号（如 `BV1xx411c7mD`）、本地音视频文件路径；也可以是一个 `.txt` 批量列表（每行一个来源，`#` 为注释，逐个顺序解析，失败不中断；批量模式不支持全局 `--page`，分P请写在该行链接的 `?p=N` 里） |
| `--mode` | `standard` | `standard` 详细讲解 / `deep` 深度精读 / `brief` 快速概览 / `outline` 极简大纲（每节一句话要点，最快最省）；切换模式会自动重出正文，不复用上一模式的片段 |
| `--out` | 项目根 `runs/` | 产物根目录 |
| `--no-cache` | 关 | 忽略已有产物，全部重跑 |
| `--keep-audio` | 关 | 跑完保留音频中间文件（默认自动清理） |
| `--open` | 关 | 生成后用浏览器打开报告（`.txt` 批量列表模式下不生效，避免一次弹出多个标签页） |
| `--asr` | 取自 `.env` | 临时覆盖 ASR 后端 |
| `--force-asr` | 关 | 单次强制走 ASR 路径（忽略字幕优先，并跳过 ASR / 转写 / 大纲缓存），用于验证字幕与 ASR 的差异 |
| `--lang` | 取自 `.env` | 报告输出语言（`en` / `ja`，默认 zh）。转写稿保持源语言；切换语言自动重出大纲与正文 |
| `--page` | `1` | 多 P 视频指定解析第 N 个分P（本地文件无效；批量列表不支持，请用该行链接的 `?p=N`） |
| `--frames` / `--no-frames` | 取自 `.env` | 按章节截取视频画面并内嵌进报告（每节 1 张）；不传则跟随 `FRAMES`，`--no-frames` 显式关闭并清除旧截图、重渲染为纯文字报告 |
| `--pdf` | 关 | 报告生成后用本机 Edge / Chrome 无头打印导出 `report.pdf`（已存在且较新则复用） |
| `--png` | 关 | 报告生成后用本机 Edge / Chrome 无头截图导出竖长 `report.png`（宽 900，整页一图，适合直接分享） |
| `--md` | 关 | 报告生成后转换导出 `report.md`（纯文字层次，适合粘贴进笔记软件二次加工）。勾选截图的报告不提供 MD 导出，请改用 `--pdf` / `--png` |
| `--version` | — | 打印版本 |

### 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 参数 / 用法错误（含缺少密钥） |
| 2 | 下载失败（反爬、地区限制、链接失效） |
| 3 | 音频处理或 ASR 失败 |
| 4 | LLM 调用失败（超时、限流、JSON 非法且重试耗尽） |
| 5 | 渲染或写盘失败 |
| 130 | 任务被用户取消（已生成产物保留，可续跑） |

---

## Web 前端（编辑风）

不想敲命令时用本地 Web 服务：浏览器打开后会进入杂志编辑风的「编辑部」界面，包含投印新篇（提交 BV 号 / 本地文件，多P 可选；投印栏把阅读模式、报告语言、写作模型统一为同款下拉，写作模型按「已配置 Key 的厂商 → 文本模型」二级选择）、本期特稿（最新一期报告的完整排版与操作）、往期目录（全部报告：分页 / 关键词 / 收藏 / 全文检索 / 改名 / 删除 / 单份与批量导出）、印务统计（按日耗时与 token）四大板块；右上角「设置」可就地配置转写引擎（本地 FunASR / 云端 DashScope / 本地 faster-whisper 等，存用户级配置，优先于 `.env`）与 LLM 网关、模型（同样存用户级配置，免改文件重启；API Key 按服务商分别记住，切换预设时留空即沿用该家之前填过的 Key）。投印提交后进入独立工单页，实时显示 8 阶段步进器与排印日志，可随时取消。

| 本期特稿 | 往期目录 |
|---|---|
| <img src="docs/screenshots/web-feature.png" width="100%" alt="本期特稿"/> | <img src="docs/screenshots/web-toc.png" width="100%" alt="往期目录"/> |

报告点「翻开全文」进入阅读页——原 `report.html` 重排为杂志版式，支持章节直达与时间戳跳转原视频；特稿卡片的「导出 MD / PDF」与「导出 PNG」分别导出文字、文档与编辑风阅读页长图（PNG 由无头浏览器整页截取阅读页版式，缓存在 run 目录）；「致编辑部来信」可就单篇报告提问，答案只依据转写稿作答。

| 阅读页（杂志版式） |
|---|
| <img src="docs/screenshots/web-reading.png" width="100%" alt="阅读页"/> |

```powershell
run.bat                          # Windows 一键启动（无参数即起 Web 服务并开浏览器）
run.bat web                      # 同上，显式写法
python -m videread.web --open    # 等价的手动方式
videread-web                     # 安装后的服务命令
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | 只绑本机；服务无鉴权，请勿改为对外地址 |
| `--port` | `8765` | 监听端口 |
| `--out` | 项目根 `runs/` | 产物根目录，与 CLI 的 `--out` 是同一个 |
| `--open` | 关 | 启动后用浏览器打开前端 |

约定与限制：

- **同一时刻只执行一个任务，其余排队**：提交时若已有任务在跑，新任务进入 FIFO 队列（上限 10 个，超出返回 409），前一个结束后自动开跑；串行既是个人工具的取舍，也避免争用同一 run 目录、重复付费。队列落盘在产物根目录的 `.jobs.sqlite3`：服务重启后排队任务自动恢复执行，重启时正在跑的任务标记为已中断（已落盘产物保留，重新提交同一视频即断点续跑）。批量场景也可以直接用 CLI 的 `.txt` 列表。
- **支持取消**：工单页点「取消投印」，流水线在最近的检查点（阶段边界、ASR 切段之间、逐节写作各节之间）停止；排队中的任务直接出队。已落盘产物照常保留，重新提交同一视频即可从断点续跑，已完成的节不再重复付费；只有命中已有报告并确认「覆盖重印」时才会忽略缓存全量重跑。
- **主题与皮肤**：报头控件提供浅色 / 深色两档与五套皮肤（晨刊默认、青花、竹苔、牛皮纸、烟紫）；主题开关在浅色 / 深色间直接切换，皮肤按钮展开色卡浮层点选即生效。深色一律显示「深夜印刷间」并覆盖皮肤（切回浅色恢复原皮肤，深色下点皮肤会切回浅色），皮肤只换纸墨色板不改版式。选择存浏览器 localStorage（`videread.theme` / `videread.skin`），换浏览器不迁移；主页、阅读页、工单页三页同步。
- **收藏报告**：目录行「☆」按报告（run）标记收藏，收藏开关只显示收藏项并按收藏先后排序；收藏存在产物根目录的 `.favorites.json`，删除报告时同步摘除，换 `--out` 则跟随该目录。
- **报告库分页**：往期目录每页 10 条（后端支持 5 / 10 / 20 / 50），关键词过滤 + 页码跳转，全部走服务端查询。
- **批量导出**：往期目录点「批量导出」进入勾选模式，可跨页勾选、全选本页；可选 Markdown / PDF / PNG，打包为 ZIP 一次下载。Markdown 与单份导出同规则——不含视频截图，带截图的报告在勾选阶段就不可选（切到 PDF / PNG 后恢复可选）；接口收到这类组合也会整批拒绝并点名，不会交出缺文件的压缩包。PDF / PNG 命中 run 目录里的缓存时直接打包，不重复调用浏览器。
- **来源核对**：报告正文段落旁的 `▷ mm:ss` 胶囊，悬停或键盘聚焦即浮出该段引用的转写原话；点击仍跳转原视频对应时刻。
- **报告内问答（致编辑部来信）**：就当前特稿提问，答案只依据该报告的转写稿作答，并附可点击的 §章节定位与 ▶ 原视频时间戳；问答历史随 run 存于 `qa.jsonl`，再次打开可回放，每封来信可单独删除。
- **全文检索**：目录搜索框可切换全文模式，在所有报告的转写稿正文里搜关键词（≥2 个字），结果带命中摘要与次数。
- **统计**：印务统计按日汇总所有 run 的总耗时与 token 用量（读自各 run 的 `run.trace.jsonl`），台账展示最近 7 天。
- **重复投印默认覆盖原报告**：输入已解析过的视频，预检会标注「已解析过（时间）」；投印时若命中历史记录会先弹「覆盖原来的视频报告？」确认（可取消并保留原报告，也可点「查看上次报告」直达旧报告）。确认后忽略缓存全量重跑，新的报告、转写缓存与逐节正文覆盖同一 run 目录，旧的问答历史（`qa.jsonl`）与截图（`frames/`）一并清除；删除报告后预检缓存作废。
- **投印参数策略固定**：投印页不提供「忽略缓存 / 保留音频」的界面开关——普通投印沿用已有产物（取消后可续跑），命中历史报告并确认覆盖时才忽略缓存全量重跑；不保留音频文件。转写引擎在右上角「设置 → 转写引擎」选择（存 `.llm-settings.json`，优先于 `.env`）；未设置时跟随 `ASR_BACKEND`。
- **写作模型按次选择**：投印栏「写作模型」下拉是「厂商 → 模型」二级选择，默认项跟随设置；展开后只列出已经有可用 Key 的厂商（设置页保存过的，或 .env 里配好且端点匹配的都算），点厂商按需拉取该端点的可用模型（只留文本生成模型，语音 / 向量 / 已下架文本 ID 会被过滤）；选中后只作用于这一篇，不改动设置页保存的模型。厂商端点随任务下发，API Key 只在服务端按端点取已保存的值、不下发到前端；未保存过 Key 的厂商会提示先去设置页填一次。换厂商或模型会让已缓存的正文片段失效并重写；拉取失败仍可选「默认」。
- **充电专属/付费视频/付费课程暂不支持解析**：这类内容未付费时 B 站只放出试看，解析没有意义。预检即识别（充电专属标志、付费稿件标志、课程集 playable 标志、时长比对）：前端会禁用「投递」按钮并提示暂不支持，流水线侧也一律拒绝兜底。付费课程（`bilibili.com/cheese/play/ep*`）同样覆盖，run-id 用 `ep{集号}` 前缀。
- **改 `.env` 后需重启服务**：`.env` 以 `override=False` 加载，已在进程里生效的键改值不会立刻刷新（新增的键可以）。

---

## 产物

输出到 `<out>/<视频标识>-<路径哈希>/`：

| 文件 | 说明 | 可否复用 |
|---|---|---|
| `meta.json` | 标题 / UP主 / 时长 / URL / 封面 | 是 |
| `audio.m4a` | 原始音频（仅在线视频；`--keep-audio` 时保留） | 是 |
| `audio.wav` | 16kHz 单声道，ASR 输入（跑完自动清理） | 可删 |
| `asr.raw.jsonl` | ASR 原始输出，带时间戳（长音频切段时为 `asr.part.NNN.<start>-<end>.jsonl`，文件名含切段边界，切段点变化后旧缓存自动失效） | **是（最贵，务必保留）** |
| `transcript.jsonl` | 规范化转写单元，带 `id` | 是 |
| `transcript.md` | 同上，人 / 模型可读 | 是 |
| `outline.json` | 结构规划结果 | 是 |
| `sections/sN.html` | 逐节正文片段 | 是 |
| `report.html` | 最终自包含报告 | 是（存在即跳过渲染） |
| `run.mode` | 本次阅读模式标记（切换模式时清正文片段） | — |
| `run.model_write` | 写作模型标记（`端点::模型`，换模型或厂商时清正文片段） | — |
| `run.trace.jsonl` | 逐阶段耗时 / token 埋点 | — |

阶段 1 命中 `meta.json` 前会先校验其中的 `url` 与本次请求的规范 URL 是否一致，不一致即视为未命中，避免 run 目录被别的视频复用。

最终产出自包含的 `report.html`。在 Web 阅读页中的呈现如下——开启 `--frames` 的报告按章节内嵌视频画面，未开启则为纯文字排版：

| 开启 `--frames`（内嵌视频画面） | 纯文字报告 |
|---|---|
| <img src="docs/screenshots/report-agent.png" width="100%" alt="含视频画面截图的报告阅读页示例"/> | <img src="docs/screenshots/report-text.png" width="100%" alt="纯文字报告阅读页示例"/> |

---

## ASR 后端

| 后端 | 通道 | 适用场景 |
|---|---|---|
| `dashscope` | 异步：`getPolicy` → OSS 直传 → 提交任务 → 轮询 | 账号对 `dashscope-instant` 即时桶有授权时，可并行切段 |
| `dashscope-realtime` | 实时：WebSocket 二进制帧直推 | 不经 OSS 桶，**不受对象归属校验限制**；长音频切段后多路并行推流（`ASR_MAX_CONCURRENCY` × `ASR_REALTIME_SPEEDUP` 倍速） |
| `openai` | OpenAI 兼容 `audio/transcriptions` | 自备 whisper 类服务 |
| `funasr` | 本地 FunASR（paraformer-zh + fsmn-vad + ct-punc） | **中文首选的离线后端**：中文准确率更高、自带标点，模型经 ModelScope 国内源下载；可选依赖（`pip install -e ".[funasr]"`），取消只在调用边界生效 |
| `local` | 本地 faster-whisper（CTranslate2） | 离线、免费、多语；可选依赖（`pip install -e ".[local]"`），首次运行下载模型（国内可设 `HF_ENDPOINT=https://hf-mirror.com` 走镜像），速度取决于机器性能 |

若异步后端报 `403 Resource.AccessDenied`（提示 `OSS Resource oss://dashscope-instant/... access denied`），属账号对即时桶无读取授权，换 Key 不解决，改用 `dashscope-realtime` 即可。

---

## 目录结构

```
videread/
├─ run.bat                    # 一键启动（无参数起 Web 前端；带参数透传 CLI）
├─ .env / .env.example        # 密钥 / 模板
├─ bin/                       # ffmpeg.exe / ffprobe.exe（可选）
├─ src/videread/
│  ├─ cli.py                  # 参数解析、进度输出、退出码
│  ├─ pipeline.py             # 8 阶段编排、断点续跑
│  ├─ config.py               # 配置分层与外部程序探测
│  ├─ download.py audio.py transcript.py
│  ├─ execution.py failures.py  # 外部命令统一执行 / 退出码归类文案
│  ├─ asr/                    # dashscope / realtime / openai_whisper
│  ├─ report/                 # outline / writer / prompts
│  ├─ render.py trace.py      # 模板填充与埋点
│  ├─ web/                    # 本地 Web 服务（FastAPI；static/editorial/ 编辑风前端）
│  └─ templates/              # standard/deep 共用 + brief + outline 三套模板
├─ docs/                      # 开发文档、设计规范配套资料、历史计划（plans/）与截图
├─ design.md                  # 编辑部 / 印刷间设计规范
├─ runs/                      # 运行产物（不入库）
└─ tests/                     # 离线用例（pytest）+ tests/js/ 前端脚本用例
```

---

## 测试

```powershell
pytest -q                         # 离线单测：617 条，不联网、不调用 ffmpeg / LLM
pytest -q --cov --cov-report=term-missing  # 追加覆盖率报告，分支覆盖率低于 80% 即失败（门禁同 CI）
pytest -m e2e -q                  # 浏览器端到端：10 条，真实 videread.web 进程 + Playwright 无头浏览器
ruff check .                      # lint
mypy                              # 类型检查（src）
node --test tests/js/*.test.mjs   # 前端编辑风脚本：25 条，Node 22+ 内置 test runner，零 npm 依赖
npx --yes -p typescript@5.9 tsc -p tsconfig.json  # 前端脚本 JSDoc 类型检查（checkJs，零 npm 依赖）
bandit -q -r src -ll              # 安全静态扫描：中危 / 高危即失败
pip-audit --skip-editable         # 依赖漏洞审计（联网）

# 可选：变异测试（先 pip install -e ".[mutation]"，仅限 transcript / writer / outline 三个核心模块）
mutmut run                        # 全部离线用例参与测试映射，耗时较长；Windows 上 spawn 隔离更慢
mutmut results                    # 查看存活变异体；mutmut show <变异体名> 可看具体改动
```

可选变异测试的配置在 `pyproject.toml` 的 `[tool.mutmut]`：只变异 `transcript.py` / `writer.py` / `outline.py` 三个核心模块，`mutate_only_covered_lines = true` 聚焦被离线用例覆盖的行；`.mutants/` 是可随时删除的临时产物（已忽略），`report/llm.py` 等涉及网络调用的模块不在变异范围。变异测试不阻塞每次 push，由 `.github/workflows/mutation.yml` 每周六定时（也可在 Actions 页手动）在 Linux 上运行并卡 80% 分数底线（同时上传 `mutmut-cicd-stats.json` 与存活清单），本地改动核心模块后也可按上面命令运行并用 `mutmut results` 判断缺哪些边界断言。在 528 条离线用例基线下实测（Windows / Python 3.14）：1469 个变异体，1289 杀死、180 存活，变异分数 87.7%；存活项多为提示文案或等价格式写法，可用 `mutmut show <变异体名>` 抽查。

离线套件不联网、不调用 LLM，`tests/conftest.py` 自动注入哑密钥；其中 `tests/test_ffmpeg_integration.py` 会用本机 ffmpeg/ffprobe（PATH、`FFMPEG_BIN` 或项目 `bin/`，找不到则跳过）现场合成 3 秒音视频，真实验证 16k 转码、切段、测时长、抽帧与原子写保护；其中 `tests/test_llm.py` 用本机回环假 OpenAI 服务 + 真实 `openai` SDK 验证 Chat Completions 鉴权/请求体/重试分类/JSON 解析与并发锁契约，`tests/test_download_contract.py` 用本机回环假 B 站接口与捕获的 yt-dlp 命令验证 view/nav/player wbi 签名、字幕 API→yt-dlp 回退、元信息校验和音频/片段命令契约，`tests/test_dashscope_asr.py` 验证上传策略→OSS 表单上传→异步任务提交/轮询/拉取全链路与重试退避，`tests/test_whisper_contract.py` 用真实 `openai` SDK 验证 whisper multipart 转写请求、空转写重试与分段缓存，`tests/test_local_whisper.py` 通过注入假 `faster_whisper` 模块验证可选依赖缺失指引、懒加载、取消检查与进度回调，`tests/test_smoke_process.py` 会真实启动 `videread.web` 子进程并离线构建 wheel 校验模板/静态资源与入口脚本，`tests/test_properties.py`（Hypothesis）校验时间戳解析、转写切分与 HTML 清洗不变量，`tests/test_templates_golden.py` 比对四种模式的渲染黄金快照（有意改模板后用 `VIDEREAD_UPDATE_GOLDENS=1 pytest tests/test_templates_golden.py` 重新生成），`tests/test_jobs_persistence.py` 含落盘故障注入与硬杀子进程恢复用例，`tests/test_security.py` 覆盖路径穿越与凭据未入库检查。浏览器 E2E 需先 `pip install -e ".[dev,e2e]"` 并准备浏览器：本机可用系统 Edge/Chrome（自动探测，也可设 `VIDEREAD_E2E_CHANNEL=msedge`），CI 用 `python -m playwright install --with-deps chromium`；其中 `tests/e2e/test_job_flows_e2e.py` 用可放行桩流水线驱动真实 `videread.web` 进程，覆盖运行中任务硬中断重启恢复为已取消、SSE 实时日志与断线后退化快照轮询收敛，以及单份 Markdown 与批量 ZIP 导出下载。联网集成用例标记 `network`，默认被 `pyproject.toml` 的 `-m 'not network and not e2e'` 排除：

```powershell
pytest -m network -v   # 2 条：元信息抓取 + 完整流水线（后者需 VIDEREAD_NETWORK_E2E=1 且配真实密钥，会产生 ASR / LLM 费用）
```

CI 在 `.github/workflows/ci.yml`：Python 3.11 / 3.13 / 3.14（Linux）与 3.13（Windows）跑 ruff、mypy、pytest（带覆盖率门禁），另有前端 node:test 与 `tsc --checkJs` 类型检查、bandit + pip-audit 安全任务和 Playwright 浏览器 E2E 任务；联网用例在 `.github/workflows/integration.yml` 手动触发，并每晚自动跑一次非付费元信息用例（网络抖动重跑 1 次，JUnit 报告上传为 `network-junit` 产物便于追踪偶发失败）。可选本地钩子见 `.pre-commit-config.yaml`。

---

## 常见问题

**提示找不到 ffmpeg** — 把 `ffmpeg.exe` / `ffprobe.exe` 放进项目 `bin\`，或 `winget install Gyan.FFmpeg`，或在 `.env` 里用 `FFMPEG_BIN` / `FFPROBE_BIN` 指定绝对路径。

**控制台中文乱码** — CLI 已在启动时把 stdout/stderr 重配为 UTF-8；用 `run.bat` 时脚本会先执行 `chcp 65001`。

**转写结果为空** — 该音频区间确实没检测到人声（例如音乐视频的长片头），不是接口故障。

**想换一个视频重跑** — 直接换 URL 即可，会落到新的 run 目录；同一视频想强制刷新则加 `--no-cache`。

**写作模型下拉里少了某家厂商** — 一级菜单只列已具备可用 Key 的端点（设置页保存过，或 `.env` 配好且 Base URL 匹配）。想显示就先到「设置 → 写作模型」填一次 Key；小米 MiMo 预设指向 `https://api.xiaomimimo.com/v1`，`mimo-v2.5` / `mimo-v2.5-pro` 文本模型已下架，下拉只列 v2.6 文本模型（v2.5 的 ASR / TTS 不属于写作模型）。