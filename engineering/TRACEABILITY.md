> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# 需求追踪矩阵

> 文档编号：TRACEABILITY
> 文档状态：模型生成（基于客户输入，待确认）
> 生成时间：2026-10-03T11:31:56.338Z
> 数据来源：需求、功能、页面、API、数据、测试和开发任务

> 数据边界：本文档只记录客户本次输入、模型结构化输出和明确的文档关联。未知内容不会被当作已经发生的业务事实；所有“待确认”项必须经过项目相关方评审。
## 1. 追踪关系

| 需求 | 功能 | 页面 | API | 实体 | 测试 | 任务 | 状态 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AC-001 | FEAT-001 | SCR-STRATEGY-INTENT | API-001 | Project | TEST-001、TEST-002、TEST-003、TEST-004、TEST-006、TEST-007、TEST-008 | TASK-001 | 待确认 | 场景 actorId 与 actors.id 一致性由项目编排服务与前端记录页共同保证，待确认项标注规则需评审确认 |
| AC-002 | FEAT-002 | SCR-STRATEGY-ROLE | API-003 | ChecklistItem | TEST-005 | TASK-002 | 待确认 | 场景 steps 数量与字数要求通过清单生成服务与角色边界页展示，待确认项需逐项核对 |
| AC-003 | FEAT-003 | SCR-STRATEGY-SCOPE | API-003 | ChecklistItem | TEST-005 | TASK-003 | 待确认 | success 产出物为待确认清单或假设清单，由假设与范围外事项管理服务写入并标注来源场景 |
| AC-004 | FEAT-005 | SCR-EXEC-OUTSCOPE | API-003 | ChecklistItem | TEST-005 | TASK-003 | 待确认 | exceptions 覆盖客户信息缺失或要求跳过确认的情形，由范围外事项清单与验证动作清单承载 |
| AC-005 | FEAT-008 | SCR-SUMMARY | API-003 | AuditEvent | TEST-005、TEST-010 | TASK-012 | 待确认 | 所有未知信息必须标注待确认且不得编造，由汇总清单与全文检索核对验证 |
| AC-006 | FEAT-008 | SCR-SUMMARY | API-002 | Project | TEST-009 | TASK-012 | 待确认 | scenarios 与 acceptanceCriteria 数量及 ID 唯一性由追踪矩阵文档核对 |
| AC-001 | FEAT-004 | SCR-EXEC-SCOPE | API-003 | ChecklistItem | TEST-005 | TASK-007 | 待确认 | 交易执行范围待确认问题清单由执行范围页展示并关联真实 actorId |
| AC-003 | FEAT-006 | SCR-DATA-SCOPE | API-003 | ChecklistItem | TEST-005 | TASK-008 | 待确认 | 数据合规待确认问题清单由数据合规页展示并标注来源场景 |
| AC-005 | FEAT-007 | SCR-DATA-OUTSCOPE | API-003 | AuditEvent | TEST-010 | TASK-010 | 待确认 | 不得编造外部数据由数据合规范围外事项清单与脱敏日志检查共同保证 |
| AC-001 | FEAT-004 | SCR-EXEC-INTENT | API-001 | Project | TEST-001 | TASK-001 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
| AC-001 | FEAT-006 | SCR-DATA-INTENT | API-001 | Project | TEST-001 | TASK-001 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
| AC-001 | FEAT-001 | SCR-STRATEGY-INTENT | API-001 | Project | TEST-001 | TASK-004 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
| AC-001 | FEAT-001 | SCR-STRATEGY-INTENT | API-001 | Project | TEST-001 | TASK-005 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
| AC-001 | FEAT-001 | SCR-STRATEGY-INTENT | API-001 | Project | TEST-001 | TASK-006 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
| AC-001 | FEAT-001 | SCR-STRATEGY-INTENT | API-001 | Project | TEST-001 | TASK-009 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
| AC-001 | FEAT-001 | SCR-STRATEGY-INTENT | API-001 | Project | TEST-001 | TASK-011 | 待确认 | 待确认：系统依据当前项目已存在的对象和声明关系生成追踪候选，需在评审中确认。 |
## 2. 校验规则

- 每个需求必须能够定位到功能、测试和任务。
- 引用的功能、页面、API、实体、测试和任务 ID 必须真实存在。
- 缺少关联时标记待确认，不使用标题相似度自动填充。
- 修改任一关联对象后重新执行追踪检查。
