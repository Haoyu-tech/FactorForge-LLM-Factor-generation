"""Where a factor's computed daily values are cached.

A factor's values depend on the data store and the universe, not only on its
formula: the same formula gives different numbers on the S&P 500 store and
the CRSP store, and cross-sectional operators rank within the universe. The
stable cache used to be ``factor_cache/<md5(expression)>.pkl``, so a run on
one market could read another market's values, and a rebuilt store kept
serving values computed on the old one.

Each (store, universe, store build) now has its own folder::

    data/results/factor_cache/<store>__<universe>__<tag>/<md5(expression)>.pkl

``tag`` hashes the store's resolved path, the universe and the store's build
identity (``built_at_utc`` in ``wrds_manifest.json``, else the modification
time of ``calendars/day.txt``). Rebuilding a store therefore starts a new
folder; the old one is no longer read and cache cleanup removes it.

The file key also includes an operator revision for affected formulas. A
mining run's ``result.h5`` is reusable only if its revision matches and it
postdates the store build (``h5_is_current``).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

SCOPE_SEPARATOR = "__"


def formula_revision(expression: str) -> str:
    """Version only expressions affected by changes to an operator or field.

    ``log-natural-v1``: LOG became the natural log. ``return-close-v1``: backtests
    used to read ``$return`` as ``$ret_total`` while mining used the close-to-close
    return; values cached under the old reading must be recomputed.
    """
    expression = expression or ""
    revisions = []
    if re.search(r"\bLOG\s*\(", expression, re.IGNORECASE):
        revisions.append("log-natural-v1")
    if re.search(r"\$return(?![A-Za-z0-9_])", expression):
        revisions.append("return-close-v1")
    return "+".join(revisions)


def expression_key(expression: str) -> str:
    expression = str(expression).strip()
    revision = formula_revision(expression)
    key = f"{expression}\0{revision}" if revision else expression
    return hashlib.md5(key.encode()).hexdigest()


def resolve_store(provider_uri: str | Path, project_root: str | Path | None = None) -> Path:
    path = Path(os.path.expanduser(str(provider_uri)))
    if not path.is_absolute() and project_root is not None:
        path = Path(project_root) / path
    return path.resolve()


def store_built_at(provider_uri: str | Path, project_root: str | Path | None = None) -> Optional[float]:
    """When the store was last built (epoch seconds), or None if it is not readable."""
    store = resolve_store(provider_uri, project_root)
    try:
        manifest = json.loads((store / "wrds_manifest.json").read_text(encoding="utf-8"))
        built = manifest.get("built_at_utc")
        if built:
            return datetime.fromisoformat(str(built).replace("Z", "+00:00")).timestamp()
    except (OSError, ValueError, TypeError):
        pass
    try:
        return (store / "calendars" / "day.txt").stat().st_mtime
    except OSError:
        return None


def store_build_id(provider_uri: str | Path, project_root: str | Path | None = None) -> str:
    built = store_built_at(provider_uri, project_root)
    return "unknown" if built is None else f"{built:.6f}"


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value)).strip("-").replace(SCOPE_SEPARATOR, "_") or "x"


def cache_scope(provider_uri: str | Path, market: str, project_root: str | Path | None = None) -> str:
    """Folder name for values computed on ``market`` in the store at ``provider_uri``."""
    if not provider_uri or not market:
        raise ValueError("A factor cache scope needs both a data store and a universe")
    store = resolve_store(provider_uri, project_root)
    market = str(market).strip().lower()
    build = store_build_id(store)
    tag = hashlib.md5(f"{store}|{market}|{build}".encode()).hexdigest()[:10]
    return SCOPE_SEPARATOR.join((_slug(store.name), _slug(market), tag))


def scope_market(scope: str) -> str:
    """The universe a scope folder belongs to."""
    parts = str(scope).rsplit(SCOPE_SEPARATOR, 2)
    return parts[1] if len(parts) == 3 else ""


def store_and_market(env: Mapping[str, str]) -> tuple[str, str]:
    """(store, universe) of a run or evaluation environment."""
    from quantaalpha.market.profile import get_market_profile

    provider = env.get("QLIB_DATA_DIR") or env.get("WRDS_QLIB_DATA_DIR") or ""
    return provider, get_market_profile(dict(env)).instrument


def scope_from_env(env: Mapping[str, str], project_root: str | Path | None = None) -> str:
    provider, market = store_and_market(env)
    return cache_scope(provider, market, project_root)


def signal_cache_path(cache_root: str | Path, scope: str, expression: str) -> Path:
    return Path(cache_root) / scope / f"{expression_key(expression)}.pkl"


def h5_is_current(h5_path: str | Path | None, provider_uri: str | Path | None,
                  project_root: str | Path | None = None, *,
                  expression: str = "", cached_revision: str = "") -> bool:
    """Check that the mining output matches the store build and operator semantics."""
    if not h5_path or cached_revision != formula_revision(expression):
        return False
    path = Path(h5_path)
    try:
        written = path.stat().st_mtime
    except OSError:
        return False
    if not provider_uri:
        return False
    built = store_built_at(provider_uri, project_root)
    return built is not None and written >= built


# ---- Which store and universe a factor library belongs to ----

def library_market(path: str | Path, payload: Optional[Mapping[str, Any]] = None) -> tuple[str, str]:
    """(market_mode, market) of a library; legacy files without metadata are US/S&P 500."""
    metadata = (payload or {}).get("metadata", {}) if isinstance(payload, Mapping) else {}
    market_mode = str(metadata.get("market_mode") or "").lower()
    market = str(metadata.get("market") or "").lower()
    filename = Path(path).name.lower()
    if not market_mode:
        if "all_factors_library_crypto_" in filename:
            market_mode = "crypto"
        else:
            market_mode = "cn" if "all_factors_library_cn_" in filename else "us"
    if not market:
        if market_mode == "crypto":
            market = "binance_usdm"
        elif market_mode == "cn":
            market = next(
                (value for value in ("csi300", "csi500", "sme_composite")
                 if f"all_factors_library_cn_{value}" in filename),
                "csi300",
            )
        else:
            market = "sp500"
    return market_mode, market


def store_for_market(market_mode: str, market: str, env: Mapping[str, str],
                     project_root: str | Path) -> str:
    """The Qlib store that serves ``market``, as post-mining evaluation selects it."""
    from quantaalpha.market.universes import is_crsp_all, wrds_qlib_dir

    root = Path(project_root)
    if market_mode == "crypto":
        return env.get("CRYPTO_QLIB_DATA_DIR") or str(root / "data" / "qlib" / "binance_usdm")
    if market_mode == "cn":
        return env.get("CN_QLIB_DATA_DIR") or str(root / "data" / "qlib" / "cn_market")
    if is_crsp_all(market) or env.get("WRDS_QLIB_DATA_DIR"):
        return wrds_qlib_dir(market, env, root)
    return env.get("QLIB_DATA_DIR", "")


def library_store_env(path: str | Path, payload: Optional[Mapping[str, Any]],
                      env: Mapping[str, str], project_root: str | Path) -> dict[str, str]:
    """``env`` with the market, region and store of the library at ``path``."""
    market_mode, market = library_market(path, payload)
    out = dict(env)
    out["MARKET_MODE"] = market_mode
    out["QLIB_MARKET"] = market
    out["QLIB_REGION"] = "cn" if market_mode == "cn" else "us"
    if market_mode == "crypto":
        out["DATA_SOURCE"] = "binance_futures"
    store = store_for_market(market_mode, market, out, project_root)
    if store:
        out["QLIB_DATA_DIR"] = store
    return out
