# QuantLab 封顶升级（Wave 4）工程设计文档

| 项 | 内容 |
|---|---|
| 文档版本 | v1.0（2026-11-29） |
| UI Build | `20261129-crown-jewel-100` |
| 迁移版本 | `PRAGMA user_version = 17` |
| 范围 | 4 项升级：① Kronos 概率锥 + 赔率偏度过滤 ② 三模共振 + TreeSHAP 归因 ③ 多策略赛马场 + Bandit 配资 ④ 交易所原生硬止损 + SQLCipher 加密热备 |
| 运行时 | 主服务 `/usr/bin/python3`（系统 3.9，SQLCipher 扩展）· AI 微服务 `.venv-ai/bin/python`（torch / lightgbm / pandas） |

> [!IMPORTANT]
> 状态说明：四项升级的专项测试已通过；TreeSHAP 返回字段及模型缺失时的融合回退已修复。

---

## 1. 总体架构

```mermaid
flowchart LR
  UI["Web UI (ai.js / app.js / live.js)"] --> S["app/server.py 路由"]
  S --> AIC["ai_client.py"]
  AIC -->|HTTP :8770| SVC["ai_model/service.py"]
  SVC --> FUS["fusion.py 三模融合"]
  FUS --> LG["lgbm_engine.py + TreeSHAP"]
  FUS --> GR["gru_engine.py GRUAlphaEngine"]
  FUS --> KR["kronos_engine.py 概率锥"]
  S --> FE["futures_engine.py 硬止损"]
  S --> RO["risk_ops.py 赛马场 / 加密备份"]
  RO --> SEC["storage_security.py SQLCipher"]
  FE --> BN["Binance /fapi/v1/order STOP_MARKET"]
```

### 1.1 不可破坏的约束
1. **零未来函数**：所有特征、回测、实时信号只用 t 时刻之前可见数据。
2. **`alpha158(df)` 恒为 158 列**（`FEATURE_NAMES`），否则已落盘 `lgbm_alpha158_*.txt` 无法加载。
3. **SQLCipher AES-256-CBC + HMAC-SHA512** 加密不得降级；备份文件严禁明文。
4. **多租户隔离**：所有新接口按 `tenant_id` 过滤。
5. **币安 skill 合规**：`User-Agent: binance-derivatives-trading-usds-futures/1.0.0 (Skill)`；`newClientOrderId` 形如 `agent-` + 18 位字母数字；Key/Secret 脱敏；主网必须 `CONFIRM`。
6. **端口**：QuantLab 固定 `8766`，禁止触碰 `8765`。
7. **OpenAPI 严格契约**：`tests/test_system.py` 对部分响应启用 `additionalProperties:false`，新接口只放在 `/api/arena/*`、`/api/security/backups`、`/api/futures/*`、`/api/ai/*`。

---

## 2. 升级①：Kronos 概率锥（P10/P50/P90）与赔率偏度过滤

### 2.1 目标
从“单条点预测路径”升级为“分布预测”：给出未来 N 日的分位扇形，并用上下行赔率偏度识别**肥尾陷阱**与**正向高赔率**。

### 2.2 设计
- 文件：[kronos_engine.py](../ai_model/kronos_engine.py)
- `KronosEngine.predict_bars`：批量多轨迹采样（`sample_count=5`，经 `predict_batch`），得到收盘矩阵 `sampled_close_matrix[sample, step]`。
- `compute_probabilistic_cone(sampled_close_matrix, dates, last_close, hist_daily_vol)`：

| 输出字段 | 含义 |
|---|---|
| `p10Return / p50Return / p90Return` | 终点收益的 10/50/90 分位 |
| `dispersionPct` | 轨迹分歧度（P90−P10，相对波动归一） |
| `upsideDownsideSkew` | 上行空间 / 下行空间 的赔率比（>1 偏多头赔率） |
| `fan[]` | 每步 `p10/p50/p90` |

- `path[]` 每步附带 `p10/p50/p90`，向后兼容原 `open/high/low/close`。

### 2.3 偏度过滤规则（在 fusion 中生效，见 §3）
| 条件（仅当融合方向看多） | 乘数 |
|---|---|
| `skew ≥ 1.85` | ×1.08（正向肥尾加分） |
| `skew < 0.75` | ×0.70（下行肥尾陷阱降权） |
| 其他 | ×1.00 |

### 2.4 前端
`ai.js` 新增 `plotProbabilisticCone(canvas, k)`：Canvas 绘制 P10–P90 蓝色半透明带 + 绿色虚线 P90 + 红色虚线 P10 + 蓝色实线 P50；并展示 4 张指标卡与逐日分位表。

---

## 3. 升级②：LightGBM + AlphaGRU + Kronos 三模共振 + 单票 TreeSHAP

### 3.1 AlphaGRU 实时引擎
文件：[gru_engine.py](../ai_model/gru_engine.py)

- `GRUAlphaEngine(model_dir, seq_len=15)`，输入 `SEQ_FEATURES`（24 个 Alpha158 子集）。
- 检查点：`runtime/ai_models/gru_{CN,HK,US}.pt`（含 `state_dict / feat_mean / feat_std / y_std / trainedAt`）。
- `fit_and_save_from_panel(market, panel_df)`：z-score 标准化（裁剪 ±5）→ 因果滑窗序列 → 5 epoch AdamW + SmoothL1，样本上限 18000。
- `ensure_ready(market)`：加载已有检查点；否则从 `panels/{market}_5y.json`（结构 `{"stocks": {sym: bars}}`）取前 45 只快速自举。
- `predict_latest_from_features(market, feats_df)`：单票毫秒级推理，输出 `expectedReturn / score / trainedAt`，收益裁剪 ±30%。

### 3.2 TreeSHAP 归因
文件：[lgbm_engine.py](../ai_model/lgbm_engine.py)

- `predict_latest` 调用 `booster.predict(x_last, pred_contrib=True)` 得到逐特征 SHAP（最后一列为 bias，需剔除）。
- 取绝对值 Top-N，经 `_explain_factor_name` 映射中文金融含义，返回 `shapDrivers: [{name,label,value,shap}]`。
- 向 `GRUAlphaEngine` 透传 `_feats`，避免重复计算特征。

### 3.3 三模融合
文件：[fusion.py](../ai_model/fusion.py)

`_three_family_fusion(lgbm_weight, oos_metrics, l_ret, g_ret, k_ret, cone)` 返回 **5 元组**：`(fused, weights, agreement, votes, skew_mult)`。

- 三者齐全：`w_l = clamp(lgbm_weight*0.78, 0.25, 0.65)`（RankICIR≥1 再 +0.06，上限 0.62），`w_g=0.22`，`w_k` 取余量（≥0.15），归一。
- 缺 GRU / 缺 LGBM 时回退到双模或单模。
- 投票（阈值 ±0.2%）：

| 情形 | agreement | 乘数 |
|---|---|---|
| 3/3 同向 | `unanimous_3of3` | ×1.12 |
| ≥2 同向且无反向 | `aligned` | ×1.06 |
| 多空并存 | `divergent` | ×0.72 |
| 其他 | `neutral` | ×1.00 |

- 最终：`fused = raw × vote_mult × skew_mult`。
- `FusionEngine.predict` 响应新增：`mode='tri_fusion'`、`votes`、`skewMultiplier`、`gru`、`shapDrivers`。

### 3.4 服务与前端
- `GET /health` 增加 `gru` 状态字段（`ai_model/service.py`）。
- `ai.js`：显示投票摘要、四张模型卡、概率锥、TreeSHAP 多空推力条。

---

## 4. 升级③：多策略赛马场与 Bandit 配资

### 4.1 接口
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/arena/leaderboard` | 排行榜 |
| POST | `/api/arena/spawn-pods` | 组建 3 支战队 |
| POST | `/api/arena/rebalance` | 执行 Bandit 调权 |

路由：`server.py` 在 `/api/arena/` 前缀与 `/api/security/backups` 处分发到 `risk_ops.api`。实现位于 [risk_ops.py](../app/risk_ops.py) 的 `arena_leaderboard / spawn_arena_pods / rebalance_arena_bandit`。

### 4.2 战队预设（`spawn-pods`，币种 CNY/HKD/USD，默认 10 万）
| 战队 | aiMode | 单票上限 | 最大持仓数 |
|---|---|---|---|
| A 全攻全守龙头 | `turbo_offense` | 35% | 3 |
| B 三模共振波段 | `ai_fusion` | 25% | 4 |
| C 迷你幻方轮动 | `topk_rotation` | 20% | 6 |

默认 `autoStart=false`，需用户显式开启，避免静默实盘化。

### 4.3 评分与 Bandit 权重
- 现货：`calmar = ret% / max(2.5, maxDD%) + (winRate−0.5)×6`；合约分母下限 3.0。
- 回撤 = `max(快照最大回撤, 当前亏损)`。
- Softmax：`w_i = exp(clamp(calmar_i/2, ±3.5)) / Σ`。
- 推荐火力：`scale = clamp((w_i / 等权)^0.55, 0.65, 1.35)`。
- 分层：`≥1.12 CHAMPION`，`≤0.88 THROTTLED`，其余 `CORE`。

### 4.4 调权
- 现货：`maxPositionPct = clamp(base × scale, 6, 55)`；合约：`marginPct = clamp(base × scale, 8, 55)`。
- 首次调权记录 `baseMaxPositionPct / baseMarginPct`，之后始终基于基准计算，**避免反复调权复利漂移**。
- 写入 `banditScale` 便于审计；不改变 enabled 状态。

### 4.5 前端
`/dashboard` 新增“🏇 多策略赛马场”面板：一键组建、排行榜、Bandit 调权按钮。

---

## 5. 升级④-A：交易所原生断网防爆硬止损

### 5.1 数据模型
迁移 `017_crown_jewel_hard_sl.sql`：`futures_positions` 增加 `hard_stop_price REAL`、`exchange_sl_order_id TEXT`。

### 5.2 配置
`FUTURES_DEFAULTS.exchangeHardStopEnabled = True`，`/autopilot` 强制布尔化。

### 5.3 计算
```
stop_dist  = clamp(stopLossRoePct/100/lev, 0.004, 0.25)
hard_sl_px = eff_entry × (1 − stop_dist)   # LONG
           = eff_entry × (1 + stop_dist)   # SHORT
```
`eff_entry`：新开仓为成交价；加仓为加权均价。例：60000、5x、ROE 6% → 59280。

### 5.4 执行流程（`execute_order`）
```mermaid
sequenceDiagram
  participant E as execute_order
  participant B as Binance
  E->>B: POST MARKET 开仓
  E->>E: 计算 hard_sl_px
  alt testnet/mainnet
    E->>B: DELETE 旧止损单(如有, try/except)
    E->>B: POST STOP_MARKET closePosition=true workingType=MARK_PRICE
    B-->>E: orderId
  else paper
    E->>E: sim_sl_<uuid>
  end
  E->>E: UPDATE futures_positions hard_stop_price / exchange_sl_order_id
  Note over E,B: CLOSE 时先 DELETE 止损单再 reduceOnly 平仓
```
- 止损单下单失败**不阻断开仓**（`sl_oid=None`），`exchangeSlProtected` 如实反映为 false。
- 止损方向：多单 `SELL`、空单 `BUY`；`newClientOrderId` 使用 `make_client_order_id()`（`agent-` 前缀）。
- `REDUCE_HALF` 因 `closePosition=true` 覆盖全仓，不需重挂。

### 5.5 本地兜底
`cycle_account` 在强平线判定之后、ROE 止损之前检查 `hard_stop_price`，触发则 `CLOSE`（paper 模式同样生效）。
`_account_snapshot` 暴露 `hardStopPrice` 与 `exchangeSlProtected`。

### 5.6 风险与边界
- 标记价触发而非最新价，防单点插针；极端行情仍可能滑点成交。
- 重启/手动在币安侧撤单会导致与本地不一致 → 依赖既有 `/reconcile` 对账发现。
- 前端：持仓行显示 `🔒 硬止损 @price`，自动驾驶面板新增开关。

---

## 6. 升级④-B：SQLCipher 加密账本热备

### 6.1 接口
| 方法 | 路径 | 返回 |
|---|---|---|
| POST | `/api/security/backups` | 创建并校验 |
| GET | `/api/security/backups` | 最近 15 份列表 |

### 6.2 流程（`create_encrypted_backup`）
1. 用 `store.security.connect()` 打开主库。
2. `VACUUM INTO '<runtime/backups/quant_backup_<UTC>_<rand>.db>'`；失败则 `ATTACH ... KEY` + `sqlcipher_export`。
3. `chmod 0600`，目录 `0700`。
4. **明文哨兵**：文件头若为 `SQLite format 3\0` → 立即删除并抛错。
5. `security.check(path)`：`cipher_integrity_check`（页级 HMAC）+ `integrity_check`。
6. 计算 SHA-256；仅保留最新 10 份。
7. 响应仅含 `filename / sizeBytes / sha256 / encrypted / algorithm / integrity / cipherVersion / check / createdAt`，**不返回本地绝对路径、不返回密钥**。

### 6.3 限流与安全
`store.throttle('encrypted-backup:'+user_id, 10)`。备份与主库共用密钥（`~/.local/share/quantlab/keys`，位于项目外），**密钥需另行离线保管**，否则备份无法恢复。

> [!WARNING]
> 备份文件与密钥同机存放只防“误操作/库损坏”，不防“整机丢失”。异地备份请同时离线保存密钥。

---

## 7. 测试方案

文件：[test_crown_jewel_100.py](../tests/test_crown_jewel_100.py)

| 用例 | 覆盖 | 当前状态 |
|---|---|---|
| `test_kronos_fan_cone_gru_and_tri_fusion_treeshap` | 概率锥、偏度阈值、三模投票、GRU 保存/重载、TreeSHAP | ✅ |
| `test_exchange_side_native_stop_market_hard_sl` | 开仓挂 STOP_MARKET（59280、SELL、closePosition、agent- 前缀）、平仓 DELETE | ✅ |
| `test_multi_pod_bandit_arena_and_tenant_isolation` | 组建/排行/调权/跨租户 0 战队 | ✅ |
| `test_sqlcipher_encrypted_hot_backup_and_hmac_verification` | 密文头、HMAC 通过、可用密钥重开、列表 | ✅ |

测试约束：AI 部分经 `.venv-ai/bin/python` 子进程运行（主测试进程为系统 Python，无 pandas/torch）。

回归命令：
```bash
node --check app/static/{ai,app,live,paper-terminal}.js
/usr/bin/python3 -m unittest tests/test_crown_jewel_100.py -v
/usr/bin/python3 -m unittest discover -s tests
```

---

## 8. 已知问题与待办

1. **AI 单测**：TreeSHAP 返回字段兼容问题已修复，专项测试通过。
2. 本机 `lightgbm` 依赖 `libomp`，必须通过 `lgbm_engine` 先加载 torch 自带 `libomp.dylib`（测试已改为从 `lgbm_engine` 导入 `lgb`）。
4. 上线前：`pkill -f ai_model/service.py` 以重载 AI 模块；重启 `app/server.py --port 8766`；确认 `data-ui-build=20261129-crown-jewel-100`。
5. 提交前检查个人路径及敏感文件，且不得提交 `runtime/ .venv-ai/ .vendor/ verification/ *.key *.security.json *.qlenc`。

---

## 9. 回滚方案
| 模块 | 回滚方式 |
|---|---|
| 硬止损 | 配置 `exchangeHardStopEnabled=false`（不需改库；新列允许为空） |
| 赛马调权 | 将 `maxPositionPct/marginPct` 恢复为 `base*` 字段值 |
| 三模融合 | 请求 `useKronos=false` 或无 GRU 检查点时自动回退双模/单模 |
| 加密备份 | 只读新增功能，删除 `runtime/backups/` 即可 |
| 迁移 017 | 仅加列，向后兼容，无需降级 |

---

## 10. 合规声明
AI 预测、概率锥与回测均为统计输出，不构成投资建议；主网下单、开启自动驾驶均需 `CONFIRM` 二次确认。
