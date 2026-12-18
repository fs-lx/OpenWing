# 设计与复现

```text
Hermes Agent ── ProviderProfile (openwing) ── ChatCompletion / ChatCompletionChunk
                      │
                  Request → Lease → OpenCode ACP (stdio) → OpenCode 模型
                      ↑                       │
                  Hermes 工具 ← 校验后的批次 ← 文本分流 / end_turn
```

- `__init__.py` 只负责提供商注册；导入不启动 CLI。`process://openwing` 是外部进程标记，不是网络地址。`wing/catalog.py` 收窄模型范围；改动时同时核对官方免费定价和实机 Build 列表，不能只看名称。
- `wing/wire.py` 使用非阻塞管道及单调时钟。`wing/acp.py` 校验 JSON-RPC 请求 ID、会话 ID、模式、模型、思考档位和结束事件。`wing/dialogue.py` 把 Hermes 的文本与工具定义传给模型，禁止原生工具；只把经校验的工具意图交还给 Hermes。
- `wing/client.py` 把 ACP 的输入、缓存读写、输出和思考计数转换为 OpenAI SDK 结构。输入中已经包含缓存，输出中已经包含思考，不能把这些明细再加一遍。插件只记录最近 32 次尝试的字节数和复用、纠正标记。
- `wing/lease.py` 每客户端至多缓存一个空闲进程，最长 30 秒，单会话至多 8 轮。仅在消费完全部结果、Hermes 会话、历史哈希、模型、档位、工具定义和策略都一致时复用。增量只能是一条用户消息，或与上一批调用 ID 完整同序的工具响应。没有 Hermes 会话标识时不复用。中途丢弃的流立即关闭；并发请求不共用被占用的进程。

## 复现

在源码根目录运行。单元测试需要 `openai`、`jsonschema`、`referencing`；建议用独立环境，不向 Hermes 运行环境安装测试工具。

```sh
uv run --no-project --with openai==2.54.0 --with jsonschema==4.26.0 python -m unittest discover -s tests
uvx ruff check .
uvx ruff format --check .
hermes plugins validate . --json
hermes plugins doctor . --ci
python3 -m wing --check-all
python3 tests/verify.py --fresh
python3 tests/verify.py
```

`verify.py` 使用本机 `hermes --print-runtime-command` 返回的 Python 引导命令，要求 `runpy.run_module` 启动方式、可解析的 OpenCode 可执行文件和 Linux。每次都创建临时 Hermes 主目录，禁用记忆和项目上下文，限定系统消息及 `read_file`。默认用离线 ACP 测试端；它不代表线上推理。`--fresh` 不保留进程。两次读取都由真实 Hermes 完成：用户只知道第一个文件名，第二个随机文件名仅出现在第一个文件中，最终口令只出现在第二个文件中。测试同时核对调用参数、结果关联、流回调和会话复用。

下面的可选检查会实际消耗 OpenCode 免费额度，上传临时路径、合成消息、读取工具描述和随机测试内容。请先检查 OpenCode 全局配置、服务与日志策略，不要用真实文件替换测试数据。

```sh
python3 tests/verify.py --live
```

## 已验证范围

Linux，OpenCode 2.5.1，Hermes Agent 1.0.2（757397c），2026-12-18。Python 3.11、3.13 和 3.14 各通过 41 项单元测试。Hermes `validate`、`doctor` 通过。10 个免费模型通过 Build 选模，思考档位与 `catalog.py` 一致；不等于十个模型全部完成在线推理。

DeepSeek V4.1 Flash Free（`low`）完成一次双文件在线测试。OpenCode 记录三个成功回复、零次原生工具；一次启动、两次复用。Hermes 统计输入 15,912（含缓存读 11,392）、输出 180（含思考 66），与同一 ACP 会话的三条助手用量相符。该次测试 OpenCode 会话显示费用为 0，非未来价格保证。临时工作区未加载上级 AGENTS.md。

| 对照 | 首次提示 | 第一次工具结果 | 第二次工具结果 | 本地提示总量 |
|---|---:|---:|---:|---:|
| 离线，每轮新建 | 2,000 B | 2,536 B | 3,036 B | 7,572 B |
| 离线，复用 | 2,000 B | 755 B | 712 B | 3,467 B |
| 在线，复用 | 2,000 B | 755 B | 712 B | 3,467 B |

仅计 ACP 文本提示的 UTF-8 字节，不含 JSON-RPC 封装。路径长度、工具定义和 Hermes 版本都会影响结果，不是模型计费 token、延迟或质量的对比。
