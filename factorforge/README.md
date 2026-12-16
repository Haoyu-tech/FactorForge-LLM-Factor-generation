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

## 时序回测（BTC / ETH，30 分钟至日线）

「时序回测」页对单个币种预测涨跌，决定做多、做空或空仓；其他回测则是在同一天横向比较多个标的。先在页面上填写 K 线数据目录（保存为 `TIMESERIES_DATA_DIR`）。目录中需有形如 `btc_usdt_perp_1h_*.csv` 的文件（频率可为 `30m`、`1h`、`4h`、`1d`；分钟因子另需 `1m`），包含 `timestamp`（K 线开始时间，UTC 毫秒）、`open`、`high`、`low`、`close`、`volume`。后端运行在 WSL 时可直接填写 Windows 路径。

- 信号在 K 线收盘时产生，下一根开盘价成交。
- 因子先做滚动标准化，再用岭回归预测；模型每 3 个月只用此前数据重新训练，交易门槛只用验证期选择。
- 结果计入交易成本；已构建日频 Crypto 数据时还计入资金费（当日总额平均分摊到各根 K 线）。
- 公式可用 `$open`、`$high`、`$low`、`$close`、`$volume`、`$return`，窗口按 K 线根数计算。`RANK`、`ZSCORE` 等多标的比较函数不可用。

### 用分钟数据构造低频因子

`M_*` 函数把每根 K 线内部的 1 分钟数据汇总成一个数，之后可像普通字段一样使用：

```text
intrabar_volatility = TS_MEAN(M_STD($return), 24)
up_volume_share     = M_SUM($volume * ($return > 0)) / (M_SUM($volume) + 1e-12)
late_volume_share   = M_SUM($volume * ($progress > 0.75)) / (M_SUM($volume) + 1e-12)
vwap_gap            = $close / (M_SUM($close * $volume) / (M_SUM($volume) + 1e-12)) - 1
```

- 可用函数：`M_SUM`、`M_MEAN`、`M_STD`、`M_SKEW`、`M_KURT`、`M_MAX`、`M_MIN`、`M_FIRST`、`M_LAST`、`M_CORR(x, y)`。
- 括号内的 `$open`、`$close`、`$volume`、`$return` 等是分钟值，`$progress` 是该分钟在 K 线内的位置（0 到 1）。支持四则运算、比较、`&&`、`||`、`ABS`、`SIGN`、`LOG`、`SQRT`、`MAX`、`MIN`，不支持滚动窗口和嵌套；用乘以条件的方式筛选分钟。
- 只用到当前及更早 K 线内的分钟，不使用未来数据。
- 「时序挖掘」中勾选「用 1 分钟数据构造因子」后，GPT 会使用这些函数。

### 时序因子挖掘

「因子挖掘」页选择「时序挖掘」后，GPT 为单个币种提出公式，并根据打分结果改进下一轮。

- 只使用训练期和验证期：验证期之后的 K 线在计算前就被丢弃，GPT 看不到测试期结果。
- 入选条件：训练期与验证期 IC 方向一致；验证期显著（5% 水平，按试过的因子总数做 Bonferroni 修正，试得越多门槛越高）；验证期扣费后 Sharpe 为正；与已入选因子的秩相关低于 0.7。
- 连续 3 轮失败自动停止。
- 因子按币种和频率存入 `data/timeseries_library/`，未入选的也保留并计入试验次数；可一键带入「时序回测」页，在测试期检验。

代码在 `quantaalpha/timeseries/`，结果保存在 `data/results/timeseries/`。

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
