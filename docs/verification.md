# OpenWing 0.2.3 · 工具调用与复现

```text
用户 → Hermes → OpenWing → opencode acp → 模型
                               │
  文字 ──── ACP 文本事件 ────────┤
  请求 ──── ACP 工具事件 ────────┼── 私有 MCP 只登记，返回待处理状态
            ↓                  │
    核对回执、参数和 end_turn   │
            ↓                  │
  Hermes 审批并执行 ── 按 ID 配对结果 ─→ 下一轮 ACP 提示
```

`process://openwing` 是进程路由，不是 HTTP 服务。`wing/bridge.py` 只把本轮允许的函数声明为 `hermes_…`；名称归一化使用显式反向映射。`wing/actions.py` 合并 `pending → in_progress → completed`，按最初出现顺序交付。ACP 事件与本轮 MCP 回执必须一一对应。`wing/dialogue.py` 验证函数选择、并行限制、参数和历史配对。`wing/client.py` 最后才产生 OpenAI SDK 的 `tool_calls`，流式路径同样如此。文本不参与解析。

OpenCode 内部允许一个动作步骤和一个收尾步骤。收尾文字不是工具执行结果，不能展示为任务已完成。真正的结果由 Hermes 下一次请求携带，单独标明为数据，短任务会重述；不伪装为原生 OpenCode 工具输出。OpenCode 仍可能把待处理提示及其总结保存在自身上下文，模型有可能忽略真实数据。额外步骤也可能消耗免费额度。不要把一次 Hermes 请求等同于一次上游模型推理。

每个客户端至多保留一个空闲进程，默认 30 秒、最多 8 轮。只有流消费完成、会话、历史、模型、档位和工具策略一致时才会复用；后缀必须是一条用户消息或上一批同序且齐全的结果。配对正确但顺序不同的结果会重建会话。`OPENWING_REUSE=0` 可关闭复用。客户端最近 32 次记录只含提示字节、复用标记和请求数量。输入统计含缓存读写，输出含思考，不应重复累加。

## 分层验证

在源码根目录运行。单元测试和 `cli_scenario.py` 需安装 `openai`、`jsonschema`、`referencing`，建议使用独立虚拟环境。`verify.py` 依赖 `hermes --print-runtime-command` 的 `runpy.run_module` 启动方式；用临时 Hermes 主目录，关闭记忆、项目上下文，只开放 `read_file` 并在交付前检查整批合成路径。不要用真实文件代替测试文件。

```sh
python -B -m unittest discover -s tests
ruff check .
ruff format --check .
hermes plugins validate . --json
hermes plugins doctor . --ci
python3 -m wing --check-all
python3 -B tests/verify.py
python3 -B tests/verify.py --fresh
python3 -B tests/verify.py --case parallel
python3 -B tests/verify.py --case deny
python3 -B tests/verify.py --case free
python3 -B tests/verify.py --case repeat
python3 -B tests/verify.py --case invalid
python3 -B tests/verify.py --case native-read
python -B tests/cli_scenario.py
```

| 层次 | 验证内容 | 不证明什么 |
| --- | --- | --- |
| 单元与故障注入 | 文本示例、伪造、重复、过期、丢失、乱序、跨会话、混合批次、取消、超时、隐私和选模 | 线上模型质量 |
| `verify.py` 默认 / `--fresh` | 测试 ACP 对端 + 真实 MCP、Hermes；先读随机路径，再读该文件内随机口令，精确核对结果及复用 | 上游推理 |
| `--case parallel` / `--case deny` | 同批两个独立文件按 ID 回填；模拟 Hermes 审批钩子拒绝后只回传拒绝信息 | 操作具备事务性、真实用户点过审批按钮 |
| `--case free` / `--case repeat` | 真实 Hermes + 离线 ACP：一次 429 就停止并回传等待提示；第一次读取后再次提出同一操作时不重发 | 上游配额是否恢复 |
| `cli_scenario.py` | 真实 OpenCode + 回环脚本服务：计数标题与主请求、429、并行请求、原样复述旧标签、禁用 MCP、原生读取被策略拒绝、长名称和大工具清单 | 远端 API 可用性 |
| `--local-port PORT` | 真实 OpenCode + 本机兼容工具模型，路由只允许回环测试提供商 | 免费模型表现 |
| `--live` | 指定的免费模型、真实 OpenCode 和隔离的 Hermes 实例 | 其他模型、宿主托管子线程或任意任务成功率 |

`pair` 为连续依赖读取，`parallel` 为单批双读，`read` 为单读，`invoice` 为中文欠款判断，`dispatch` 为中文提取确认码，`echo` 为不调用工具原样复述。`deny`、`free`、`repeat`、`invalid`、`native-read` 仅离线使用。成功用例严格匹配最终答案、流回调、轮数、复用和每轮提议数；出现正确答案但夹带说明仍判失败。`free`（限额）、`repeat`（重复提议）、`invalid`（参数类型不符）和 `native-read`（原生误调）预期失败响应，须以最后的 `verified:` 和零退出码判断。在线测试会发送合成提示、临时路径、工具说明及测试内容，消耗额度。获得许可后只选一个短用例，无需另发探测请求，收到限额立即停止。

```sh
python3 -B tests/verify.py --live --case read
```

## 实测边界

0.2.3（2026-12-27）：OpenCode 2.6.7 将终止性的 `provider.quota` 报为 ACP `-32003` / “Quota exceeded”（上游 PR #73743）。OpenWing 现在先于 429 分支识别它，归类为不可自动重试、不回退、不轮换凭证的限额失败，提示 `provider.quota`，不与单次 `provider.free-limit` 混淆。同时按 2.6.7 的 Build/Plan 目录下架 `opencode/subq-savant-1.4-free`（审核清单 10 → 9）。66 项单元测试、`tests/verify.py` 全部离线用例（pair / fresh / parallel / deny / free / repeat / invalid / native-read）、`tests/cli_scenario.py` 与 `python3 -m wing --check-all` 通过。当前 npm `latest` 与 GitHub 最新稳定标签均为 2.6.7（2026-12-22）。

0.2.2（2026-12-26）针对 OpenCode 2.6.7：新会话刚建立时目录可能尚未补齐，`provider.updated` / `model.updated` 之后的 `config_option_update` 会在 prompt 期间到达。OpenWing 现在核对 `mode`、`model`、`effort` 的当前值，并要求当前模型仍在 `model` 的可选列表中；只有列表或名称变化时接受新目录并继续本轮，任何选中项变化或当前模型下架仍以 `selection changed during prompt` 终止本轮。65 项单元测试（新增覆盖：目录刷新继续、改模/改档/下架拒绝、插件源码与普通标题不误判为隐私字段），`tests/verify.py` 离线 pair 与 `--live --case read`（真实 OpenCode 2.6.7、DeepSeek 免费模型、low 档）通过。

Linux，OpenCode 2.5.1，Hermes Agent 1.0.2（757397c）。单元测试覆盖 Python 3.11、3.13、3.14。Build 目录协商不发送提示，不等于额度可用。模型端可见工具清单通过回环服务核对，不能只从配置文件推断。回环协议另测 OpenCode 2.6.4：它收尾时仍发送工具清单，但不一定发送 `tool_choice=none`。测试根据最新的用户消息或工具结果区分阶段，不把收尾当成第二次提议；运行代码仍拒绝重复调用。

0.2.1 在临时工作区禁用 OpenCode 的 `title` 代理。回环端逐条统计 HTTP 请求：首次并行提议、收尾和回填后回答合计从 4 次降至 3 次；首轮限流从 2 次降至 1 次。另一个独立计数是 Hermes 发起的 ACP 提示：同一限额拒绝由 3 次降至 1 次；读文件后重复提议由 4 次降至 2 次，只有第一次交给 Hermes 执行。两种计数不能相加，也不等于远端计费或节省的 token 数。

`ProviderProfile.classify_api_error` 只处理 OpenWing 的限流与工具拒绝异常。当前 Hermes 对限流仅设置 `retryable=False` 仍可能进入退避，故同时拒绝凭证轮换与回退。若上游提供有效 `retryAfterMs`，向上取整到秒交给 Hermes。其他网络错误、独立任务及外层调用者的重试不在保障范围内。

**如何区分限额和权限兼容性问题**：同一台机器上，OpenCode 2.5.1 在同一 DeepSeek 免费模型、同一 `low` 档位和同一算术题下，曾先后出现原生正常完成、OpenWing 被 `provider.free-limit` 拒绝的情况。两者没有执行工具，但上下文和目录不同。[上游同版本报告](https://github.com/anomalyco/opencode/issues/51241#issuecomment-7597166059)也记录了隐藏原生 `read` 与 429 的关联。该错误码可能表示真实限额，不能据此推断余额，也不能从本地实验推断服务端实现。仍应按 `retryAfterMs` 等待，不自动重试。

**验证工具边界**：临时工作区 `permissions` 为 `* → deny`、`read → ask`，再逐名允许 MCP 函数。`policies` 仍硬拒绝所有原生 `tool.use`，[优先于询问和已保存批准](https://opencode.ai/docs/policies/)。普通流程收到原生 `read` 立即终止，零提议。另用真实 CLI 接回环服务，分别在有和没有 MCP 的工作区放置随机内容的 `sentinel.txt`，模拟模型请求原生 `read`，直接观察 ACP 事件而不靠插件先行拦截。必须得到 `pending → in_progress → failed`、`Blocked by configuration policy`，不能出现权限询问，后续请求及事件中也不能含文件内容。`tool_choice=none` 不提供任何 Hermes 函数；仍可见但不可用的 `read` 不属于 Hermes。`steps: 2` 限制误选后的内部步骤；设为 1 会使 2.5.1 在第一轮就要求总结。

本机 Qwen3.5-0.8B 在双读测试中成功拿到随机口令，第二、三轮复用同一会话。中文确认码包含目标但多出文字；订单题和原样复述也没有通过严格答案匹配，复述未产生工具请求。小模型直接读取同类 CSV 的无工具对照也选错过订单。工具调度正确和最终回答正确是不同的验收项。
