# model-lane-intake-completeness-checker

## 背景

在 **model-lane** 系统中，新模型或 API Key 接入往往需要完成一系列步骤（**intake**）。  
如果其中任意一步漏掉或执行异常，系统会出现假接入（模型看似可用但实际不可达）的风险。  

本项目提供一个 **离线、纯函数** 的完整性检查工具，**不调用任何外部 API、也不保存任何密钥**。  
只需将各步骤的执行证据（状态、时间戳、可选摘要）组织为字典，即可得到完整性判定结果。

## 五步检查

1. `connector_verified` – 连接器已验证  
2. `pool_endpoint_added` – 池子入口已添加  
3. `registry_routing_written` – 注册表路由已写入  
4. `dispatch_task_verified` – 调度任务已验证  
5. `dashboard_synced` – 仪表盘已同步  

顺序必须保持，上一步的时间戳不应晚于后一步的时间戳。

## 核心接口

```python
from src.intake_checker import check_intake, summarize_intakes, collect_evidence_stub
```

### `check_intake(evidence, now_ts, max_evidence_age_seconds=604800, max_future_skew_seconds=300)`

| 参数 | 类型 | 说明 |
|------|------|------|
| `evidence` | `dict` | 键只能是上表中的五个步骤名。值为 `{'status': 'ok'|'failed'|'pending', 'ts': <timestamp>, 'summary': <str>(optional)}` |
| `now_ts` | `int`/`float` | 当前时间戳（秒），**必须是有限且非负的数** |
| `max_evidence_age_seconds` | `int`/`float` | 证据最大允许老化时间，默认 7 天 (604800 s) |
| `max_future_skew_seconds` | `int`/`float` | 允许的未来时间偏差，默认 5 分钟 (300 s) |

#### 返回值（`dict`）

| 字段 | 说明 |
|------|------|
| `verdict` | `"complete"` 或 `"incomplete"` |
| `completed_steps` | 按顺序的已完成（`status == "ok"`）步骤列表 |
| `missing_steps` | 未出现或值为 `None` 的步骤 |
| `failed_steps` | `status == "failed"` 的步骤 |
| `pending_steps` | `status == "pending"` 的步骤 |
| `stale_steps` | `status == "ok"` 且 `now_ts - ts > max_evidence_age_seconds` |
| `future_steps` | `status == "ok"` 且 `ts > now_ts + max_future_skew_seconds` |
| `order_violations` | `[{ "earlier": <step>, "later": <step> }, …]`，相邻的已 `"ok"` 步（跳过非 ok 步比较）后一步时间早于前一步 |
| `secret_like_steps` | 步骤名列表，`summary` 中出现可能的密钥（`sk-<redacted>` 或 `bearer …`） |
| `warnings` | 文字列表，包含 stale / future / order / secret-like 的提示（**不回显原始 summary 内容**） |
| `next_step` | 第一个 **非** `"ok"` 步骤的名称；全部 `"ok"` 时为 `None` |

> **判定规则**  
> - `verdict == "complete"` 当且仅当 **全部 5 步均为 `"ok"`** 且 **不存在 stale / future / order_violations / secret_like_steps**。  
> - 任何异常（缺失、失败、待定、时间问题、顺序问题或发现疑似密钥）均导致 `"incomplete"`。

### `summarize_intakes(results)`

把多个 `check_intake` 的结果汇总。

| 参数 | 类型 |
|------|------|
| `results` | `list`，每项必须是 `check_intake` 返回的 `dict` |

返回：

```json
{
  "total": <int>,
  "complete": <int>,
  "incomplete": <int>
}
```

### `collect_evidence_stub()`

占位函数，调用会抛出 `NotImplementedError`，表示真实的证据采集逻辑不在本仓库实现。

## 使用示例

```python
from src.intake_checker import check_intake, summarize_intakes

# 假数据（时间戳示例为 2023-11-14 22:13:20 UTC）
now = 1_700_000_000  # example timestamp

evidence = {
    "connector_verified": {"status": "ok", "ts": now - 100, "summary": "verified"},
    "pool_endpoint_added": {"status": "ok", "ts": now - 90},
    "registry_routing_written": {"status": "ok", "ts": now - 80},
    "dispatch_task_verified": {"status": "ok", "ts": now - 70},
    "dashboard_synced": {"status": "ok", "ts": now - 60},
}

result = check_intake(evidence, now)
print(result["verdict"])   # -> "complete"

# 多批次汇总
batch = [result, result]  # 两个相同的检查
summary = summarize_intakes(batch)
print(summary)  # {'total': 2, 'complete': 2, 'incomplete': 0}
```

## 与其他模型-lane 项目区别

| 项目 | 关注点 |
|------|--------|
| **model-lane-health-probe** | 实时健康探测（网络/服务可达性） |
| **free-lane-cooldown-tracker** | 冷却期记录与提醒 |
| **quota-panel-staleness-detector** | 面板数据是否过期 |
| **model-lane-intake-completeness-checker** | **接入步骤完整性**（离线、纯函数） |

本项目 **不** 调用任何外部 API，也 **不** 保存或读取真实的密钥、IP、邮箱等敏感信息。

---

## 输入契约与异常

- 非法输入抛异常，不返回 verdict：`evidence` 非 dict 抛 `TypeError`；未知步名/未知字段、非法 `status`、非法时间戳抛 `ValueError`。
- `now_ts`、`max_evidence_age_seconds`、`max_future_skew_seconds` 与每步 `ts` 都必须是有限、非负的 `int`/`float`，`bool` 不算数字。
- `summary` 可省略或为 `None`，否则必须是字符串。异常信息不回显输入值，`warnings` 不回显 `summary` 原文。
- secret-like 检测只覆盖约定形态（`sk-`/`sk-proj-` 长串、`bearer` 长串），是防误贴的护栏，不是任意秘密的保证。
- `summarize_intakes` 每项必须是 `check_intake` 的完整返回 dict（缺字段抛 `ValueError`）。
