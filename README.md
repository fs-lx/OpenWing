# OpenWing

把 OpenCode 的免费模型接入 Hermes Agent。**OpenCode 负责推理，Hermes 负责工具、审批和会话。** 选择 `openwing` 即可使用，不需要把密钥复制给 Hermes，也不需要启动 HTTP 代理。

这是独立的 Hermes `model-provider` 插件，使用官方 `opencode acp`。它不依赖旧插件，不接管已有的默认模型，不是 OpenCode 或 Nous Research 的官方产品。

## 使用

安装后在 Hermes 或接入它的前端中找 **OpenWing**。也可以只为本次会话指定模型：

```sh
hermes chat --provider openwing --model opencode/deepseek-v4.1-flash-free --reasoning low
```

比如，在当前目录保存一份 `orders.csv`：

```csv
order,due,paid
A17,30,30
B42,45,40
C08,12,12
```

> 用 read_file 读取 orders.csv，哪笔订单没付清，还差多少？

Hermes 应显示一次 `read_file`，答案是 **B42，还差 5**。只有在 Hermes 允许读取时，模型才会收到文件内容。

**先看数据边界**：推理发生在远端，Hermes 提交的系统提示、记忆、消息、工具说明及结果都可能进入 OpenCode 历史及模型服务。仅处理允许发送的内容。免费额度和 [官方价格](https://opencode.ai/docs/console/models/) 随时可能变化；请遵守 [OpenCode 服务条款](https://opencode.ai/legal/terms-of-service)。[安全说明](SECURITY.md)

## 工具调用（0.2.3）

直接说「帮我查一下 orders.csv 里哪笔订单没付清」即可，不用教模型写标签。只有本轮开放的 `hermes_` 函数可以提交请求，实际操作仍由 Hermes 审批、执行。普通回复、代码块、`<wing>` 和 JSON 都不是执行指令。

- 只有 OpenCode 的结构化事件和本轮私有 MCP 回执匹配、整批参数校验通过、正常收尾后，才交给 Hermes。`tool_choice=none` 不启动桥。不会为错误调用重放整个任务。
- OpenCode 2.5.1 在完全隐藏 `read` 时可能对免费模型报 429（[上游问题 #51241](https://github.com/anomalyco/opencode/issues/51241)）。临时工作区把 `read` 设为询问，不是允许。模型能看到它，但 `tool.use` 策略仍禁止原生读取。误选时 OpenWing 会以 `native read blocked` 终止本轮，不把它转换成 Hermes 调用。
- `Pending Hermes execution.` 表示提交，**不是执行成功**。OpenWing 忽略提交后的 OpenCode 总结，下一轮按调用 ID 回传 Hermes 的实际输出（包括拒绝）。每次提议可能额外消耗一次 OpenCode 总结推理。
- `MCP catalog unavailable`：先确认使用受支持的 OpenCode 版本且可以启动本机 Python 子进程。`repeated action`：刚完成或被拒绝的同名同参数请求被再次提出，整批已拦截。先看 Hermes 的工具记录，不要盲目重试有副作用的操作。

## 从源码安装

目标平台：Linux、Python 3.11+、OpenCode v2、支持进程内 `model-provider`、`ProviderProfile.create_client` 和 `ProviderProfile.classify_api_error` 的 Hermes。验证版本为 OpenCode 2.6.7 与 Hermes Agent 1.0.2（757397c）；使用 Hermes 已有的 `openai`、`jsonschema`、`referencing`。`plugins.isolation` 需为 `in_process`。Windows 暂不支持。

从项目根目录执行：

```sh
opencode --version
python3 -m wing --check-all
hermes plugins doctor . --ci
python3 install.py
hermes plugins doctor openwing --ci
```

安装器把运行文件复制到 `${HERMES_HOME:-$HOME/.hermes}/plugins/openwing`，已有同名目录时停止，不修改配置。用新会话打开模型选择器；之前明确禁用过此 ID 的用户可执行 `hermes plugins enable openwing --no-allow-tool-override`。停用用 `hermes plugins disable openwing`。手动升级前先把已安装目录移到 `plugins` 外备份，再重新安装；回滚时移走新版并放回备份。

## 选模型与排错

- `python3 -m wing` 显示本机 Build 模式与[审核列表](wing/catalog.py)的交集；`--check-all` 还会逐一选择并读取思考档位。两者只做协商，不发聊天请求，不能证明额度充足。选择器可能显示缓存或备用清单，推理前仍会重新核对。
- 选模后才读取可用档位。请求不支持的档位时优先选不更高的档位，否则使用 CLI 默认值；`none` 不保证上游模型不思考。没有档位的模型不发送档位参数。
- 若命令找不到，在启动 Hermes 的环境中将 `OPENWING_COMMAND` 设为可信 `opencode` 的绝对路径，不带参数。设 `OPENWING_REUSE=0` 关闭复用。
- OpenCode 会在可用模型或模式变化时推送 `config_option_update`（例如新会话建立后目录才补齐）。若这发生在 prompt 期间，只要当前模型、档位和模式未变且当前模型仍在可选列表中，OpenWing 接受新目录并继续本轮；若选中的模型、档位或模式被改动，或当前模型不再可选，整轮以 `selection changed during prompt` 终止。
- 遇到 `429`，OpenWing 会让 Hermes 主对话停止本轮，不自动重发、轮换凭证或切换模型。`free allowance` 表示这次请求触发了免费限制，不代表整个账号的余额；`suggested wait` 是上游建议的等待时间，不保证届时恢复。OpenCode 2.6.7 起把终止性的 `provider.quota` 报为 ACP `-32003`（`Quota exceeded`），OpenWing 单独提示 `provider.quota` 并同样停止本轮，不把它当作单次免费额度。
- OpenWing 关闭临时 ACP 会话的自动标题生成，不改 Hermes 自己的标题设置。工具提交后的收尾推理、独立的辅助任务和手动重试仍可能消耗额度。
- 支持文本、流式回复、函数调用和用量统计；不转发私有思考文本，不支持图片、音频、任意采样控制或通用 OpenAI HTTP 服务。工具使用结构化调用，不支持原生函数调用的模型可能只回复文字；插件不会猜测文字是否表示执行意图。

[设计、测试与复现](docs/verification.md) · [ACP](https://opencode.ai/docs/acp/) · [Hermes](https://hermes-agent.nousresearch.com/docs/)
