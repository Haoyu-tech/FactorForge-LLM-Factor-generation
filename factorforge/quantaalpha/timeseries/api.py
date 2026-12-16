"""HTTP routes of the time-series backtest (mounted by frontend-v2/backend/app.py)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from quantaalpha.timeseries import library
from quantaalpha.timeseries.data import BARS_PER_DAY, find_files
from quantaalpha.timeseries.factors import formula_problem

BACKTEST, MINING = "_timeseries.json", "_tsmining.json"
_MODULES = {BACKTEST: "quantaalpha.timeseries.run", MINING: "quantaalpha.timeseries.mining"}
_USAGE = "[LLM_USAGE]"
MAX_FORMULAS = 100
SYMBOL = re.compile(r"[A-Z0-9]{2,20}USDT")


class Formula(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    expression: str = Field(..., min_length=1, max_length=4000)


def _ordered(segments: dict) -> dict:
    if set(segments) != {"train", "valid", "test"}:
        raise ValueError("segments needs train, valid and test")
    (a, b), (c, d), (e, f) = (segments[name] for name in ("train", "valid", "test"))
    if not a <= b < c <= d < e <= f:
        raise ValueError("Training, validation and test periods must be ordered and must not overlap")
    return segments


class MineRequest(BaseModel):
    symbol: str = Field(..., pattern="^[A-Z0-9]{2,20}USDT$")
    interval: str = Field("1h", pattern="^(30m|1h|4h|1d)$")
    direction: str = Field(..., min_length=1, max_length=4000)
    rounds: int = Field(3, ge=1, le=20)
    factorsPerRound: int = Field(3, ge=1, le=5)
    horizon: int = Field(24, ge=1, le=336)
    mode: str = Field("long_short", pattern="^(long|long_short)$")
    costBps: float = Field(5.0, ge=0, le=100)
    useMinutes: bool = False
    segments: dict[str, tuple[date, date]]

    _periods = field_validator("segments")(_ordered)


class StartRequest(BaseModel):
    symbol: str = Field(..., pattern="^[A-Z0-9]{2,20}USDT$")
    interval: str = Field("1h", pattern="^(30m|1h|4h|1d)$")
    formulas: list[Formula] = Field(..., min_length=1, max_length=MAX_FORMULAS)
    horizon: int = Field(4, ge=1, le=336, description="Holding period in bars")
    mode: str = Field("long_short", pattern="^(long|long_short)$")
    costBps: float = Field(5.0, ge=0, le=100)
    refitMonths: int = Field(3, ge=1, le=24)
    segments: dict[str, tuple[date, date]]

    @field_validator("formulas")
    @classmethod
    def names_are_unique(cls, formulas):
        names = [f.name for f in formulas]
        if len(set(names)) != len(names):
            raise ValueError("Factor names must be unique")
        return formulas

    _periods = field_validator("segments")(_ordered)


def library_formulas(folder: Path) -> list[dict]:
    """Distinct crypto library formulas that need only OHLCV and one asset."""
    found: dict[str, dict] = {}
    names: set[str] = set()
    for path in sorted(folder.glob("*crypto_binance_usdm*.json"), reverse=True):
        try:
            factors = json.loads(path.read_text(encoding="utf-8")).get("factors", {})
        except (OSError, ValueError):
            continue
        for factor in factors.values():
            expression = " ".join(str(factor.get("factor_expression") or "").split())
            if not expression or expression in found or formula_problem(expression):
                continue
            base = name = str(factor.get("factor_name") or "factor")
            number = 2
            while name in names:
                name, number = f"{base}_{number}", number + 1
            names.add(name)
            found[expression] = {"name": name, "expression": expression}
    return list(found.values())


def create_router(project_root: Path, load_env: Callable[[], dict[str, str]],
                  apply_llm_env: Callable[[dict, dict], None] = lambda env, dotenv: None) -> APIRouter:
    router = APIRouter(prefix="/api/v1/timeseries")
    results = project_root / "data" / "results" / "timeseries"
    factor_library = project_root / "data" / "timeseries_library"
    all_tasks: dict[str, dict[str, dict[str, Any]]] = {BACKTEST: {}, MINING: {}}
    processes: dict[str, asyncio.subprocess.Process] = {}
    jobs: set[asyncio.Task] = set()

    def reply(data: Any) -> dict:
        return {"success": True, "data": data, "error": None, "message": None}

    def saved_task(path: Path, kind: str) -> dict:
        result = json.loads(path.read_text(encoding="utf-8"))
        # Mining saves after every round, so an interrupted run leaves a partial file.
        finished = result.get("finished", True)
        return {"taskId": path.name[:-len(kind)], "status": "completed" if finished else "cancelled", "message": None,
                "createdAt": datetime.fromtimestamp(path.stat().st_mtime).isoformat(), "result": result}

    def count_tokens(task: dict, line: str) -> None:
        try:
            record = json.loads(line.split(_USAGE, 1)[1])
            task["tokens"] = task.get("tokens", 0) + int(record.get("prompt") or 0) + int(record.get("completion") or 0)
        except (ValueError, TypeError):
            pass

    def llm_environment() -> dict[str, str]:
        dotenv = load_env()
        env = {**os.environ, **dotenv}
        apply_llm_env(env, dotenv)
        return env

    async def execute(task: dict, config: dict, kind: str) -> None:
        output = results / f"{task['taskId']}{kind}"
        request = results / f"{task['taskId']}.request.json"
        lines: list[str] = []
        try:
            results.mkdir(parents=True, exist_ok=True)
            request.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-W", "ignore", "-m", _MODULES[kind],
                "--config", str(request), "--output", str(output),
                cwd=str(project_root), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                limit=2 ** 24,  # LLM replies are logged on one line
                env=llm_environment() if kind == MINING else None,
            )
            processes[task["taskId"]] = process
            if task["status"] == "cancelled":
                process.terminate()
            while line := await process.stdout.readline():
                text = line.decode("utf-8", errors="replace").strip()
                if _USAGE in text:
                    count_tokens(task, text)
                elif text:
                    lines.append(text[:500])
                    del lines[:-50]
                    if kind == BACKTEST or text.startswith("round "):
                        task["message"] = text[:200]
                if kind == MINING and text.startswith("round ") and output.is_file():
                    task["result"] = json.loads(output.read_text(encoding="utf-8"))
            code = await process.wait()
            if task["status"] == "cancelled":
                return
            if code != 0:
                raise RuntimeError(lines[-1] if lines else f"exit code {code}")
            task["result"] = json.loads(output.read_text(encoding="utf-8"))
            task.update(status="completed", message=None)
        except Exception as exc:  # noqa: BLE001 - the page shows the reason
            task.update(status="failed", message=str(exc)[:500])
        finally:
            processes.pop(task["taskId"], None)
            request.unlink(missing_ok=True)

    @router.get("/config")
    async def config():
        env = load_env()
        folder = env.get("TIMESERIES_DATA_DIR", "")
        files = await asyncio.to_thread(find_files, folder)
        formulas = await asyncio.to_thread(library_formulas, project_root / "data" / "factorlib")
        return reply({
            "dataDir": folder,
            "symbols": {symbol: [i for i in BARS_PER_DAY if i in found] for symbol, found in files.items()},
            "minuteSymbols": [symbol for symbol, found in files.items() if "1m" in found],
            "libraryFormulas": formulas[:MAX_FORMULAS],
        })

    async def launch(request: BaseModel, kind: str) -> dict:
        tasks = all_tasks[kind]
        if any(task["status"] == "running" for task in tasks.values()):
            label = "时序回测" if kind == BACKTEST else "时序挖掘"
            raise HTTPException(status_code=409, detail=f"已有{label}在运行，请等待完成或先停止")
        env = load_env()
        folder = env.get("TIMESERIES_DATA_DIR", "")
        files = await asyncio.to_thread(find_files, folder)
        if request.interval not in files.get(request.symbol, {}):
            raise HTTPException(status_code=400, detail=f"数据目录中没有 {request.symbol} 的 {request.interval} 数据")
        if getattr(request, "useMinutes", False) and "1m" not in files[request.symbol]:
            raise HTTPException(status_code=400, detail=f"数据目录中没有 {request.symbol} 的 1 分钟数据")
        # A second request may have started while the folder was being read.
        if any(task["status"] == "running" for task in tasks.values()):
            raise HTTPException(status_code=409, detail="已有任务在运行，请等待完成或先停止")
        task = {"taskId": f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}", "status": "running",
                "message": None, "createdAt": datetime.now().isoformat(), "result": None}
        tasks[task["taskId"]] = task
        payload = request.model_dump(mode="json")
        payload["dataDir"] = folder
        payload["fundingStore"] = env.get("CRYPTO_QLIB_DATA_DIR") or str(project_root / "data" / "qlib" / "binance_usdm")
        if kind == MINING:
            payload["libraryDir"] = str(factor_library)
        job = asyncio.create_task(execute(task, payload, kind))
        jobs.add(job)  # asyncio keeps only a weak reference
        job.add_done_callback(jobs.discard)
        return reply({"task": task})

    async def newest(kind: str) -> dict:
        tasks = all_tasks[kind]
        if tasks:
            return reply({"task": max(tasks.values(), key=lambda task: task["createdAt"])})
        files = list(results.glob(f"*{kind}"))
        if not files:
            return reply({"task": None})
        return reply({"task": await asyncio.to_thread(saved_task, max(files, key=lambda p: p.stat().st_mtime), kind)})

    @router.post("/start")
    async def start(request: StartRequest):
        return await launch(request, BACKTEST)

    @router.post("/mining/start")
    async def start_mining(request: MineRequest):
        return await launch(request, MINING)

    @router.get("/latest")
    async def latest():
        return await newest(BACKTEST)

    @router.get("/mining/latest")
    async def latest_mining():
        return await newest(MINING)

    @router.get("/library")
    async def mined_factors(symbol: str, interval: str):
        if not SYMBOL.fullmatch(symbol) or interval not in BARS_PER_DAY:
            raise HTTPException(status_code=400, detail="Unknown symbol or interval")
        factors = await asyncio.to_thread(library.load, factor_library, symbol, interval)
        return reply({"factors": factors, "trials": len(factors), "criticalT": library.critical_t(len(factors))})

    @router.get("/{task_id}")
    async def status(task_id: str):
        if task_id not in all_tasks[BACKTEST]:
            raise HTTPException(status_code=404, detail="Task not found")
        return reply({"task": all_tasks[BACKTEST][task_id]})

    @router.delete("/{task_id}")
    async def cancel(task_id: str):
        task = all_tasks[BACKTEST].get(task_id) or all_tasks[MINING].get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        if task["status"] == "running":
            task.update(status="cancelled", message=None)
            if task_id in processes:
                processes[task_id].terminate()
        return reply({"task": task})

    return router
