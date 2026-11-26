> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# 数据字典

## Project

用途：保存客户原始想法、项目状态与当前版本引用，作为需求拆解流程的根实体。

主键：id

| 字段 | 类型 | 必填 | 含义 | 来源 |
| --- | --- | --- | --- | --- |
| id | string | 是 | 项目标识，服务端生成且全局唯一 | 服务端生成 |
| idea | string | 是 | 客户原始想法，保留原文用于追溯且限制长度 | 客户输入 |
| status | string | 是 | 当前生成状态，取值来自项目生成状态机 | 编排服务计算 |
| currentVersionId | string | 否 | 当前有效项目版本；失败时不得指向未通过校验的版本 | 版本服务生成 |
| tenantId | string | 是 | 租户标识，用于隔离项目数据 | 认证上下文 |

关系：一个 Project 有多个 ProjectVersion；一个 Project 有多个 ChecklistItem

约束：idea 非空且长度在产品契约范围内；status 只能取状态机定义值

索引：tenantId + updatedAt，用于租户项目列表；status + updatedAt，用于任务监控

生命周期：创建草稿并记录客户原始想法；提交后生成版本并进入 queued 或 running；失败保留输入但不产生有效产物；删除前执行授权和审计

保留：保留期限、租户隔离、删除权、备份副本和脱敏规则待确认；任何个人信息不得默认永久保存。

## ChecklistItem

用途：记录策略、执行与数据三个方向的待确认项、假设与范围外事项，并关联来源场景与待确认状态。

主键：id

| 字段 | 类型 | 必填 | 含义 | 来源 |
| --- | --- | --- | --- | --- |
| id | string | 是 | 清单项标识，服务端生成且全局唯一 | 服务端生成 |
| projectId | string | 是 | 所属项目标识，关联 Project.id | 项目上下文 |
| direction | string | 是 | 清单方向，取值 strategy、execution 或 data | 清单生成服务 |
| title | string | 是 | 待确认项或假设的标题 | 清单生成服务 |
| status | string | 是 | 待确认状态，取值 pending、confirmed 或 deferred | 人工确认或系统计算 |
| sourceScenarioId | string | 否 | 来源场景标识，用于追溯待确认项出处 | 需求拆解结果 |

关系：多个 ChecklistItem 属于一个 Project；一个 ChecklistItem 可关联一个来源场景

约束：direction 只能取 strategy、execution 或 data；status 只能取 pending、confirmed 或 deferred

索引：projectId + direction，用于按方向查询清单；projectId + status，用于统计待确认项数量

生命周期：由清单生成服务创建并初始化为 pending；人工确认后更新为 confirmed 或 deferred；项目归档时随项目一并归档；删除前执行授权和审计

保留：保留期限与归档策略待确认；删除时需保留审计记录；备份副本需按租户隔离。

## AuditEvent

用途：记录项目创建、状态流转、人工确认与清单变更等关键操作，用于追溯与合规审计。

主键：id

| 字段 | 类型 | 必填 | 含义 | 来源 |
| --- | --- | --- | --- | --- |
| id | string | 是 | 审计事件标识，服务端生成且全局唯一 | 服务端生成 |
| projectId | string | 是 | 关联项目标识，关联 Project.id | 项目上下文 |
| eventType | string | 是 | 事件类型，取值 project_created、status_changed、checklist_updated 或 manual_takeover | 服务端记录 |
| actorId | string | 否 | 操作者标识；系统自动操作时可为空 | 认证上下文 |
| occurredAt | string | 是 | 事件发生时间，ISO 8601 格式 | 服务端生成 |

关系：多个 AuditEvent 属于一个 Project；一个 AuditEvent 可关联一个操作者

约束：eventType 只能取允许集合内的值；occurredAt 必须为合法 ISO 8601 时间

索引：projectId + occurredAt，用于按项目查询审计轨迹；eventType + occurredAt，用于按事件类型统计

生命周期：由服务端在关键操作时创建；运行中持续追加且不可修改；项目归档时随项目一并归档；删除前执行授权和审计

保留：审计事件保留期限待确认；归档后不得修改；删除需保留最小审计记录并符合合规要求。
