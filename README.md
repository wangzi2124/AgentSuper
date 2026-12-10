# Knowledge Base System 鈥?RAG + Agent Harness

鍩轰簬 RAG 鐨勭煡璇嗗簱闂瓟涓庡 Agent 鎵ц绯荤粺銆傚悗绔敤 LangGraph 缂栨帓妫€绱€佽鍒掋€佸伐鍏锋墽琛屼笌涓婁笅鏂囧帇缂╋紱鍓嶇鐢?Vue 3 + Harness 浜嬩欢灞傛覆鏌撳 Agent 娴佸紡杩囩▼銆?

> 浜虹被鍏ュ彛锛氭湰鏂囦欢銆侰oding agent 鍏ュ彛锛歔`AGENTS.md`](AGENTS.md)銆?
> 鏋舵瀯鏉冨▉锛歔`docs/harness-architecture-design.md`](docs/harness-architecture-design.md)銆傞獙鏀?宸窛锛歔`docs/harness-design-gap-matrix.md`](docs/harness-design-gap-matrix.md)銆?

---

## 涓轰粈涔堟槸 Harness

涓嶅悓妯″瀷瀵瑰伐鍏疯皟鐢ㄧ殑鏀寔宸紓寰堝ぇ锛氭湁鐨勫師鐢熻繑鍥?`tool_calls`锛屾湁鐨勫彧鑳借緭鍑烘枃鏈€侶arness 鎶婂樊寮傛敹鍦ㄤ竴灞傦細

- **鍗忚閫傞厤**锛氬師鐢?`tool_calls` 涓庢枃鏈畾鐣岀涓ゆ潯璺緞缁熶竴鎴?`ToolCall(id, name, arguments)`銆?
- **涓婁笅鏂囪繛缁?*锛氭ā鍨嬪垏鎹㈡椂澶囦唤鍘熸枃銆佸帇缂╂憳瑕併€佸洖濉簿纭€笺€佸師瀛愬啓缁戝畾锛涘け璐ュ洖婊氥€?
- **鍙帶鎴愭湰**锛氬帇缂╅棬绂併€佹墖鍑洪棬绂併€乣BudgetLedger`銆?0 涓伐鍏蜂笂闄愩€?
- **鍙仮澶?*锛氱‘瀹氭€?tool id銆乣turn_id + seq` 浜嬩欢銆乧heckpoint 鎭㈠銆侀敊璇垎绫讳笌閲嶈瘯銆?
- **鍙祴**锛氱湡瀹炴ā鍨?E2E / 鎬ц兘椤逛笌鍋囨ā鍨嬪洖褰掑垎绂伙紝榛樿 CI 涓嶇儳 token銆?

---

## 鏍稿績鑳藉姏

| 鑳藉姏 | 璇存槑 |
| --- | --- |
| **Agent Harness** | 鍘熺敓/鏂囨湰鍙岃矾寰勫伐鍏疯皟鐢ㄣ€佸巻鍙插綊涓€鍖栥€佹祦寮忔墽琛屻€佺‘瀹氭€?tool id |
| **蹇€熷瘨鏆?浠嬬粛** | 鈥滀綘濂?璋㈣阿/绠€鍗曚粙缁?浣犳槸璋?浣犺兘鍋氫粈涔堚€濊蛋鍥哄畾妯℃澘锛屼笉璋冪敤妯″瀷 |
| **Ollama 鍏煎** | 鍘熺敓 tools 涓庢棤 tools 鏂囨湰鍥為€€鍙岃矾寰勶紱鏈湴妯″瀷榛樿涓嶈涓洪粯璁ゆā鍨?|
| **RAG 娣峰悎妫€绱?* | 鍚戦噺 + BM25 + RRF锛涚珷鑺傛劅鐭ュ垎鍧椼€佺埗瀛愬潡灞曞紑銆乬rade/rewrite 璐ㄩ噺闂ㄧ |
| **澶?Agent 缂栨帓** | filter 鈫?supervisor 鈫?plan/RAG/memory/compress 鈫?execute 鈫?synthesize锛涗覆琛屼笌骞惰鎵囧嚭銆佸悗鍙板洖鍚?|
| **璺ㄦā鍨嬪垏鎹?* | 鍘熸枃蹇収銆佹憳瑕佽縼绉汇€佺簿纭€兼帰閽堛€佸師瀛愭彁浜?鍥炴粴銆佸璁?|
| **涓婁笅鏂囧帇缂?* | 涓撶敤鍘嬬缉 Agent 鎽樿 + tail 淇濇姢锛涗笉鍐嶇墿鐞嗗垹闄ゅ巻鍙诧紝鍓嶇鎶樺彔鍘嬬缉鍗★紱鑷姩/鎵嬪姩/鍒囨崲鍏辩敤涓€濂?|
| **宸ュ叿涓庢潈闄?* | 娉ㄥ唽琛ㄣ€乻cope銆?0 涓婇檺銆佹湁鐣屽苟鍙戯紙璇诲啓閿侊級銆佸鎵广€佹矙绠便€丼hell 閲嶅畾鍚戞鏌ャ€佽緭鍑烘湁鐣屽寲 |
| **鎴愭湰娌荤悊** | BudgetLedger銆佸帇缂?鎵囧嚭闂ㄧ銆乼oken/cost 缁熻銆侀绠楄€楀敖浜嬩欢 |
| **鍙潬鎬?* | 429/5xx 閫€閬裤€乫allback銆佸彇娑堛€佹柇杩炴竻鐞嗐€乧heckpoint 鎭㈠ |
| **瀹夊叏** | 瀵嗛挜鑴辨晱銆佷笉鍙俊宸ュ叿鍐呭闅旂銆佽矾寰?鍛戒护/SSRF 闃叉姢 |
| **Web Chat v2** | durable inbox銆佸叏灞€浜嬩欢鎬荤嚎锛坄GET /api/v2/event` SSE锛夈€佹柇绾跨画浼犮€乫ork/revert/compact銆佸揩鐓ф寔涔呭寲 |
| **妯″瀷绠＄悊** | Provider/妯″瀷鐩綍 CRUD锛汸rovider 鎵╁睍瀛楁锛坱imeout/headers/body/package/compatibility锛変繚瀛樺嵆鍙備笌杩愯锛汷llama 绐楀彛瀹堝崼涓庤嚜鍔ㄦ墿绐椼€乣#variant` 鍙樹綋銆丩M Studio/vLLM 鍙戠幇 |
| **MCP** | stdio/HTTP JSON-RPC 鐪熷疄瀹㈡埛绔紱OAuth 2.1锛圥KCE/鍔ㄦ€佹敞鍐岋級锛沺rompts/resources 鍙祻瑙堣皟鐢?|
| **鎵╁睍鑳藉姏** | 鎸囦护锛圓GENTS.md 鍙戠幇锛夈€佹枩鏉犲懡浠わ紙`$ARGUMENTS`/`@file`/subtask锛夈€丮arkdown Agents銆佺瓥鐣ュ紩鎿庛€佸紩鐢ㄣ€佽嚜瀹氫箟宸ュ叿銆佹牸寮忓寲鍣?|
| **Skills / Plugins** | Markdown 鎶€鑳戒笌 Python `tool_*` 鎻掍欢鍔ㄦ€佹墿灞?|
| **鍓嶇 Harness** | `frontend/src/harness/`锛氫簨浠跺绾︺€乴egacy adapter銆乼urn reducer銆丼SE composable |
| **鑱婂ぉ鏃堕棿绾?* | opencode 寮忓崟涓€鎵ц鏃堕棿绾匡紱鍙睍绀虹湡瀹炲伐鍏疯皟鐢ㄤ笌绛旀锛岄殣钘忓浘鍐呰妭鐐癸紱鍐呰仈瀹℃壒/閿欒銆佺揣鍑?Composer |
| **浼氳瘽涓庢闈?* | 浼氳瘽鏍?fork/revert/compact銆佹帓闃熻緭鍏ャ€佸伐浣滅洰褰曞垎缁勶紱妗岄潰鏍囩椤靛澹筹紝绉诲姩绔鐢ㄨ亰澶╄鍥?|

---

## 鏋舵瀯绠€鍥?

```mermaid
flowchart LR
  U[鐢ㄦ埛 / 鍓嶇] --> API[FastAPI / SSE]
  API --> TH[TurnHarness]
  TH --> G[LangGraph 涓诲浘]
  G --> L[AgentLoop]
  L --> TA[ToolAdapter<br/>native / fallback]
  TA --> M[Model Runtime<br/>TierModel / ModelRuntime / LiteLLM]
  L --> R[ToolRegistry<br/>Permission / Executor]
  TH --> C[Compression<br/>summary / tail]
  C --> S[(checkpoint)]
  C --> DB[(session.db)]
  TH --> B[BudgetLedger]
  TH --> E[EventBus<br/>turn_id / seq]
  E --> API
```

鍓嶇锛?

```text
V2ChatView锛堟闈笌绉诲姩绔叡鐢級
  鈫?v2/sessionStore锛坰ession runtime + 骞傜瓑浜嬩欢 reducer锛?
  鈫?v2/eventStream锛堝崟杩炴帴鍏变韩 SSE锛?
  鈫?/api/v2/session/* + GET /api/v2/event
```

---

## 蹇€熷惎鍔?

### 鍓嶇疆

- Python **3.13**锛堣 `backend/.python-version`锛?
- Node.js 18+
- 鍙€夛細`uv`锛堟洿蹇畨瑁咃級

### 鍚庣

```powershell
cd backend
# 棣栨
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 閰嶇疆
copy config.example.json config.json
# 缂栬緫 config.json锛岃嚦灏戝～鍐?llm_api_key / llm_api_base / llm_model

# 鍚姩锛堢害 30鈥?0s锛涗笉瑕佺敤 --reload锛?
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

灏辩华妫€鏌ワ細

```powershell
Invoke-WebRequest http://127.0.0.1:8000/api/auth/status
```

### 鍓嶇

```powershell
cd frontend
npm install
npm run dev
# http://localhost:5173锛?api 浠ｇ悊鍒?127.0.0.1:8000
```

鐢熶骇鏋勫缓锛?

```powershell
npm run build
npm run preview
```

---

## 娴嬭瘯涓庨獙鏀?

### 鍚庣

```powershell
cd backend
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m pytest tests\unit tests\contract tests\reliability tests\security -q
.venv\Scripts\python.exe -m pytest tests\unit tests\contract tests\reliability tests\security -q --cov=harness
```

### 鍓嶇

```powershell
cd frontend
npm test
npm run build
# 鍏堥€€鍑?Ollama锛堟墭鐩橀€€鍑猴級锛岃缃敤鎴风幆澧冨彉閲忥紝鍐嶉噸鍚?Ollama锛?
setx OLLAMA_CONTEXT_LENGTH 4096
setx OLLAMA_NUM_PARALLEL 1
setx OLLAMA_MAX_LOADED_MODELS 1
setx OLLAMA_FLASH_ATTENTION 1
setx OLLAMA_KV_CACHE_TYPE q8_0

# 闇€鍚庣宸插惎鍔?
$env:LIVE_API_BASE='http://127.0.0.1:8000'
npx vitest run tests/integration/
```

### 鐪熷疄妯″瀷锛堝彲閫夛紝榛樿 skip锛?

```powershell
$env:HARNESS_SMOKE_MODEL_A='deepseek/deepseek-v4-flash'
$env:HARNESS_SMOKE_MODEL_B='deepseek/deepseek-v4-pro'
cd backend
.venv\Scripts\python.exe -m pytest tests\integration\test_harness_tool_history_smoke.py tests\perf\test_harness_perf.py -q
```

褰撳墠瀹炴祴锛?026-11-10锛屾湰鍦?Windows锛孭rovider 琛ㄥ崟淇杞級锛?

- 鍚庣锛歚tests\unit tests\contract` **837 passed** / 0 failed锛涘叏閲忓洓濂椾欢锛坲nit/contract/reliability/security锛変笂娆?2026-11-03 涓?**846 passed**銆丠arness 瑕嗙洊鐜?**92.46%**锛堥棬妲?90%锛?
- 鍓嶇鍗曟祴锛歚89 passed | 118 skipped`锛坄npm test`锛沴ive 鐢ㄤ緥闇€鍚庣锛?
- 鍓嶇 `npm run build`锛氶€氳繃锛堝唴鍚?`vue-tsc -b`锛?
- 鍓嶇 live SSE 闆嗘垚锛氫笂娆?`119 passed`锛堥渶鍚庣鍚姩锛?
- 鐪熷疄妯″瀷锛欴eepSeek `deepseek-v4-flash 鈫?deepseek-v4-pro`锛汦2E 8 鏉°€丳F-01/02/05/06/07 閫氳繃锛坋nv-gated锛岄粯璁?skip锛?

---

## 閰嶇疆閲嶇偣

| 閰嶇疆椤?| 璇存槑 |
| --- | --- |
| `llm_api_key` / `llm_api_base` / `llm_model` | 妯″瀷鍑瘉涓庨粯璁ゆā鍨?|
| `session_budget` | 浼氳瘽棰勭畻锛沗0` 琛ㄧず涓嶉檺 |
| `max_concurrent_agents` | 骞跺彂 Agent 涓婇檺 |
| `compaction_auto` / `compaction_buffer` / `compaction_tail_turns` | 鑷姩鍘嬬缉寮€鍏炽€佺獥鍙ｇ紦鍐诧紙榛樿 15%锛夈€佸熬閮ㄤ繚鎶ょ殑宸ュ叿杞暟锛堥粯璁?2锛?|
| `compaction_keep_tokens` / `compaction_min_gain_tokens` / `compaction_prune*` | 淇濈暀棰勭畻 / 鏈€灏忔敹鐩婇棬绂?/ 纭畾鎬т慨鍓?|
| `compress_model` / `compress_model_enabled` / `compress_max_tokens` | 鍘嬬缉 Agent 涓撶敤妯″瀷 |
| `tool_concurrency` | 鍚岃疆宸ュ叿璋冪敤骞跺彂涓婇檺锛堥粯璁?10锛涘啓宸ュ叿鐙崰鍐欓攣锛岃宸ュ叿鍏变韩璇婚攣锛?|
| `plan_parallel_enabled` | 骞惰鎵囧嚭寮€鍏筹紙榛樿鍏抽棴锛?|
| `harness_tool_mode` | `native` / `fallback`锛屾帓闅滃己鍒舵ā寮?|
| `harness_smoke_model_a/b` | 鐪熷疄妯″瀷楠屾敹妯″瀷瀵?|

閰嶇疆鏉ユ簮锛歚backend/config.example.json`锛堝叏閮ㄥ弬鏁颁笌榛樿鍊硷級鈫?澶嶅埗涓?`backend/config.json`銆?
浼樺厛绾э細鎿嶄綔绯荤粺鐜鍙橀噺 > `config.json` > 浠ｇ爜榛樿鍊硷紱`.env` 鏂囦欢涓嶅啀璇诲彇銆?

鏁版嵁鏍癸細`agentsuper_data` 鐣欑┖ = 骞冲彴鐢ㄦ埛鐩綍锛圵indows `%LOCALAPPDATA%\agentsuper`锛宮acOS `~/Library/Application Support/agentsuper`锛孡inux `~/.local/share/agentsuper`锛夛紱鍙敼涓?`D:/agentsuper` 绛夌粷瀵硅矾寰勩€傞娆″惎鍔ㄤ細鎶婃棫鐨?`backend/data` 鑷姩鎷疯礉鍒扮┖鏁版嵁鏍癸紙`agentsuper_migrate_legacy=false` 鍙叧闂級銆?

---

## 鐩綍

```text
backend/      FastAPI + LangGraph + Harness + RAG + 鎵ц/鏉冮檺
frontend/     Vue 3 + Pinia + Harness 浜嬩欢灞?+ 绉诲姩绔?
docs/         璁捐銆佸樊璺濈煩闃点€佸巻鍙叉柟妗?
deploy/       Nginx/Caddy 閮ㄧ讲閰嶇疆
data root/    杩愯鏃舵暟鎹紙浼氳瘽銆佹鏌ョ偣銆佹埅鏂緭鍑恒€佹ā鍨嬬洰褰曪紱榛樿骞冲彴鐢ㄦ埛鐩綍锛屽彲鐢?agentsuper_data 瑕嗙洊锛?
```

---

## 宸茬煡杈圭晫

- 棰勭畻璁¤垂鐩墠鏄?*璋冪敤鍚庣粨绠?*锛屼笉鏄弗鏍艰皟鐢ㄥ墠棰勬墸锛圖-01锛夈€?
- 鐪熷疄妯″瀷/鎬ц兘娴嬭瘯榛樿璺宠繃锛岄渶瑕佹樉寮忚缃ā鍨嬪涓庡嚟璇併€?
- 鍓嶇 Harness 璁捐鏂囨。绔犺妭灏氭湭琛ワ紱褰撳墠浠?`frontend/src/harness/`銆乣frontend/src/harness/` 涓庢祴璇曚负鍑嗐€?
- 鏃ц亰澶╃粍浠讹紙MultiAgentView / ConversationTimeline / MultiAgentResponse / AgentPanel / ChatInput锛夊凡鍦?v2 鎴愪负榛樿璺敱鍚庡垹闄わ紱鑱婂ぉ閫昏緫鏀瑰姩闇€鍚屾椂纭妗岄潰涓庣Щ鍔ㄧ銆?
- MCP OAuth 灏氭湭瀹炵幇 scope 鍗囩骇锛?03 `insufficient_scope`锛変笌 Client ID Metadata Documents锛圕IMD锛夈€?
- `backend/README.md`銆乣frontend/README.md` 浠嶅彲鑳借惤鍚庝簬鏍规枃妗ｃ€?

---

## 鏂囨。绱㈠紩

- [`AGENTS.md`](AGENTS.md)锛歝oding agent 宸ヤ綔鎵嬪唽
- [`docs/harness-architecture-design.md`](docs/harness-architecture-design.md)锛欻arness v2 璁捐
- [`docs/web-chat-v2-refactor-design.md`](docs/web-chat-v2-refactor-design.md)锛歐eb Chat v2锛坉urable inbox / message-part / global event锛夊叏閲忛噸鏋勮璁?
- [`docs/harness-design-gap-matrix.md`](docs/harness-design-gap-matrix.md)锛欸-01~G-16 涓庨獙鏀?
- [`docs/agent.md`](docs/agent.md)锛氭€讳綋 Agent/RAG 璁捐
- [`docs/agent-1.md`](docs/agent-1.md) ~ [`agent-4.md`](docs/agent-4.md)锛氬帇缂?妫€绱?鍒囨崲/宸ュ叿鍗忚
- [`docs/codeact-sandbox-design.md`](docs/codeact-sandbox-design.md)锛欳odeAct
- [`docs/绉诲姩绔亰澶╀氦浜掕璁¤鐐?ChatGPT鑼冨紡.md`](docs/绉诲姩绔亰澶╀氦浜掕璁¤鐐?ChatGPT鑼冨紡.md)锛氱Щ鍔ㄧ鑱婂ぉ

