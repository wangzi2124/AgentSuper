# 前后端伪代码、缺陷与性能审计报告

- 日期：2026-12-14
- 范围：`backend/`、`frontend/src/` 及相关测试
- 性质：初次审计为只读静态检查与现有测试验证，非完整安全审计；后续修复记录见下文。

## 结论摘要

- **伪代码/占位实现**：未发现明确的 `TODO`、`FIXME` 或以空实现冒充可用能力的主要生产路径。检索到的 `placeholder` 多为表单提示、流式临时消息或有测试覆盖的回退文案；抽象验证器中的 `NotImplementedError` 属于基类接口。
- **初次审计确认的问题**：长会话超过 500 条消息后，前端无法继续取回更早消息；消息 API 返回的分页游标为空（已修复）。
- **初次审计确认的性能风险**：消息 API 先读取并转换整段历史，再截断到请求条数；聊天视图没有虚拟列表，实时事件归约还会复制并线性查找消息列表（已修复或部分优化，详见下表）。
- **初次审计时性能验证不足**：真实模型性能用例受 `HARNESS_SMOKE_MODEL_A` 配置门控且当时未启用；本次修复后已显式运行首 token、简单任务和三路并发门槛。

## 优先项修复状态

| 项目 | 状态 | 修复与剩余事项 |
|---|---|---|
| BUG-01 / PERF-01 | 已修复 | 消息 API 使用 `before_seq` 游标；Repository 在 SQL 层倒序读取最新页/更早页，并以 `limit + 1` 判断是否还有旧消息。集成测试覆盖连续分页、顺序及最后一页。 |
| PERF-02 | 部分修复 | 聊天时间线接入 TanStack Virtual 动态测量；可手动加载更早消息并恢复可见锚点；终态 hydrate 保留已加载的旧历史。流式归约对当前尾消息 O(1) 定位，并只复制当前事件需要修改的集合。为保持 reducer 不可变语义，消息数组仍会在消息更新时浅复制；`renderedMessages` 也仍需过滤已加载的消息，因此超长已加载历史仍有 O(N) 主线程工作量。 |
| PERF-03 | 已补真实模型运行记录 | 显式设置 `HARNESS_SMOKE_MODEL_A=deepseek/deepseek-v4-flash` 后运行真实性能用例：首 token、简单任务和 3 路并发 p95 均通过；PF-07 因未配置不同的 B 模型而跳过。默认测试仍不调用真实模型。会话 coordinator 的队列等待未覆盖。 |

## 发现

> 以下发现描述初次审计时的状态；上述表格记录了当前修复状态。

### BUG-01：长会话早期消息无法通过聊天 API 翻页

**严重度：中（P2）**

`GET /api/v2/session/{id}/message` 的实现将结果限制为最新 `limit` 条，但响应固定返回 `previous: null`、`next: null`；前端 hydrate 固定请求 500 条，也没有后续取旧消息的调用。因此超过上限后，仍在数据库中的更早消息无法从聊天时间线访问。

- API 截断与空游标：[session.py](../backend/app/api/v2/session.py#L369)
- 前端 hydrate 的 500 条限制：[sessionStore.ts](../frontend/src/harness/sessionStore.ts#L153)
- 底层 repository 已支持 `limit` 参数：[repository.py](../backend/app/session/repository.py#L439)

**建议**：提供稳定的 `before_seq`/`after_seq` 游标；API 将排序、过滤和限制下推到 SQL；前端滚动到顶部时按页加载。

### PERF-01：消息接口每次都读取、解码并转换全量历史

**严重度：中（P2）**

`_messages_v2()` 调用 `repo.list_messages(session_id)` 时未传 `limit`，随后遍历并反序列化/转换全部消息，最后才在 Python 中裁剪。历史增长时，每次 hydrate 的数据库读取和转换成本随总消息数线性增长；repository 的 SQL 查询本身支持限制条数，当前接口没有利用。

- 全量读取和后置裁剪：[session.py](../backend/app/api/v2/session.py#L369)
- SQL 查询支持 `limit`：[repository.py](../backend/app/session/repository.py#L439)

**建议**：与 BUG-01 一起改为数据库分页，避免“响应只返回 500 条、服务端仍处理 N 条”的浪费。

### PERF-02：聊天时间线和流式归约对长历史的工作量随消息数增长

**严重度：中（P2，规模相关）**

- `renderedMessages` 对所有消息做过滤，模板对结果逐条渲染，没有虚拟滚动：[V2ChatView.vue](../frontend/src/views/V2ChatView.vue#L910)、[V2ChatView.vue](../frontend/src/views/V2ChatView.vue#L1278)。
- 每个 SSE 事件都会复制 runtime 的消息数组；更新 assistant 消息时再对消息列表线性查找：[runtime.ts](../frontend/src/harness/runtime.ts#L118)、[runtime.ts](../frontend/src/harness/runtime.ts#L132)。流式 delta 高频到达且会话很长时，会增加主线程与渲染成本。

**建议**：消息数量较大时采用虚拟列表；流式更新按消息 ID 建索引或缩小不可变更新范围，并增加“大历史 + 高频 delta”的基准用例。

### PERF-03：真实模型性能门槛未在本次环境验证

**严重度：验证缺口（P2）**

- 假模型性能冒烟只检查本地 `/chat` 的 P50 和健康端点延迟：[test_perf_smoke.py](../backend/tests/perf/test_perf_smoke.py#L1)。
- 真实首 token、简单任务、token/cost 和模型切换测试存在，但受 `HARNESS_SMOKE_MODEL_A` 门控：[test_harness_perf.py](../backend/tests/perf/test_harness_perf.py#L75)。
- 本次有效配置中 `llm_model` 已配置，但 `harness_smoke_model_a/b` 未配置，所以不能据此宣称真实性能达标；真实并发负载下的 p95/队列等待也未由本次冒烟覆盖。

前端构建通过，但构建产物中 `V2ChatView` 为 259.33 kB（gzip 84.80 kB），`MetricGauge` 为 338.58 kB（gzip 115.98 kB）。当前它们是分离 chunk；没有发现配置了 bundle-size 门槛，因此这是需要持续监测的体积指标，不单独判为缺陷。

## 已知未完成项（不是伪代码）

- **预算严格预扣**：当前仍是调用后结算；仓库文档已记录该差异。
- **MCP OAuth**：scope 升级与 CIMD 尚未实现；OAuth 主链路已有代码。
- **长历史前端增量计算**：当前保留不可变 reducer 语义，每次消息更新仍浅复制消息数组；虚拟列表降低 DOM 数量，但过滤和数组复制仍随已加载历史线性增长。
- **真实性能边界**：已实跑首 token、简单任务与 3 路并发 p95；会话 coordinator 队列等待尚未测量，跨模型切换需配置两个不同模型后验收。

## 验证记录

- 后端：`pytest tests\unit tests\contract tests\reliability tests\security -q` 通过（退出码 0；有跳过用例及依赖告警）。
- 后端性能冒烟：`pytest tests\perf\test_perf_smoke.py -q`，2 项通过。
- 前端：`npm test -- --reporter=dot`，141 项通过、110 项跳过；测试输出有 `MobileShell` 的 `router-view` 未注册警告，但测试通过，暂不判为生产缺陷。
- 前端：`npm run build` 通过（包含 `vue-tsc -b`）。
- 本次审计未修改业务代码；工作区状态在报告生成前干净。

## 修复后验证

- 后端：`pytest tests\integration\test_v2_api.py tests\unit\test_compaction_checkpoint.py -q`，17 项通过。
- 后端真实性能：显式设置 `HARNESS_SMOKE_MODEL_A=deepseek/deepseek-v4-flash` 后运行 `pytest tests\perf\test_harness_perf.py -q -s`，9 项通过、PF-07 因缺少不同的 B 模型而跳过。实测首 token `0.924s`；简单任务 `1.023s`、641 tokens、成本 `$0.00021291`；3 路并发 p95 `0.979s`、合计 1,941 tokens、成本 `$0.00064857`。门槛分别为首 token `< 2.5s`、简单任务 `< 8s`、并发 p95 `< 15s`。
- 前端：`npm test`，143 项通过、110 项跳过。
- 前端：`npm run build` 通过（含 `vue-tsc -b`）。
- `git diff --check` 通过。构建过程仅生成本地 `frontend/dist/` 产物，没有将其加入改动。

## 优先处理建议

1. 已完成：消息 API 游标分页与 SQL 层限量读取。
2. 已部分完成：虚拟滚动、旧消息加载和流式归约优化；后续可用增量视图或受控事件批处理进一步降低每次 delta 的 O(N) 工作量。
3. 已部分完成：真实首 token / 简单任务 / 三路并发 p95 门槛可显式运行并打印耗时、token 与成本，默认 CI 不产生模型调用；跨模型切换仍需配置两个不同模型，coordinator 队列等待还需专项测量。
4. 后续单独排期预算预扣与 MCP OAuth scope/CIMD，不应将它们误标成已完成能力。
