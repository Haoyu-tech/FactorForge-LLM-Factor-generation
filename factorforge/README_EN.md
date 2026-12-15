# FactorForge · Platform source

**[简体中文](README.md) · English**

This directory holds the platform source of [FactorForge](../README.md), an LLM-driven factor generation and research platform for US equities, China A-shares and crypto perpetuals. It brings research hypotheses, factor expression generation, calculation and validation, feedback-driven evolution, factor library management and expanding-window backtests into one web workspace.

For the full introduction, factor result examples and setup guide, see the repository's root [README.md](../README.md) (简体中文: [README_ZH.md](../README_ZH.md)).

## Features

- **Markets**: US equities (S&P 500; WRDS / CRSP / Compustat / I/B/E/S), China A-shares (local DuckDB data) and Binance USDT perpetuals, each with its own configuration and factor library.
- **Direction check**: before mining starts, a research direction is checked against the fields the data store holds; for missing fields it lists data sources that could provide them.
- **Factor mining and evolution**: the LLM proposes hypotheses and factor expressions; validation results drive feedback, mutation and crossover, and results are saved to the factor library incrementally.
- **Evaluation and backtests**: separate train / validation / test splits, decile returns, IC / RankIC and exposure diagnostics; expanding-window model backtests with LightGBM, PLS and Lasso and correlation pruning; Kelly 153 characteristics combined with LLM factors; LSTM / Transformer deep-learning baselines.
- **Interface**: run history, per-round LLM feedback, a page for each factor, a factor radar chart, and Chinese / English switching.

## Quick start

Run these from this directory (`factorforge/`). Python 3.10 and Node.js 18+ are recommended, on Linux or Windows WSL2.

```bash
python3.10 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m pip install -r frontend-v2/backend/requirements.txt
cp .env.template .env        # fill in the model provider, credentials and local data paths

cd frontend-v2
npm ci
python backend/app.py        # backend, port 8000 by default
npm run dev                  # frontend, in a second terminal: http://localhost:3000/
```

Tests: `python -m pytest tests -q`. Frontend type check and build: `npm run build` in `frontend-v2/`.

## Layout

```text
factorforge/
├── frontend-v2/      # React frontend; backend/app.py is the FastAPI backend
├── quantaalpha/      # research engine (factors, pipeline, backtest, data adapters, LLM)
├── configs/          # experiment and backtest configuration (markets: quantaalpha/market/)
├── tests/            # Python tests
├── .env.template     # environment variable template
└── PLATFORM.md       # additional platform notes
```

The Python package keeps the name `quantaalpha` for compatibility with the existing code.

## Foundations

FactorForge extends [QuantaAlpha](https://github.com/QuantaAlpha/QuantaAlpha) ([arXiv:2602.07085](https://arxiv.org/abs/2602.07085)). It keeps QuantaAlpha's Python package name and the original author metadata in `pyproject.toml`, and uses Qlib, RD-Agent, FastAPI, React and LightGBM, among other components. QuantaAlpha's original documentation is kept in [QUANTAALPHA_EN.md](QUANTAALPHA_EN.md) (简体中文: [QUANTAALPHA.md](QUANTAALPHA.md)), and its MIT license notice in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Results are research outputs, not a certification of trading performance.
