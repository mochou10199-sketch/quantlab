> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# 状态转换图

## STATE-001 · 项目生成状态

```mermaid
flowchart LR
  S0["draft（初始）"]
  S1["queued"]
  S2["running"]
  S3["waiting_confirmation"]
  S4["succeeded（终态）"]
  S5["failed（终态）"]
  S0 -->|"submit"| S1
  S1 -->|"worker_started"| S2
  S2 -->|"quality_gate_passed"| S3
  S2 -->|"model_error"| S5
  S3 -->|"confirm"| S4
```

守卫和副作用详见 STATE-TRANSITIONS.json。
