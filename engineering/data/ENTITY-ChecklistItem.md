> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# 数据实体 ChecklistItem

> 文档编号：ENTITY-ChecklistItem
> 文档状态：模型生成（基于客户输入，待确认）
> 生成时间：2026-10-03T11:31:56.338Z
> 数据来源：数据模型设计

> 数据边界：本文档只记录客户本次输入、模型结构化输出和明确的文档关联。未知内容不会被当作已经发生的业务事实；所有“待确认”项必须经过项目相关方评审。
## 1. 实体定义

- 用途：记录策略、执行与数据三个方向的待确认项、假设与范围外事项，并关联来源场景与待确认状态。
- 主键：id
- 索引：projectId + direction，用于按方向查询清单；projectId + status，用于统计待确认项数量
- 关系：多个 ChecklistItem 属于一个 Project；一个 ChecklistItem 可关联一个来源场景
- 留存与删除：保留期限与归档策略待确认；删除时需保留审计记录；备份副本需按租户隔离。
## 2. 字段

| 字段 | 类型 | 必填 | 描述 | 来源 |
| --- | --- | --- | --- | --- |
| id | string | 是 | 清单项标识，服务端生成且全局唯一 | 服务端生成 |
| projectId | string | 是 | 所属项目标识，关联 Project.id | 项目上下文 |
| direction | string | 是 | 清单方向，取值 strategy、execution 或 data | 清单生成服务 |
| title | string | 是 | 待确认项或假设的标题 | 清单生成服务 |
| status | string | 是 | 待确认状态，取值 pending、confirmed 或 deferred | 人工确认或系统计算 |
| sourceScenarioId | string | 否 | 来源场景标识，用于追溯待确认项出处 | 需求拆解结果 |
## 3. 索引、关系与约束

**索引**

- projectId + direction，用于按方向查询清单
- projectId + status，用于统计待确认项数量

**关系**

- 多个 ChecklistItem 属于一个 Project
- 一个 ChecklistItem 可关联一个来源场景

**约束**

- direction 只能取 strategy、execution 或 data
- status 只能取 pending、confirmed 或 deferred
## 4. 生命周期

**状态与生命周期步骤**

- 由清单生成服务创建并初始化为 pending
- 人工确认后更新为 confirmed 或 deferred
- 项目归档时随项目一并归档
- 删除前执行授权和审计
## 5. 数据边界

只保存业务需要且获得授权的数据。生产数据、个人信息、留存期限和删除权必须由项目相关方确认；本文档不把建议写成已发生事实。
## 6. 验收要求

- 字段约束和 API 契约一致。
- 索引、关系、约束和迁移策略已经评审。
- 生命周期状态可以被服务端和审计日志观察。
- 留存、脱敏、删除和备份规则已经确认。
