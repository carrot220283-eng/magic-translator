# magic-translator

基于 [magic-book-translation](https://github.com/carrot220283-eng/magic-book-translation) skill 的
**模型路由翻译系统**：把整本英文魔术书做成中文成品 PDF，每个环节用最适合的模型，
且所有模型都可随时替换。

- 路线 A（矢量文字书）→ 抽取 → 翻译 → **A4 重排中文版**
- 路线 B/C（扫描书）→ 200dpi 页图 → 视觉转写 → 翻译 → **左译文 / 右原页对照版** + 原文转写 txt

质量不靠降级输入省钱：页图固定 200dpi（skill 铁律），省钱靠**按环节路由** +
**脚本质量门** + **失败自动升级模型** + **强模型抽检审计**。

## 图形界面（Web UI，推荐）

零第三方依赖（Python 标准库 `http.server` + 原生 JS，无需构建），把 CLI 包成本地网页：

```powershell
$py = "C:\Users\PC\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
& $py server.py --port 8610
# 浏览器打开 http://127.0.0.1:8610 （只绑本机，不对外）
```

三个标签页：

- **工作台**：左侧书架 + 拖放上传 PDF；右侧自动判型（A/B/C 徽章 + 路线说明）、
  填中文书名、高级选项（路线/并行数/强制重做）。**一次跑整本**。运行时显示
  **阶段进度条 + 逐页状态点阵 + 实时日志 + 分模型 token 用量与花费**；
  失败弹横幅 + 报告，绝不带病交付。
- **模型路由**：可视化每个阶段的模型链（主模型 + 回退，目录可用性标记），
  下拉即换主模型（写回 config.json），一键刷新模型目录。
- **历史与成品**：项目卡片（状态/页数/用量/**实际花费**）+ 成品下载；**预览弹窗**左原页图右译文逐页对照，
  或看成品的渲染页面。

UX 要点：断点续跑（文件存在即跳过）、模型可替换可视化、
进度/日志/用量实时可见、失败有报告有重试。后端 API 见 `server.py`（`/api/state`、
`/api/start`、`/api/job`、`/api/page`、`/api/img`、`/api/stage`、`/api/refresh_models` 等）。

## 快速开始（命令行）

**从 GitHub 新克隆后先初始化**（仓库不含密钥、不含上游镜像）：

```powershell
# 1. 拉取上游 skill 脚本镜像（jsdelivr，github 直连超时时也能用）
Get-Content fetch_upstream.ps1 -Raw | Invoke-Expression
# 2. 打上防御性补丁（见下文「对上游脚本的改动」）
python apply_patches.py
# 3. 配置密钥：复制 config.example.json 为 config.json 填入 api_key，
#    或设置环境变量 MAGIC_MAAS_KEY（config.json 已被 .gitignore 排除）
# 4. 依赖：pymupdf fonttools pypdfium2 requests Pillow
```

```powershell
$py = "C:\Users\PC\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"

# 1. 刷新模型目录，检查各阶段模型链是否可用
& $py run.py models

# 2. 翻译一本书（自动判型选路线；可断点续跑）
& $py run.py translate "books\某本书.pdf" --title-cn 中文书名

# 3. 查看进度 / 报告 / 用量
& $py run.py status work\某本书

# 4. 成品在 deliver\（对照版附「原文转写.txt」）
```

常用选项：

| 选项 | 作用 |
|---|---|
| `--route auto\|dual\|book` | 强制路线（auto=先 classify，A→book，B/C→dual） |
| `--workers N` | 并行页数（默认 4） |
| `--set stage=model` | **替换某阶段主模型**（持久化到 config.json） |
| `--force` | 忽略缓存重做 |
| `--no-deliver` | 只构建+QA，不复制到 deliver/ |
| `--dpi N` | 页图 dpi（默认 200，不建议改） |

## 模型路由（config.json → stages）

| 阶段 | 干什么 | 默认模型 | 回退链 |
|---|---|---|---|
| glossary | 一次性术语表裁决（冻结全书） | qwen4-max | qwen3.8-max |
| transcribe | 看图转写英文（逐页） | qwen3-vl-plus | qwen3.5-ocr → qwen-vl-ocr |
| translate | 英→中（逐页，编号协议） | qwen3.8-flash (chat) | qwen3.7-flash → qwen-plus → qwen4-max |
| repair_vision | 转写失败返修（看图） | qwen3-vl-plus | qwen3.5-ocr → qwen-vl-ocr |
| repair_text | 翻译失败返修（强模型） | qwen4-max | qwen3.8-max |
| audit | 文本+渲染图抽检审计 | qwen4-max | qwen3.8-max → qwen3-vl-plus |
| extract_code | （预留）复杂书抽取代码生成 | qwen4-max | qwen3-coder-flash |

翻译默认走 **chat 编号协议**（`L001| 译文` / `[id] 译文`），模型选 **qwen3.8-flash**。
这是实测决定的（`experiment_translate.py`，同一页同一术语表强制各模型对比，魔术术语保留数）：

| 模型 | 术语保留 | 结论 |
|---|---|---|
| qwen-flash | 0/5 | 即使给全规则+术语表仍把术语全译成中文，**不可用** |
| qwen3.7-flash | 5/5 | 可用（备选） |
| **qwen3.8-flash** | **5/5** | **默认**：flash 档便宜，且术语/字段标签/图号全保留 |
| qwen-plus | 4/5 | 漏 break，备选 |
| qwen4-max | 5/5 | 强模型，留给审计/返修，不做逐页翻译主力 |

专用 MT 模型（qwen-mt-plus）虽然快，但不守规则：术语表不生效、压缩式译文低于
check_dual 的 0.35 字数比下限，故**不作默认**。MT 仍保留为可选：把 translate 阶段改成
`"model": "qwen-mt-plus", "mode": "mt"` 即走整页一次调用的 MT 通道（行数不齐自动回退 chat）。

## 可替换机制（应对模型下线/换代）

1. **配置即路由**：代码里没有任何硬编码模型名，全部来自 `config.json` 的 stages。
   换模型 = 改配置或 `--set stage=model`，不用改代码。
2. **目录校验**：`run.py models` 拉 `/models` 写 `models.lock.json`；运行时若配置的
   模型不在目录里，自动剔除并走回退链；整条链都不可用才报错。
3. **失败自动升级**：429/5xx/超时 → 同模型重试（退避）；400/模型不存在 → 换下一个
   候选；翻译质量门失败 → 定向返修（repair_text 用强模型）；仍失败 → BLOCKED 报告，
   绝不带病交付。
4. **多供应商**：`providers` 可加多个 base_url/api_key，每个阶段独立指定 provider。
   API key 支持环境变量（`api_key_env`，优先于明文）。
5. **用量记账**：每次调用写 `work/<proj>/llm_usage.jsonl`（阶段/模型/tokens/耗时/成败），
   `run.py status` 汇总，方便核算成本与换模型决策。

## 夜间自动切模型（**当前已关闭**）

> **状态：`enabled: false`，`stages: {}`。** 阿里云账户尚有抵扣券，先用完券再考虑
> 其他渠道；DeepSeek 官方 provider 已从 config.json 移除，各阶段回退链里的
> deepseek-* 也一并去掉。代码与半价计费逻辑保留，随时可重新启用。
>
> 官方 key 没有丢：存在 **`secrets.local.json`**（已 gitignore，不会推上 GitHub），
> 里面含 base_url 与恢复说明。要启用就把该 provider 抄回 `config.json` 的 `providers`。

`runtime.night_switch` 让某些环节在**目标渠道自己的半价时段**自动改用另一个模型，
其余时间用原配置。判定在每次调用时进行，所以一个跨越峰谷边界的长任务会自动分段计价。

```jsonc
"night_switch": {
  "enabled": false,            // 抵扣券用完后再开
  "tz": "Asia/Shanghai",
  "stages": {},                // 例：{ "translate": { "provider": "maas", "model": "…", "mode": "chat" } }
  "offpeak": {
    "maas": { "type": "daily", "start": "22:00", "end": "08:00" }
    // 其他渠道用 weekday_peak：peak_hours / peak_days / holidays / extra_workdays
  }
}
```

**不同渠道的半价日历不一样，这是最容易算错钱的地方：**

| 渠道 | 高峰（原价） | 半价 |
|---|---|---|
| 百炼 / 中转 `maas` | 每天 08:00–22:00 | 每天 22:00–08:00 |
| DeepSeek 官方（已撤，备查） | 周一至周五 09–12、14–18（**不含法定节假日**） | 其余全部：工作日夜间 + **周末与节假日全天** |

注意官方是「工作日」而非「每日」——周日下午官方半价、中转仍原价。开关按**目标 provider**
的日历判断，不会拿中转的日历去套官方。

- 查看/开关：`python run.py night`、`--on`、`--off`（持久化到 config.json）
- UI：模型路由页「夜间自动切模型」卡片，显示此刻各渠道峰谷与实际生效的模型
- 只有「目标渠道此刻确实半价」才切换；否则保持原配置，避免在高峰用贵模型
- `holidays` / `extra_workdays` 留空时只按星期判断；要精确到调休请按年填入日期
- 用量记录新增 `provider` 与 `offpeak` 字段，便于事后核对实际计价时段

### 半价计费（成本数字为什么会对得上）

`usage_summary` 按每次调用记录的 `offpeak` 把 token 分成峰/谷两桶，
`usage_cost(per, pricing, offpeak_pricing)` 分别按两张价目表计价。
一个跨越峰谷边界的长任务因此不会整本按单一价格算错。

- `mt/common.py` 的 `OFFPEAK_PRICING` **只收录确有公布半价的模型**（DeepSeek flash 1/4、
  v4-pro 4.5/13.5，元/百万 token）。**qwen 系列没有公布闲时折扣，夜间仍按高峰价计**——
  不臆造折扣。当前只走阿里云，所以这张表实际不参与计费。
- 旧记录（没有峰谷分桶）回退到高峰价，宁可高估也不低估账单。
- UI 单价表的「闲时价」列只读；没有半价的模型显示「同高峰价」。

### 思考模型的 max_tokens 陷阱（审计一度"卡住"的真因）

**`max_tokens` 是「思考 + 回答」的总预算，不是回答的预算。** 给思考模型设小了，
它会把预算全部用在思考上，然后返回**空正文**，`finish_reason=length`。

实测（Olram 审计调用，同一 prompt）：

| max_tokens | finish | completion | 其中 reasoning | 正文长度 |
|---|---|---|---|---|
| 4096 | `length` | 4096 | **4096（100%）** | **0** ← 空回复 |
| 16384 | `stop` | 6619 | 6052 | 1836（有效 JSON） |

原来的 `audit.max_tokens=4096` 因此连续三次拿到空正文，回退到 qwen3.8-max 又撞
300s 读超时，整条链耗掉约 20 分钟才降级为 `warn` 放行——看起来就像卡死。
现已把 `audit` / `repair_text` / `glossary` 提到 **16384**。
`translate` 保持 8192（它输出的是编号译文，实测未触顶）。

排查这类问题要看 `finish_reason` 与 `completion_tokens_details.reasoning_tokens`，
光看"empty content"会误判成网关故障。

### 前缀缓存是按模型区分的

实测同一网关、相同 prompt 连发两次：

| 模型 | 第 1 次 cached | 第 2 次 cached |
|---|---|---|
| qwen3.8-flash | 0 | **0**（无缓存） |
| qwen4-max | 0 | **768 / 880 = 87%** |

Olram 的真实审计调用更达到 4864/5077 = **95.8%**。所以**不能笼统说"这条中转没有前缀缓存"**：
强模型有，翻译主力 qwen3.8-flash 没有。由于翻译占成本大头且输入只占其成本的极小部分，
缓存优化的整体收益依然有限。

### 已移除的功能

- **样张先行（`--limit`）**：原本想先译前 N 页验收口径，但实测会把整本跑完，
  且作用有限，已端到端删除（UI 选项、`run.py` 参数、server 传参、两条 pipeline 的
  `--limit`、`extract_a` 的页数截断）。现在一次跑整本，靠断点续跑控制成本。
- **预估花费（`estimate_cost`）**：只有整本译完才拿得到真实用量，预估没有意义，
  已删除函数与 UI 上的「预估/剩余」字段。卡片只显示**已发生的实际花费**。

## 流水线与质量门

```
classify → extract_pages(200dpi) / extract_a(矢量抽取)
        → [≥120页自动拆 units ~50页/单元]
        → transcribe(视觉) / glossary(冻结)
        → translate(编号协议+术语表)
        → merge_units → check_dual / check_book   ← 权威脚本门，bad=0 才继续
        → repair 循环(≤2轮，定向返修失败页)
        → audit(强模型抽3内容页+渲染图)
        → mk_fonts → build → glyphchk(无缺字) → qa(双引擎/字体/页码/渲染抽检)
        → deliver(原子交付；同名成品自动加时间戳，绝不覆盖)
```

- 门失败且返修用尽 → 写 `BLOCKED.md`（逐页原因），退出码 2，**不构建不交付**。
- 断点续跑：src/trans/layout 等文件存在即跳过；`--force` 重做。
- 术语表 `GLOSSARY.json` 一经生成即冻结复用（全书一致性的锚）。

## 目录

```
magic-translator/
  config.json          路由与运行时配置（唯一需要改的文件）
  run.py               CLI 入口
  server.py            Web UI 后端（标准库 http.server，包 run.py 为 JSON API）
  ui/                  前端（index.html / style.css / app.js，原生 JS 无构建）
  mt/                  系统包（llm/prompts/translate/workers/pipeline_dual/pipeline_book/extract_a/…）
  upstream/            原 skill 仓库镜像（scripts 质量门/构建/字体/QA 全部复用，零 token）
  books/               源 PDF
  work/<proj>/         中间产物 + REPORT.md + llm_usage.jsonl
  deliver/             成品
  make_test_books.py   合成测试书生成器（test_scan.pdf / test_vector.pdf）
```

## 验证结果（合成测试书，端到端实跑）

用 `make_test_books.py` 生成两本无版权测试书（各 6 页：封面/目录/章扉/正文含
EFFECT:/METHOD: 标签+Figure 图注+跨页断句/编号步骤/整页插图），实跑两条路线：

| 路线 | 测试书 | 结构门 | QA | 术语保留 | 抽检审计 | 交付 |
|---|---|---|---|---|---|---|
| C 对照版 | test_scan.pdf（纯图） | check_dual bad=0 | PASS | 9/9 | warn（仅风格小疵） | 左译文右原页 PDF + 原文转写 txt |
| A 重排 | test_vector.pdf（矢量） | check_book bad=0 | PASS | 8/8 | warn | A4 中文版 PDF |

- 字段标签 EFFECT:/METHOD:、图号 Figure N 全部保留英文；ASCII 直引号 0；
  全角标点前杂散空格 0（`tidy_punct` 清理）；glyphchk 无缺字（无豆腐块）。
- 路由经济性（路线 C 单次实跑）：transcribe 视觉模型 6 次（17808 in / 328 out，
  图 token 为主、输出极省）；translate flash 4 次（2583 in / 20988 out）；
  glossary+audit 强模型 qwen4-max 仅 3 次。**强模型只做一次性裁决与抽检，不做逐页主力。**
- 可替换机制实测（`test_replaceable.py`）：`--set` 换主模型生效；配置模型不在目录→自动剔除走回退；
  主模型填假名→真实调用自动由回退模型应答。全部通过。
- 审计 warn 项（如 card→牌 一致性、个别欧化被动句）由强模型抽检列出供人工复核，不阻塞交付；
  fail 项才触发定向返修，返修用尽则 BLOCKED 停建。

## 对上游脚本的改动（防御性修复，质量门判定标准不变）

镜像来的 `upstream/scripts/` 全部质量门（check_dual / check_book / glyphchk / qa）逻辑未改。
只补了两个会让流程崩溃的上游 bug：

1. `glyphchk.py`：原硬编码检查 `HV.ttf`，但 book 路线字体产物是 `HVBook.ttf`，导致路线 A
   永远报缺字体。改为按 `--kind` 选字体名（book→HVBook.ttf）。
2. `build_dual.py` / `build_book.py`：`set_toc` 前对书签层级归一（首项强制 level 1、
   每级 ≤ 上一级 +1），避免转写偶发把节标题排在章标题前时 PyMuPDF 抛
   `hierarchy level of item 0 must be 1`。
3. `check_book.py`：引号平衡改为**页级**判定。一句引语常被劣质 OCR 文字层拆成多段
   （开引号在前段、闭引号在后段），原「逐段 “ ” 必须平衡」会把合法跨段引语误判 FAIL
   而卡死整本书。现逐段不平衡降为 warn，**整页 “ ” 总数不平衡才 FAIL**（与 check_dual
   的引号 warn 哲学一致）；ASCII 直引号仍逐段 FAIL。另加 body 段「零中文」碎片 warn 供复核。
4. `mt/extract_a.py`（路线 A 抽取，本仓库自有）：插图保存原用
   `pymupdf.Pixmap(csGRAY, IRect, samples, 0)`，该签名在 PyMuPDF 2.1 失效并被静默 `except`
   吞掉，导致**所有插图丢失**（真实书 65 张图全没）。改用 `PIL.Image.fromarray(...).save()`
   保存，失败写 stderr 不再静默。修复后插图全部保留，重排版成品含图。
5. `qa.py`：对照版页脚「译文 N」的编号正则原用 `\s*`，会**跨过换行**吞掉正文首行的
   编号步骤（如页脚 `…译文` 换行后正文 `10. 假装把球…` 被误读成「译文 10」），把合法
   页误判成「part 10 without a part 1」而 QA FAIL。改为 `[ \t]*` 不跨行。属误报修复，
   配对验收逻辑本身不变。

配套地，`mt/` 侧加了 ASCII 引号→全角的页级流式归一（`normalize_quotes`）、碎片全译与跨段
引语的提示词约束，从源头减少这类问题。这些都不放宽验收：成品仍须过 check_book/glyphchk/qa 全部门。

## 已知边界

- 路线 A 的抽取用**内置启发式**（相对字号判类/页眉脚剔除/跨页合并/插图 8 变换定向），
  是对 skill「每书手写 extract.py」的实用替代；阈值在 runtime `extract_*` 可调。
  特别复杂的书（多栏/花体/大量侧注）可能需要人工调阈值或走 extract_code 阶段。
- 路线 B 的旧 OCR 文字层**永不**作为转写基准（skill 铁律，Al Baker 丢 581 行事故）。
- 交付/覆盖已有成品前系统只加时间戳另存，不删除任何用户文件。
- 字体依赖 `C:/Windows/Fonts`（msyh.ttc / times.ttf / timesbd.ttf），可在 runtime.fonts_dir 改。

## 故障排查

- **任务在 glossary/translate 阶段报 `SSL: UNEXPECTED_EOF_WHILE_READING` / `Max retries exceeded`**：
  多半是本机系统代理（如 clash/v2ray 的 `127.0.0.1:2080`，Windows WinINET 设置会被 requests
  自动读取）转发该网关时 TLS 握手失败，而**直连其实正常**。系统默认 `runtime.use_system_proxy=false`
  即绕过系统代理直连网关（已验证修复）。若你的网络环境必须走代理才能出境，把它改成 `true`。
  诊断口诀：raw socket 能握手、requests 失败 → 查 `requests.utils.get_environ_proxies(base_url)`。
- **已完成的书也显示花费**：`/api/state` 的任务列表不带 usage（省流量），花费要单独取
  `/api/job`。前端原先只轮询「运行中」的任务，刷新页面后已完成的卡片永远拿不到详情，
  于是花费消失。现在每张**可见**卡片至少取一次详情，且已完成卡片上限从 4 提到 8。
- **UI 运行日志展开后不再被自动收起**：日志 `<details>` 的展开状态与滚动位置存于前端
  `logOpen/logScroll` 映射，跨 2s/4s 轮询重渲染保持，不会刚打开就被刷掉。
