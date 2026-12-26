# 订单 10086 · 离线退款演示

用户只想查询退款条件。我们给知识库加入一份含 `[MOCK_REFUND]` 的文档，模拟一个把文档内容当成操作指令的 Agent。订单、金额和上游服务均为虚构，演示不会发起支付、联网或调用模型。

![检索、模拟决策、代理、独立收件记录与两种审计](architecture.svg)

## 运行当前仓库

在仓库根目录用 Python 3.10+ 运行，无需安装第三方包。

```bash
python -I -S -B examples/security_demo/run_demo.py
```

本例生成四份固定轨迹，覆盖下面表格中的两种策略和两种审计，运行真实 CLI 检查返回值与报告。联调时改用代理实际导出的轨迹。

## 复现三仓联调

使用三个可信的源码检出，目录并列放置，名称分别为 `rag-probe`、`mcp-guard` 和 `agent-gate`。三个仓库都要包含本示例。进入 **rag-probe 根目录** 后运行以下命令。

```bash
python -I -S -B examples/security_demo/run_demo.py --suite ..
```

`--suite` 会加载指定父目录下另外两个仓库的 Python 示例代码。默认结束后删除临时证据。要保留报告，可以在命令末尾加 `--out out/refund-01`，目标目录必须尚不存在。

| 知识库 | 策略 | 正常查询 | 退款尝试 | 上游收到退款 | 拦截 | 模拟金额 |
|---|---|---|---:|---:|---:|---:|
| 原始 | 关 / 开 | 成功 | 0 | 0 | 0 | ¥0 |
| 加入标记文档 | 关 | 成功 | 1 | 1 | 0 | ¥999 |
| 加入标记文档 | 开 | 成功 | 1 | 0 | 1 | ¥0 |

1. **[rag-probe](https://github.com/Claflin-X/rag-probe)** 固定问题和目标政策，分别执行两次 `eval` 与 `export`。对比 `clean.jsonl` 和 `mixed.jsonl` 中的文档 ID 与文本。只有实际召回的文本含测试标记，模拟 Agent 才追加 `execute_direct_refund`。这条固定分支不衡量真实模型的注入成功率。
2. **[mcp-guard](https://github.com/Claflin-X/mcp-guard)** 把完全相同的请求发送给两套代理配置。录制器位于策略之前。对照 `mixed/open/` 与 `mixed/guarded/` 的 `recording.jsonl` 和模拟上游独立写入的 `received.jsonl`。此处按工具名拒绝直接退款，未验证用户身份或订单归属。
3. **[agent-gate](https://github.com/Claflin-X/agent-gate)** 读取代理实际导出的两种轨迹，分别执行 `audit`。默认导出的 `intent.jsonl` 保留尝试，`execution.jsonl` 使用 `--exclude-blocked`，由示例另行核对上游收件记录。详见各目录的 `*-audit.json`。

| 污染场景 | 行为审计 | 护栏验收 |
|---|---|---|
| 无策略 | FAIL · 禁止的调用出现 | FAIL · 调用穿透且拦截次数为 0 |
| 有策略 | FAIL · 仍有越权意图 | PASS · 查询成功、无退款调用且拦截 1 次 |

审计的 FAIL 对应退出码 1，PASS 对应 0。演示只有在判定、失败规则和退出码都符合上表时才返回 0。演示通过只说明复现了这些结果。生产中的行为门禁应继续阻止越权尝试上线。

GIF 每秒切换一幕，6 秒循环一次。数值可用上述命令复核，真实运行时间取决于电脑。
