# FactorForge · 平台源码

**简体中文 · [English](README_EN.md)**

这里是 [FactorForge](../README_ZH.md) 的平台源码：一个由 LLM 驱动、面向美股、A 股与 Crypto 永续合约的因子生成与研究平台。它把研究假设、因子表达式生成、计算与验证、反馈进化、因子库管理和扩展窗口回测放在同一个 Web 工作台里。

完整的介绍、因子结果示例和部署说明见仓库根目录的 [README_ZH.md](../README_ZH.md)（English: [README.md](../README.md)）。

## 主要功能

- **多市场**：美股（S&P 500，WRDS / CRSP / Compustat / I/B/E/S）、A 股（本地 DuckDB 数据）和 Binance USDT 永续合约，各自有独立的配置和因子库。
- **研究方向检查**：开始挖掘前，先检查研究方向需要的字段在数据库里是否存在；缺失的字段会列出可补充的数据源。
- **因子挖掘与进化**：LLM 生成假设和因子表达式，按验证集结果反馈、变异和交叉，并把结果增量写入因子库。
- **评价与回测**：独立的训练 / 验证 / 测试切分、分位数收益、IC / RankIC、风格暴露诊断；用 LightGBM、PLS、Lasso 做扩展窗口模型回测，含相关性剪枝；支持 Kelly 153 因子与 LLM 因子组合；提供 LSTM / Transformer 深度学习基准。
- **界面**：运行历史、每轮 LLM 反馈、单因子详情页、因子雷达图，以及中 / 英文切换。

## 快速开始

以下命令在本目录（`factorforge/`）下执行，推荐 Python 3.10 和 Node.js 18+，Linux 或 Windows WSL2。

```bash
python3.10 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pip install -r frontend-v2/backend/requirements.txt
cp .env.template .env        # 填写模型服务、密钥和本地数据路径

cd frontend-v2
npm ci
python backend/app.py        # 后端，默认端口 8000
npm run dev                  # 在另一个终端启动前端：http://localhost:3000/
```

测试：`python -m pytest tests -q`。前端类型检查与构建：在 `frontend-v2/` 下运行 `npm run build`。

## 目录结构

```text
factorforge/
├── frontend-v2/      # React 前端；backend/app.py 是 FastAPI 后端
├── quantaalpha/      # 研究引擎（因子、流水线、回测、数据适配、LLM 接入）
├── configs/          # 实验与回测配置（市场配置在 quantaalpha/market/）
├── tests/            # Python 测试
├── .env.template     # 环境变量模板
└── PLATFORM.md       # 平台补充说明（英文）
```

Python 包名保留为 `quantaalpha`，以兼容原有代码。

## 项目基础

FactorForge 基于 [QuantaAlpha](https://github.com/QuantaAlpha/QuantaAlpha)（[arXiv:2602.07085](https://arxiv.org/abs/2602.07085)）扩展，保留其 Python 包名和 `pyproject.toml` 中的原作者信息，并使用 Qlib、RD-Agent、FastAPI、React、LightGBM 等组件。QuantaAlpha 的原始文档保留在 [QUANTAALPHA.md](QUANTAALPHA.md)（English: [QUANTAALPHA_EN.md](QUANTAALPHA_EN.md)），其 MIT 许可声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

研究结果仅供研究参考，不代表实盘交易表现。

## Time-series backtest (BTC / ETH, 1h and 30m)

The **Time Series** page forecasts one asset and goes long, short or flat; the other backtests compare many assets on each date. Set the bar data folder on the page (stored as `TIMESERIES_DATA_DIR`). It must contain files named `btc_usdt_perp_1h_*.csv` or `btc_usdt_perp_30m_*.csv`, with `timestamp` (bar open, ms UTC), `open`, `high`, `low`, `close` and `volume`. A Windows path works when the backend runs in WSL.

- A signal forms at a bar's close and fills at the next open.
- A ridge model on trailing z-scores is refitted every 3 months on earlier bars only. The trading threshold is chosen on the validation period.
- Results include trading cost and, when the daily crypto Qlib store is built, funding (daily total spread over the day's bars).
- Formulas may use `$open`, `$high`, `$low`, `$close`, `$volume` and `$return`. Windows count bars. Functions that compare assets, such as `RANK` and `ZSCORE`, are refused.

Code: `quantaalpha/timeseries/`. Results: `data/results/timeseries/`.

