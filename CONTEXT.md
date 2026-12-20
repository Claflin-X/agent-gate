# agent-gate · v0.2
Python 3.10+，仅标准库。下列命令使用源码入口，除 pack 外也可将 `python -m agent_gate` 换成 `python dist/agent-gate.pyz`。

```text
python -m agent_gate init --dir demo
python -m agent_gate audit --config demo/eval.config.json --cases demo/cases --traces demo/traces/sample.jsonl --save-baseline out/base.json
python -m agent_gate run --config demo/eval.config.json --cases demo/cases --save-traces out/raw.jsonl --format json --out out/current.json
python -m agent_gate diff --baseline out/base.json --current out/current.json
python -m agent_gate pack --out dist/agent-gate.pyz
python -m unittest discover -s tests -v
```

- init 默认生成离线示例。执行 run 前在配置根对象添加 target，仅运行可信目标。
- 命令示例 `"target":{"type":"command","cmd":["python","stub.py"],"timeout_s":30}`。可选 cwd、env，继承进程环境，shell=False。
- HTTP 示例 `"target":{"type":"http","url":"http://127.0.0.1:8080/eval","headers":{"Authorization":"Bearer ${GATE_TOKEN}"}}`。默认 POST、application/json、30 秒，不跟随重定向。
- 仅 run 在首条用例前展开 headers 和 env 值中的 `${NAME}`。缺失或空值退出 2。使用环境变量传密钥，避免写进 URL、命令行或用例。
- 每条请求通过 stdin 或 HTTP 正文发送 JSON 对象，字段为 case_id、input、stubs。stdout 或响应体须为单个 UTF-8 JSON 对象，日志走 stderr。
- preset 支持 default、openai_chat、langfuse、dify。field_mapping 从原始记录取值并覆盖预设。缺失 case_id 自动补齐，冲突记为 __runtime__。
- --save-traces 仅写入成功归一化的原始响应（含断言失败），回显的配置值会被遮蔽。audit 复验需使用相同配置及与轨迹 ID 完全一致的用例集。
- audit/run 支持 --save-baseline、--redact [KEY ...]，后者用于报告。run --fail-fast 遇首个 blocker 或 __runtime__ 停止。
- audit/run/diff 支持 --format text|md|json 和 --out。0 通过或仅诊断失败，1 门禁失败或回归，2 配置、目标不可执行或输入错误。
- schema.py、assertions.py 冻结。Windows Python 3.13.14 已通过 48 项测试和发布包本地验收。Python 3.10 与真实平台未实测。
