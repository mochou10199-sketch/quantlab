> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# 跨文档语义审计

状态：completed；检查时间：2026-10-03T11:32:05.312Z。模型审计发现需人工处理，不是外部事实验证。

| 发现 | 类别 | 等级 | 说明 | 证据一 | 证据二 | 修订建议 | 处理 | 理由 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SEM-001 | 业务规则 | blocker | FEAT-001 业务规则要求缺失信息标注待确认并提示实施前由相关人员核对，但 RULE-001 与 RULE-002 的 testIds 未包含 TEST-005，导致清单结构校验用例未覆盖该业务规则，规则与测试追踪存在遗漏。 | RULE-002: 任何缺失信息必须标注为待确认项并提示实施前由相关人员核对 | TEST-005: 清单结构符合 ChecklistItem 契约，所有未知信息标注为 pending | 在 RULE-002 的 testIds 中补充 TEST-005，或在 TEST-005 中增加对缺失信息待确认标注与核对提示的断言，并更新追踪矩阵。 | open |  |
| SEM-002 | 字段 | warning | API-003 响应字段 items 描述要求每项包含来源场景，但 ChecklistItem 的 sourceScenarioId 为可选字段，接口契约与实体必填约束不一致，可能导致来源场景缺失时仍通过校验。 | API-003: 每项包含方向、标题、待确认状态与来源场景 | ENTITY:ChecklistItem: 来源场景标识，用于追溯待确认项出处 | 明确 sourceScenarioId 在清单接口响应中是否必填；若必填，应在 ChecklistItem 约束中同步标注必填并补充校验用例。 | open |  |
| SEM-003 | 状态 | warning | STATE-001 的 waiting_confirmation 到 succeeded 转换守卫要求相关方确认待确认项与假设清单，但 ChecklistItem 状态允许 deferred，未说明 deferred 项是否满足确认门，状态机与清单状态语义存在遗漏。 | STATE-001: 相关方确认待确认项与假设清单 | ENTITY:ChecklistItem: status 只能取 pending、confirmed 或 deferred | 补充说明 deferred 项是否计入确认门通过条件，并在状态机守卫或清单状态定义中明确 deferred 的处理规则与验证用例。 | open |  |
| SEM-004 | 验收 | warning | AC-006 要求 scenarios 至少3个且 acceptanceCriteria 至少5个，但 FEAT-008 的 acceptanceCriteria 仅列出4条，功能级验收标准数量与 AC-006 的数量要求存在遗漏。 | AC-006: scenarios至少3个且acceptanceCriteria至少5个，所有ID唯一且不重复 | FEAT-008: scenarios至少3个且acceptanceCriteria至少5个，所有ID唯一且不重复 | 核对 FEAT-008 的 acceptanceCriteria 是否应补充至至少5条，或明确 AC-006 的数量要求仅适用于场景级验收标准并更新追踪矩阵。 | open |  |
| SEM-005 | 任务 | warning | TASK-003 验收要求 outOfScopeItems 包含 direction、title 与 reason，但 API-003 的 outOfScopeItems 字段描述未声明 reason 为必填，任务验收与接口字段约束存在遗漏。 | TASK-003: GET /api/projects/{projectId}/checklist 的 outOfScopeItems 包含 direction、title 与 reason | API-003: 范围外事项列表，每项包含方向、标题与原因 | 在 API-003 的 outOfScopeItems 字段描述中明确 reason 是否必填，并补充契约测试断言 reason 存在且非空。 | open |  |
| SEM-006 | 权限 | warning | SEC-002 要求越权返回 403 或 404 且不泄露资源存在性，但 API-002 错误定义仅列出 401/403 与 404/5xx，未说明 404 是否用于越权场景，权限错误语义与安全控制存在遗漏。 | SEC-002: 使用租户 A 的凭证访问租户 B 的 projectId，断言返回 403 或 404 | API-002: 当请求未认证或当前角色无权限读取该项目时触发 | 在 API-002 错误定义中明确越权访问返回 403 还是 404 的策略，并补充对应安全测试断言与响应体字段白名单。 | open |  |
