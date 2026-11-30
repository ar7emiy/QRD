"""Datasets the desk can use.

``ff_us_market_daily``: US market and risk-free daily returns, plus SMB, HML and
momentum, from the Kenneth R. French Data Library. The files are copyrighted by
Fama and French and no redistribution license is stated, so they are downloaded at
run time into the local data directory and never committed or republished.

In ``synthetic`` mode the same dataset name resolves to a seeded simulated series with
volatility clustering, so tests and the offline demo run without any download.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
import zipfile

import httpx
import numpy as np
import pandas as pd

FRENCH_FTP = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp"
FRENCH_FILES = {"factors": "F-F_Research_Data_Factors_daily", "momentum": "F-F_Momentum_Factor_daily"}
FRENCH_TERMS = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html"

CATALOG = {
    "ff_us_market_daily": {
        "description": "US stock market (value-weighted CRSP universe) and 1-month T-bill daily "
                       "returns with SMB, HML and Mom factors.",
        "columns": {"mkt": "market total return, decimal", "rf": "risk-free return, decimal",
                    "Mkt-RF": "market excess return", "SMB": "size factor", "HML": "value factor",
                    "Mom": "momentum factor"},
        "frequency": "daily (trading days)",
        "availability": "Each day's mkt value is the value-weighted return from the previous close "
                        "to that day's close, so a live trader could compute a near-identical number "
                        "from index closes that evening; the library itself publishes about a month "
                        "later, which affects data freshness, not backtest timing. Not point-in-time: "
                        "CRSP revises history, though revisions to the aggregate market return are "
                        "small. Live trading would use a fund, whose returns differ slightly.",
        "source": FRENCH_TERMS,
        "rights": "Copyright Eugene F. Fama and Kenneth R. French; private research use only here.",
        "tradable_proxy": "A broad US equity index ETF (not modeled: index, not fund, returns)",
    }
}


@dataclass(frozen=True)
class Dataset:
    name: str
    frame: pd.DataFrame        # columns: mkt, rf, Mkt-RF, SMB, HML, Mom
    sha256: str
    mode: str

    def describe(self) -> dict:
        f = self.frame
        return {"name": self.name, "mode": self.mode, "start": str(f.index[0].date()),
                "end": str(f.index[-1].date()), "rows": len(f), "sha256": self.sha256,
                **CATALOG[self.name]}


def parse_french(payload: bytes) -> pd.DataFrame:
    """First table of a Ken French CSV zip as decimal returns (adapted from the author's private research code)."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        text = archive.read(archive.namelist()[0]).decode("latin-1")
    header, rows = None, []
    for line in text.splitlines():
        cells = [c.strip() for c in line.split(",")]
        if header is None:
            if len(cells) > 1 and cells[0] == "" and all(cells[1:]):
                header = cells[1:]
            continue
        if not cells[0].isdigit():
            if rows:
                break
            continue
        rows.append(cells[:len(header) + 1])
    if header is None or not rows:
        raise ValueError("Unrecognized Ken French file layout")
    index = pd.to_datetime([r[0] for r in rows], format="%Y%m%d")
    frame = pd.DataFrame([r[1:] for r in rows], columns=header, index=index).astype(float) / 100
    frame.index.name = "date"
    return frame


def _snapshot(root: Path, key: str, refresh: bool) -> bytes:
    """Download once per run directory; keep the bytes and their hash for provenance."""
    path = root / "french" / f"{FRENCH_FILES[key]}.zip"
    if path.exists() and not refresh:
        return path.read_bytes()
    url = f"{FRENCH_FTP}/{FRENCH_FILES[key]}_CSV.zip"
    resp = httpx.get(url, timeout=60, follow_redirects=True,
                     headers={"User-Agent": "qrd-research/0.1"})
    resp.raise_for_status()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(resp.content)
    tmp.replace(path)
    (path.with_suffix(".json")).write_text(json.dumps({"url": url, "sha256": hashlib.sha256(
        resp.content).hexdigest(), "terms": FRENCH_TERMS}, indent=2))
    return resp.content


def synthetic_market(seed: int = 7, start: str = "1990-01-02", years: int = 34) -> pd.DataFrame:
    """GARCH(1,1)-style market with a small risk premium and occasional crises."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=years * 252)
    n = len(idx)
    omega, alpha, beta = 2e-6, 0.09, 0.89
    var = np.empty(n)
    r = np.empty(n)
    var[0] = omega / (1 - alpha - beta)
    for t in range(n):
        if t:
            var[t] = omega + alpha * r[t - 1] ** 2 + beta * var[t - 1]
        r[t] = 0.0003 + np.sqrt(var[t]) * rng.standard_t(5) / np.sqrt(5 / 3)
    rf = np.full(n, 0.02 / 252)
    smb = rng.normal(0, 0.005, n)
    hml = rng.normal(0, 0.005, n)
    mom = rng.normal(0.0002, 0.007, n)
    frame = pd.DataFrame({"mkt": r + rf, "rf": rf, "Mkt-RF": r, "SMB": smb, "HML": hml, "Mom": mom},
                         index=idx)
    frame.index.name = "date"
    return frame


def load(name: str, data_root: Path, mode: str, refresh: bool = False) -> Dataset:
    if name not in CATALOG:
        raise KeyError(f"Unknown dataset {name!r}; available: {sorted(CATALOG)}")
    if mode == "synthetic":
        frame = synthetic_market()
    else:
        ff = parse_french(_snapshot(data_root, "factors", refresh))
        mom = parse_french(_snapshot(data_root, "momentum", refresh))
        mom.columns = [c.strip() for c in mom.columns]
        frame = ff.join(mom[["Mom"]], how="inner")
        frame["mkt"] = frame["Mkt-RF"] + frame["RF"]
        frame = frame.rename(columns={"RF": "rf"})[["mkt", "rf", "Mkt-RF", "SMB", "HML", "Mom"]]
    sha = hashlib.sha256(pd.util.hash_pandas_object(frame, index=True).values.tobytes()).hexdigest()
    return Dataset(name, frame, sha, mode)
