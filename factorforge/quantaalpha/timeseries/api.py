"""HTTP routes of the time-series backtest (mounted by frontend-v2/backend/app.py)."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from quantaalpha.timeseries.data import BARS_PER_DAY, find_files
from quantaalpha.timeseries.factors import formula_problem

SUFFIX = "_timeseries.json"
MAX_FORMULAS = 100


class Formula(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    expression: str = Field(..., min_length=1, max_length=4000)


class StartRequest(BaseModel):
    symbol: str = Field(..., pattern="^[A-Z0-9]{2,20}USDT$")
    interval: str = Field("1h", pattern="^(30m|1h)$")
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

    @field_validator("segments")
    @classmethod
    def periods_are_ordered(cls, segments):
        if set(segments) != {"train", "valid", "test"}:
            raise ValueError("segments needs train, valid and test")
        (a, b), (c, d), (e, f) = (segments[name] for name in ("train", "valid", "test"))
        if not a <= b < c <= d < e <= f:
            raise ValueError("Training, validation and test periods must be ordered and must not overlap")
        return segments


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


def create_router(project_root: Path, load_env: Callable[[], dict[str, str]]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/timeseries")
    results = project_root / "data" / "results" / "timeseries"
    tasks: dict[str, dict[str, Any]] = {}
    processes: dict[str, asyncio.subprocess.Process] = {}
    jobs: set[asyncio.Task] = set()

    def reply(data: Any) -> dict:
        return {"success": True, "data": data, "error": None, "message": None}

    def saved_task(path: Path) -> dict:
        return {"taskId": path.name[:-len(SUFFIX)], "status": "completed", "message": None,
                "createdAt": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                "result": json.loads(path.read_text(encoding="utf-8"))}

    async def execute(task: dict, config: dict) -> None:
        output = results / f"{task['taskId']}{SUFFIX}"
        request = results / f"{task['taskId']}.request.json"
        lines: list[str] = []
        try:
            results.mkdir(parents=True, exist_ok=True)
            request.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-W", "ignore", "-m", "quantaalpha.timeseries.run",
                "--config", str(request), "--output", str(output),
                cwd=str(project_root), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            processes[task["taskId"]] = process
            if task["status"] == "cancelled":
                process.terminate()
            while line := await process.stdout.readline():
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    lines.append(text[:500])
                    task["message"] = text[:200]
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
            "libraryFormulas": formulas[:MAX_FORMULAS],
        })

    @router.post("/start")
    async def start(request: StartRequest):
        if any(task["status"] == "running" for task in tasks.values()):
            raise HTTPException(status_code=409, detail="已有时序回测在运行，请等待完成或先停止")
        env = load_env()
        folder = env.get("TIMESERIES_DATA_DIR", "")
        files = await asyncio.to_thread(find_files, folder)
        if request.interval not in files.get(request.symbol, {}):
            raise HTTPException(status_code=400, detail=f"数据目录中没有 {request.symbol} 的 {request.interval} 数据")
        task = {"taskId": f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}", "status": "running",
                "message": None, "createdAt": datetime.now().isoformat(), "result": None}
        tasks[task["taskId"]] = task
        payload = request.model_dump(mode="json")
        payload["dataDir"] = folder
        payload["fundingStore"] = env.get("CRYPTO_QLIB_DATA_DIR") or str(project_root / "data" / "qlib" / "binance_usdm")
        job = asyncio.create_task(execute(task, payload))
        jobs.add(job)  # asyncio keeps only a weak reference
        job.add_done_callback(jobs.discard)
        return reply({"task": task})

    @router.get("/latest")
    async def latest():
        if tasks:
            return reply({"task": max(tasks.values(), key=lambda task: task["createdAt"])})
        files = list(results.glob(f"*{SUFFIX}"))
        if not files:
            return reply({"task": None})
        return reply({"task": await asyncio.to_thread(saved_task, max(files, key=lambda p: p.stat().st_mtime))})

    @router.get("/{task_id}")
    async def status(task_id: str):
        if task_id not in tasks:
            raise HTTPException(status_code=404, detail="Task not found")
        return reply({"task": tasks[task_id]})

    @router.delete("/{task_id}")
    async def cancel(task_id: str):
        task = tasks.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        if task["status"] == "running":
            task.update(status="cancelled", message=None)
            if task_id in processes:
                processes[task_id].terminate()
        return reply({"task": task})

    return router
