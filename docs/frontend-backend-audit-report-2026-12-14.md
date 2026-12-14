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
04| PERF-02 | 部分修复 | 聊天时间线接入 TanStack Virtual 动态测量；可手动加载更早消息并恢复可见锚点；终态 hydrate 保留已加载的旧历史。流式归约对当前尾消息 O(1) 定位，并只复制当前事件需要修改的集合。新增 16ms 流式 delta 合并；最新 10k 历史基准中 reducer p95 从 0.0196ms/delta 降至 0.0060ms/delta，时间线过滤摊销从 0.6450ms/delta 降至 0.0402ms/delta。仍需浏览器级滚动验收；不可变消息数组复制和过滤仍随已加载历史 O(N)。 |
| PERF-03 | 部分完成 | 显式设置 `HARNESS_SMOKE_MODEL_A=deepseek/deepseek-v4-flash` 后运行真实性能用例：首 token、简单任务和 3 路并发 p95 均通过；PF-07 因未配置不同的 B 模型而跳过。默认测试仍不调用真实模型。会话 coordinator 的真实队列等待尚未覆盖。 |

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
- **长历史前端增量计算**：流式文本/推理 delta 在 16ms 窗口内批量归约，并在非 delta 事件前同步 flush；每批仍浅复制消息数组，时间线过滤也仍随已加载历史线性增长。
- **真实性能边界**：已实跑首 token、简单任务与 3 路并发 p95；会话 coordinator 队列等待尚未测量，跨模型切换需配置两个不同模型后验收。
- **虚拟列表浏览器验收**：后端恢复后，用 1,205 条合成历史会话完成桌面端分页冒烟：首屏和两次“加载更早”均可用，最后一页后按钮消失，首个前插锚点实测偏移保持 22px（误差 0px），虚拟列表只挂载约 24 行。第二次前插曾在请求结束后立即观察到 95px 偏移，稍后同一行回到原位；因此动态测量期间的稳定性仍未完全验收。此前 390px 移动视口基础布局无横向溢出，但未覆盖移动端连续翻页。测试会话已删除。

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

### 本轮后续验收（长历史流式处理）

- `applyV2Events()` 合并连续且属于同一 assistant/ordinal 的文本或推理 delta；每个原始 event ID 仍进入幂等集合，durable seq 逐个推进。Session store 每 16ms flush 一批，任何非 delta 事件到达前先同步 flush，保留事件顺序。
- 对 500 / 5,000 / 10,000 条历史、250 个 delta 的基准，以 10 个 delta 为一组对比直接处理和批处理。最新一轮结果：

  | 已加载历史 | reducer 直接 p95 (ms/delta) | reducer 批处理摊销 p95 | 过滤直接 p95 (ms/delta) | 过滤批处理摊销 p95 |
  |---:|---:|---:|---:|---:|
  | 500 | 0.0079 | 0.0072 | 0.0433 | 0.0065 |
  | 5,000 | 0.0206 | 0.0050 | 0.4060 | 0.0362 |
  | 10,000 | 0.0196 | 0.0060 | 0.6450 | 0.0402 |

  此基准衡量 reducer 与过滤函数，不等同真实浏览器帧率；结果受运行环境影响，应关注同轮直接处理与批处理对比。
- 补充滚动锚点纯逻辑回归：更早页前插后，同一 message ID 的视口偏移保持不变；store 测试覆盖 delta 在后续非 delta 事件前 flush，以及 hydrate 期间的事件缓冲，避免历史替换丢失实时 delta。
- 最新前端验证：`npm test` 为 148 passed、110 skipped（29 个测试文件通过、2 个跳过）；`npm run build`（含 `vue-tsc -b`）通过；目标 runtime/sessionStore/performance 测试通过；`git diff --check` 通过。

## 下一阶段处理路线

以下只覆盖尚未完成的事项。建议先完成 P1 的性能与 UX 验收，再分别排期预算治理和 OAuth 扩展；不要把这些独立项目混成一个大改动。

| 优先级 | 后续任务 | 主要改动范围 | 完成标准 / 验收 |
|---|---|---|---|
| P1 | 消除长历史流式更新的主要 O(N) 工作 | [runtime.ts](../frontend/src/harness/runtime.ts)、[V2ChatView.vue](../frontend/src/views/V2ChatView.vue) | **部分完成**：已建立 500/5k/10k 基准并做 16ms delta 批处理，保留 event ID、durable seq 和不变式；当前实测 reducer 与过滤摊销 p95 均下降。数组复制/全量过滤仍为 O(N)，需据真实会话火焰图决定是否继续做增量视图缓存。 |
| P1 | 补虚拟列表浏览器级回归 | [V2ChatView.vue](../frontend/src/views/V2ChatView.vue)、前端测试 | **部分完成**：锚点数学单测已补；1,205 条桌面浏览器会话完成首屏与两次翻页，首个锚点误差 0px、最后一页按钮消失；第二次翻页出现过短暂 95px 偏移，需稳定等待/事件驱动的 DOM 回归覆盖。刷新后旧页重新从最新 500 条 hydrate 属分页预期；移动端目前只通过 390px 无横向溢出的基础检查，尚缺连续翻页验收。 |
| P1 | 测量真实会话队列等待 | [test_harness_perf.py](../backend/tests/perf/test_harness_perf.py) 及 v2 coordinator 集成测试 | 现有 PF08 测的是 3 个并发 `run_tool_loop`，不等同 durable inbox/coordinator 队列。新增显式 opt-in 的端到端用例，分别记录 enqueue→执行开始、首个 delta、完整回合耗时及 p95；未设置模型变量时必须 skip，不发真实请求。 |
| P2 | 完成双模型切换性能验收 | [test_harness_perf.py](../backend/tests/perf/test_harness_perf.py) | 设置两个不同且均可访问的模型 ID 后运行 PF07，记录切换耗时和切换前后模型；没有 B 模型时保持明确 skip，不能回退到 A 模型并误报切换成功。 |
| P2 | 设计并实现预算调用前预留 | `harness/budget.py`、模型调用入口及相关 API/测试 | 先明确预留口径、并发原子性、失败/超时/重试的释放规则，再实现“调用前预留 → 调用后按实际 usage 结算 → 释放未用额度”。并发请求不得突破会话上限；无 usage、重试、取消及进程中断都要有明确结果。保持累计预算不清零，更新相关契约和配置文档。 |
| P2 | 补齐 MCP OAuth scope 升级与 CIMD | `backend/app/mcp/oauth.py`、MCP API 与安全测试 | 对 `insufficient_scope` 明确发起增量授权；CIMD 元数据抓取须复用出站/SSRF 防护，校验 URL、响应类型、缓存与 issuer/client 绑定。覆盖恶意内网地址、重定向、错误 scope、令牌隔离和回归；作为独立安全变更评审。 |

### 推荐执行顺序

1. **先做 P1 长历史基线和优化**：基线与受控批处理已完成；继续优化前应先从真实会话确认 O(N) 的数组复制/过滤已构成可感知瓶颈，不要改成共享 runtime 原地修改。
2. **并行补虚拟列表 E2E**：后端会话 API 已恢复可用；仍要稳定复验锚点延迟偏移，并自动检查全量连续翻页无重复/遗漏、hydrate 与移动端翻页。
3. **完善真实性能门槛**：PF01/PF02/PF08 已用 DeepSeek 配置实跑通过；下一轮仍需在有两个不同模型时运行 PF07，并增加 coordinator 级排队测量。默认 CI 继续保持不产生模型费用。
4. **预算预留先定契约再写代码**：这是并发计费语义变化，需单独确认额度不足时的拒绝/降级行为，避免只加锁但没有定义预留和回滚。
5. **OAuth 单独做安全阶段**：scope 升级与 CIMD 有独立的网络信任边界，完成 SSRF 与令牌隔离验证后再视为上线就绪。

### 当前不需要重复处理

- 初次审计未发现主要生产链路中的明显伪代码或空实现；没有新的证据前，无需为了搜索 `TODO` 扩大改动范围。
- 消息 API 的 SQL 游标分页、旧消息前端加载和基础虚拟化已实现；后续重点是剩余性能与真实浏览器行为验收，而不是重写分页。
