# QuantLab · 本地开源 AI 量化研究与模拟交易工作台

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-green.svg)](https://www.python.org/)

**QuantLab** 是一套可完全运行在本机的开源量化研究、多模型 AI 策略回测与模拟交易工作台，覆盖 **中国 A 股（沪深京）、港股、美股** 三个市场。

> **免责声明**：本项目仅用于量化策略研究、回测与模拟交易学习，不连接真实券商实盘，不构成任何投资建议或收益保证。历史回测与样本外指标不代表未来实盘表现。

---

## 核心功能

### 1. 本地多家族 AI 策略引擎（`ai_model/`）
- **Kronos-small 预训练 K 线基础模型**：集成清华大学开源 [shiyu-coder/Kronos](https://github.com/shiyu-coder/Kronos)（24.7M 参数），支持 Apple Silicon MPS / CUDA / CPU 本地推理，直接对 OHLCV 序列输出未来多日预测路径。
- **LightGBM + Qlib Alpha158 因子模型**：完整实现 Microsoft Qlib 158 维量价 Alpha158 因子（严格因果，无未来函数），支持每日横截面 Rank 归一化与波动率/流动性 OLS 残差风格中性化。
- **PyTorch 时序神经网络（AlphaGRU）**：2 层 GRU 时序排序模型，与 LightGBM、Kronos 形成三家族模型集成。
- **Walk-Forward 滚动训练与 Top-K / Drop-N 组合回测**：按时间严格切分并留出隔离期（Embargo），支持波动率倒数（Risk Parity）与等权配权、真实双边佣金/滑点/卖方印花税核算，对比股票池等权与真实大盘指数（恒生指数、标普 500 等），并将最新一期基本面质量因子融合至 Top-K 目标持仓（不向历史回测泄漏）。

### 2. 真实公开行情与市场研究（`app/`）
- **三市场股票目录与大屏**：同步 A 股、港股、美股公开目录，实时拉取公开快照报价、日线 OHLCV 与财报数据，保留原始来源链接、时间戳与 SHA-256 内容摘要；源缺失时明确展示缺失，不造假数据。
- **八维市场潜力分析**：从现金流、财务健康、成长、估值、趋势与波动、市场环境、政策/政治、治理与新闻八个维度逐项展示打分依据与覆盖度。

### 3. 策略回测与模拟自动交易
- **多策略单股回测**：支持 `AI 融合策略（Kronos + LightGBM）`、`AI 因子策略（LightGBM Alpha158）`、`双均线` 与 `买入持有`；严格收盘出信号、下一有成交量日线开盘成交。
- **交易所规则约束**：内置 A 股主板/创业板/科创板/北交所手数与涨跌停、T+1 锁定、2026 年三市场交易日历与休市检查、港美股卖出资金交收期及各市场税费模型。
- **模拟盘自动交易控制器**：默认关闭，支持「八维综合评分」「AI 融合模型」「双确认」「横截面 Top-K 轮动 + 波动率配权」四种信号源；内置单股止损/止盈/移动止损、单股仓位上限、现金保留比例、当日亏损与账户最大回撤停止线。

### 4. 安全与多用户隔离
- 仅监听 `127.0.0.1`，内置 Host 校验、同源检查与 CSRF 防护。
- 业务数据库使用 **SQLCipher AES-256-CBC** 静态加密 + 每页 HMAC-SHA512 完整性校验，密钥保存在项目目录之外。
- 严格的数据库级多用户工作区隔离（`tenant_id` 触发器），用户间资金、持仓、订单、数据集与分析结果完全独立。

---

## 快速开始

### 1. 基础环境（Python 3.9+，无需 npm）

安装数据库加密依赖（详见 [SECURITY.md](SECURITY.md)）：

```bash
pip install -r requirements-security.txt
```

### 2. 配置本地 AI 模型环境（可选，推荐）

```bash
python3 -m venv .venv-ai
.venv-ai/bin/pip install -r requirements-ai.txt
git clone --depth 1 https://github.com/shiyu-coder/Kronos.git .vendor/kronos-src
```

### 3. 启动工作台

```bash
python3 app/server.py --port 8765
```

macOS 用户也可直接双击 `启动量化系统.command`（自动探测空闲端口）。启动后在浏览器访问 `http://127.0.0.1:8765`，注册自己的本地账户即可开始使用。

主服务启动时会自动拉起本地 AI 微服务（默认 `http://127.0.0.1:8770`）；也可手动单独运行三市场 LightGBM 训练：

```bash
.venv-ai/bin/python ai_model/service.py --train-all
```

---

## 运行自动化测试

```bash
python3 -m unittest discover -s tests -v
```

当前包含 103 项自动化测试，覆盖数据合法性、Alpha158 严格因果性、交易所规则与税费、多用户隔离、加密存储、OpenAPI 契约、AI 回测及自动交易风控。

---

## 项目结构

```text
├── app/                   # QuantLab 主服务（纯 Python 标准库 + SQLCipher + 原生 JS）
│   ├── server.py          # HTTP API、鉴权、CSRF、SSE 推送
│   ├── quant.py           # 单股回测引擎（SMA / Buy&Hold / AI 策略）
│   ├── auto_trader.py     # 模拟盘自动交易控制器（含 Top-K 轮动）
│   ├── trading_rules.py   # A 股 / 港股 / 美股交易规则、日历与税费
│   ├── live_data.py       # 后台行情订阅与真实数据集更新
│   ├── public_data.py     # 公开数据源适配器
│   ├── ai_client.py       # 本地 AI 微服务客户端与进程管理
│   ├── migrations/        # SQLite 版本化迁移脚本（含多租户隔离触发器）
│   └── static/            # 前端界面（HTML / CSS / 原生 JS）
├── ai_model/              # 独立本地 AI 策略引擎
│   ├── features.py        # Qlib Alpha158 158 维因果因子
│   ├── cross_section.py   # 横截面 Rank 归一化与 OLS 风格中性化
│   ├── kronos_engine.py   # Kronos-small K 线基础模型推理封装
│   ├── lgbm_engine.py     # 分市场 LightGBM 排序模型训练与推理
│   ├── gru_engine.py      # PyTorch AlphaGRU 时序神经网络
│   ├── portfolio.py       # Walk-Forward 滚动训练 + Top-K/Drop-N 组合回测
│   ├── fusion.py          # 多模型融合信号
│   └── service.py         # 本地 AI HTTP 微服务与每日自动排名调度
├── tests/                 # 103 项自动化单元测试
├── IMPLEMENTATION.md      # 详细实施与使用说明
├── POTENTIAL-ANALYSIS.md  # 八维分析与公开数据源说明
├── REAL-DATA-UPDATES.md   # 真实数据更新与费用规则说明
└── SECURITY.md            # 加密存储、密钥备份与恢复说明
```

---

## 致谢

- [shiyu-coder/Kronos](https://github.com/shiyu-coder/Kronos)（MIT License）—— 金融 K 线基础模型
- [microsoft/qlib](https://github.com/microsoft/qlib)（MIT License）—— Alpha158 因子定义与 Top-K / Drop-N 策略范式

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
