"""Runtime settings, read from environment variables only.

The same code runs on a laptop, in Docker Compose and on Kubernetes; only these
variables change. Secrets (provider API keys) are read by the SDKs themselves and
never pass through this module.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _path(name: str, default: Path) -> Path:
    return Path(os.environ.get(name, str(default))).resolve()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    config_dir: Path
    model_mode: str          # live | record | replay
    data_mode: str           # french | synthetic
    replay_dir: Path
    data_mcp_url: str
    backtest_mcp_url: str
    lab_card_url: str
    lab_public_url: str
    budget_usd: float | None  # overrides config/models.yaml when set
    literature_mcp_url: str = "http://localhost:8103/mcp"
    literature_mode: str = "live"   # live | cache (cache: never call arXiv, use what is stored)
    studio_card_url: str = ""       # empty: no videos (the desk skips the studio step)

    @property
    def literature_dir(self) -> Path:
        return self.data_dir / "literature"

    @property
    def literature_seeds(self) -> list[Path]:
        """arXiv metadata shipped with a recording (CC0), read when the cache lacks an entry."""
        return [self.replay_dir / "literature"]

    @property
    def ideas_dir(self) -> Path:
        return self.data_dir / "ideas"

    @property
    def ledger_path(self) -> Path:
        return self.data_dir / "ledger.sqlite"

    @property
    def results_dir(self) -> Path:
        return self.data_dir / "results"

    @property
    def datasets_dir(self) -> Path:
        return self.data_dir / "datasets"


def load() -> Settings:
    mode = os.environ.get("QRD_MODEL_MODE", "live")
    if mode not in ("live", "record", "replay"):
        raise ValueError("QRD_MODEL_MODE must be live, record or replay")
    data_mode = os.environ.get("QRD_DATA_MODE", "french")
    if data_mode not in ("french", "synthetic"):
        raise ValueError("QRD_DATA_MODE must be french or synthetic")
    budget = os.environ.get("QRD_BUDGET_USD")
    s = Settings(
        data_dir=_path("QRD_DATA_DIR", REPO_ROOT / "var"),
        config_dir=_path("QRD_CONFIG_DIR", REPO_ROOT / "config"),
        model_mode=mode,
        data_mode=data_mode,
        replay_dir=_path("QRD_REPLAY_DIR", REPO_ROOT / "recordings" / "default"),
        data_mcp_url=os.environ.get("QRD_DATA_MCP_URL", "http://localhost:8101/mcp"),
        backtest_mcp_url=os.environ.get("QRD_BACKTEST_MCP_URL", "http://localhost:8102/mcp"),
        lab_card_url=os.environ.get("QRD_LAB_CARD_URL",
                                    "http://localhost:8201/.well-known/agent-card.json"),
        lab_public_url=os.environ.get("QRD_LAB_PUBLIC_URL", "http://localhost:8201"),
        budget_usd=float(budget) if budget else None,
        literature_mcp_url=os.environ.get("QRD_LITERATURE_MCP_URL", "http://localhost:8103/mcp"),
        literature_mode=os.environ.get("QRD_LITERATURE_MODE", "live"),
        studio_card_url=os.environ.get("QRD_STUDIO_CARD_URL", ""),
    )
    if s.literature_mode not in ("live", "cache"):
        raise ValueError("QRD_LITERATURE_MODE must be live or cache")
    for d in (s.data_dir, s.results_dir, s.datasets_dir, s.literature_dir, s.ideas_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s
