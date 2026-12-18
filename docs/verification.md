# OpenWing 0.2.0 · 工具调用与复现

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
python -B tests/cli_scenario.py
```

| 层次 | 验证内容 | 不证明什么 |
| --- | --- | --- |
| 单元与故障注入 | 文本示例、伪造、重复、过期、丢失、乱序、跨会话、混合批次、取消、超时、隐私和选模 | 线上模型质量 |
| `verify.py` 默认 / `--fresh` | 测试 ACP 对端 + 真实 MCP、Hermes；先读随机路径，再读该文件内随机口令，精确核对结果及复用 | 上游推理 |
| `--case parallel` / `--case deny` | 同批两个独立文件按 ID 回填；模拟 Hermes 审批钩子拒绝后只回传拒绝信息 | 操作具备事务性、真实用户点过审批按钮 |
| `cli_scenario.py` | 真实 OpenCode + 回环脚本服务：并行请求、原样复述旧标签、禁用工具、长名称和大工具清单 | 远端 API 可用性 |
| `--local-port PORT` | 真实 OpenCode + 本机兼容工具模型，路由只允许回环测试提供商 | 免费模型表现 |
| `--live` | 指定的免费模型、真实 OpenCode 和隔离的 Hermes 实例 | 其他模型、宿主托管子线程或任意任务成功率 |

自选模型测试：`pair` 为连续依赖读取，`parallel` 为单批双读，`read` 为单读，`invoice` 为中文欠款判断，`dispatch` 为中文提取确认码，`echo` 为不调用工具原样复述。`deny` 仅离线使用。严格匹配最终答案、流回调、轮数、复用和每轮提议数；出现正确答案但夹带说明仍判失败。下列在线命令会发送合成提示、临时路径、工具说明及测试内容，消耗额度，需先确认允许使用。

```sh
python3 -B tests/verify.py --live --case pair
python3 -B tests/verify.py --live --case invoice
python3 -B tests/verify.py --live --case echo
```

## 实测边界

Linux，OpenCode 2.5.1，Hermes Agent 1.0.2（757397c）。单元测试覆盖 Python 3.11、3.13、3.14。Build 目录协商不发送提示，不等于额度可用。模型端可见工具清单通过回环服务核对，不能只从配置文件推断。

本机 Qwen3.5-0.8B 在双读测试中成功拿到随机口令，第二、三轮复用同一会话。中文确认码包含目标但多出文字；订单题和原样复述也没有通过严格答案匹配，复述未产生工具请求。小模型直接读取同类 CSV 的无工具对照也选错过订单。工具调度正确和最终回答正确是不同的验收项。
