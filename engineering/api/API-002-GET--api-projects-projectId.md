> 方案草稿 · 待技术评审。此包用于沟通和研发接手，不代表技术风险已验证、正式交付已确认或可以直接上线。

# API-002 GET /api/projects/{projectId}

> 文档编号：API-002
> 文档状态：模型生成（基于客户输入，待确认）
> 生成时间：2026-10-03T11:31:56.338Z
> 数据来源：API 接口契约

> 数据边界：本文档只记录客户本次输入、模型结构化输出和明确的文档关联。未知内容不会被当作已经发生的业务事实；所有“待确认”项必须经过项目相关方评审。
## 1. 接口定义

- 方法：GET
- 路径：/api/projects/{projectId}
- 用途：对指定项目查询当前状态、版本与待确认项摘要
- 认证与权限：需认证；按租户隔离项目；仅项目所属租户可读，未认证返回 401，无权限返回 403。
- 幂等策略：GET 为幂等查询；相同 projectId 与 sourceVersion 返回相同结果；不产生副作用。
- 超时策略：同步查询在 2 秒内返回；超时返回 504 并提示重试；具体目标待确认。
- 重试策略：仅对网络错误、429 和 5xx 做有限次数指数退避；400、401、403 和 404 不盲目重试。
- 限流策略：按租户和用户限制查询频率，超过限制返回 429 和 Retry-After；容量阈值待压测确认。
- 副作用：无写入副作用；仅记录访问审计事件。
## 2. 请求契约

| 字段 | 类型 | 必填 | 描述 | 示例 |
| --- | --- | --- | --- | --- |
| projectId | string | 是 | 项目标识，路径参数 | prj_01J7EXAMPLE |
| sourceVersion | string | 否 | 客户端已知版本，用于条件查询 | 0.1.0 |
| includeChecklist | boolean | 否 | 是否在响应中包含待确认清单摘要 | true |
## 3. 响应契约

成功状态：200

| 字段 | 类型 | 必返 | 描述 | 示例 |
| --- | --- | --- | --- | --- |
| projectId | string | 是 | 项目标识 | prj_01J7EXAMPLE |
| status | string | 是 | 当前项目状态，取值来自项目生成状态机 | waiting_confirmation |
| currentVersionId | string | 否 | 当前有效项目版本；失败时不得指向未通过校验的版本 | ver_01J7EXAMPLE |
## 4. 错误契约

| 错误码 | 发生条件 | 响应 |
| --- | --- | --- |
| 400 | 当 projectId 缺失或 sourceVersion 格式不符合契约时触发 | 返回字段级错误、字段路径和 requestId |
| 401/403 | 当请求未认证或当前角色无权限读取该项目时触发 | 不泄露资源存在性并返回统一错误结构 |
| 404/5xx | 当项目不存在或项目仓储查询失败时触发 | 返回可重试标记和任务状态查询入口 |
## 5. 请求与响应示例

请求示例：

```json
{"projectId":"prj_01J7EXAMPLE","sourceVersion":"0.1.0","includeChecklist":true}
```

响应示例：

```json
{"projectId":"prj_01J7EXAMPLE","status":"waiting_confirmation","currentVersionId":"ver_01J7EXAMPLE","checklistSummary":{"strategy":3,"execution":2,"data":2}}
```
## 6. 验收要求

- 请求和响应字段与数据模型一致。
- 所有错误都能被前端显示或被任务系统记录。
- 超时、重试、幂等、限流和副作用经过接口测试。
- 示例可以通过 JSON Schema 或契约测试校验。
