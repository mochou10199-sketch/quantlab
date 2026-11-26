> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# API-003 GET /api/projects/{projectId}/checklist

> 文档编号：API-003
> 文档状态：模型生成（基于客户输入，待确认）
> 生成时间：2026-10-03T11:31:56.338Z
> 数据来源：API 接口契约

> 数据边界：本文档只记录客户本次输入、模型结构化输出和明确的文档关联。未知内容不会被当作已经发生的业务事实；所有“待确认”项必须经过项目相关方评审。
## 1. 接口定义

- 方法：GET
- 路径：/api/projects/{projectId}/checklist
- 用途：对指定项目查询策略、执行与数据三个方向的待确认项、假设与范围外事项清单
- 认证与权限：需认证；按租户隔离项目；仅项目所属租户可读，未认证返回 401，无权限返回 403。
- 幂等策略：GET 为幂等查询；相同 projectId 与 direction 返回相同结果；不产生副作用。
- 超时策略：同步查询在 2 秒内返回；超时返回 504 并提示重试；具体目标待确认。
- 重试策略：仅对网络错误、429 和 5xx 做有限次数指数退避；400、401、403 和 404 不盲目重试。
- 限流策略：按租户和用户限制查询频率，超过限制返回 429 和 Retry-After；容量阈值待压测确认。
- 副作用：无写入副作用；仅记录访问审计事件。
## 2. 请求契约

| 字段 | 类型 | 必填 | 描述 | 示例 |
| --- | --- | --- | --- | --- |
| projectId | string | 是 | 项目标识，路径参数 | prj_01J7EXAMPLE |
| direction | string | 否 | 筛选方向，取值 strategy、execution、data 或 all | all |
| includeOutOfScope | boolean | 否 | 是否包含范围外事项 | true |
## 3. 响应契约

成功状态：200

| 字段 | 类型 | 必返 | 描述 | 示例 |
| --- | --- | --- | --- | --- |
| projectId | string | 是 | 项目标识 | prj_01J7EXAMPLE |
| items | array | 是 | 待确认项列表，每项包含方向、标题、待确认状态与来源场景 | [{"direction":"strategy","title":"AI在策略中的决策角色待确认","status":"pending","sourceScenarioId":"SCN-001"}] |
| outOfScopeItems | array | 否 | 范围外事项列表，每项包含方向、标题与原因 | [{"direction":"data","title":"不编造外部数据源","reason":"客户未确认数据来源与合规要求"}] |
## 4. 错误契约

| 错误码 | 发生条件 | 响应 |
| --- | --- | --- |
| 400 | 当 projectId 缺失或 direction 取值不在允许集合内时触发 | 返回字段级错误、字段路径和 requestId |
| 401/403 | 当请求未认证或当前角色无权限读取该项目清单时触发 | 不泄露资源存在性并返回统一错误结构 |
| 404/5xx | 当项目不存在或清单生成服务查询失败时触发 | 返回可重试标记和任务状态查询入口 |
## 5. 请求与响应示例

请求示例：

```json
{"projectId":"prj_01J7EXAMPLE","direction":"all","includeOutOfScope":true}
```

响应示例：

```json
{"projectId":"prj_01J7EXAMPLE","items":[{"direction":"strategy","title":"AI在策略中的决策角色待确认","status":"pending","sourceScenarioId":"SCN-001"}],"outOfScopeItems":[{"direction":"data","title":"不编造外部数据源","reason":"客户未确认数据来源与合规要求"}]}
```
## 6. 验收要求

- 请求和响应字段与数据模型一致。
- 所有错误都能被前端显示或被任务系统记录。
- 超时、重试、幂等、限流和副作用经过接口测试。
- 示例可以通过 JSON Schema 或契约测试校验。
