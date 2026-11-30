"""Append-only trial ledger (SQLite).

Every model call, frozen spec, trial and verdict is recorded, failures included. The
ledger is the system's memory and the source the report and video must match.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_calls (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, run_id TEXT, agent TEXT NOT NULL,
  model TEXT NOT NULL, mode TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
  cost_usd REAL NOT NULL, ok INTEGER NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS specs (
  spec_hash TEXT PRIMARY KEY, at TEXT NOT NULL, run_id TEXT, idea_id TEXT NOT NULL,
  version INTEGER NOT NULL, spec_json TEXT NOT NULL, approval TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trials (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, study_id TEXT NOT NULL, spec_hash TEXT NOT NULL,
  idea_id TEXT NOT NULL, name TEXT NOT NULL, params_json TEXT NOT NULL,
  sharpe_per_period REAL, is_primary INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS studies (
  study_id TEXT PRIMARY KEY, at TEXT NOT NULL, spec_hash TEXT NOT NULL, idea_id TEXT NOT NULL,
  data_mode TEXT NOT NULL, dataset_sha256 TEXT, verdict TEXT NOT NULL, result_path TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ideas (
  idea_id TEXT PRIMARY KEY, at TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
  title TEXT NOT NULL, url TEXT, published TEXT, status TEXT NOT NULL, score REAL,
  brief TEXT NOT NULL, reason TEXT, run_id TEXT, verdict TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS code_approvals (
  spec_hash TEXT PRIMARY KEY, at TEXT NOT NULL, code_sha256 TEXT NOT NULL, approved_by TEXT NOT NULL,
  note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, run_id TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # --- model spend -------------------------------------------------------
    def record_call(self, *, run_id: str | None, agent: str, model: str, mode: str,
                    input_tokens: int, output_tokens: int, cost_usd: float, ok: bool,
                    note: str = "") -> None:
        with self._conn() as c:
            c.execute("INSERT INTO model_calls (at, run_id, agent, model, mode, input_tokens,"
                      " output_tokens, cost_usd, ok, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (now(), run_id, agent, model, mode, input_tokens, output_tokens,
                       cost_usd, int(ok), note))

    def total_cost(self) -> float:
        with self._conn() as c:
            return float(c.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM model_calls").fetchone()[0])

    def calls(self, run_id: str | None = None) -> list[dict]:
        with self._conn() as c:
            q = "SELECT * FROM model_calls" + (" WHERE run_id = ?" if run_id else "") + " ORDER BY id"
            return [dict(r) for r in c.execute(q, (run_id,) if run_id else ())]

    # --- specs and trials --------------------------------------------------
    def freeze_spec(self, *, spec_hash: str, run_id: str, idea_id: str, version: int,
                    spec_json: str, approval: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO specs VALUES (?,?,?,?,?,?,?)",
                      (spec_hash, now(), run_id, idea_id, version, spec_json, approval))

    def get_spec(self, spec_hash: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM specs WHERE spec_hash = ?", (spec_hash,)).fetchone()
            return dict(row) if row else None

    def find_spec(self, prefix: str) -> dict | None:
        """A frozen spec by its full hash or a unique prefix of at least 8 characters."""
        prefix = prefix.strip().lower()
        if len(prefix) < 8 or any(ch not in "0123456789abcdef" for ch in prefix):
            return None
        with self._conn() as c:
            rows = c.execute("SELECT * FROM specs WHERE spec_hash LIKE ?", (prefix + "%",)).fetchall()
            return dict(rows[0]) if len(rows) == 1 else None

    def latest_spec_for_idea(self, idea_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM specs WHERE idea_id = ? ORDER BY at DESC, rowid DESC LIMIT 1",
                            (idea_id,)).fetchone()
            return dict(row) if row else None

    # --- owner approval of agent-written code --------------------------------
    def approve_code(self, *, spec_hash: str, code_sha256: str, approved_by: str, note: str) -> None:
        """Recorded only by the owner's `qrd approve` command; no agent has a tool that calls this."""
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO code_approvals VALUES (?,?,?,?,?)",
                      (spec_hash, now(), code_sha256, approved_by, note))

    def code_approval(self, spec_hash: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM code_approvals WHERE spec_hash = ?", (spec_hash,)).fetchone()
            return dict(row) if row else None

    def review_rounds(self, run_id: str) -> list[dict]:
        """The Skeptic rounds of the run that froze a spec (for reports of later test runs)."""
        return [json.loads(e["payload"]) for e in self.events(run_id) if e["kind"] == "review_round"]

    def prior_trial_sharpes(self, idea_id: str, exclude_spec: str, data_mode: str | None = None) -> list[float]:
        """Per-period Sharpes of every earlier trial of this idea: all of them count, each once.

        Re-running a frozen spec (a replay, a reproduction) records its trials again; those are the
        same trials, not new attempts, so each (spec, trial name) counts once, from its first run.
        With ``data_mode``, only trials run on that kind of data count (synthetic tests do not
        count against real-data studies).
        """
        sql = ("SELECT t.sharpe_per_period FROM trials t WHERE t.id IN ("
               " SELECT MIN(t2.id) FROM trials t2 JOIN studies s ON s.study_id = t2.study_id"
               " WHERE t2.idea_id = ? AND t2.spec_hash != ? AND t2.sharpe_per_period IS NOT NULL"
               + (" AND s.data_mode = ?" if data_mode else "") +
               " GROUP BY t2.spec_hash, t2.name)")
        args = (idea_id, exclude_spec, data_mode) if data_mode else (idea_id, exclude_spec)
        with self._conn() as c:
            return [float(r[0]) for r in c.execute(sql, args)]

    def record_study(self, *, study_id: str, spec_hash: str, idea_id: str, data_mode: str,
                     dataset_sha256: str | None, verdict: str, result_path: str,
                     trials: list[dict[str, Any]]) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO studies VALUES (?,?,?,?,?,?,?,?)",
                      (study_id, now(), spec_hash, idea_id, data_mode, dataset_sha256, verdict, result_path))
            for t in trials:
                c.execute("INSERT INTO trials (at, study_id, spec_hash, idea_id, name, params_json,"
                          " sharpe_per_period, is_primary) VALUES (?,?,?,?,?,?,?,?)",
                          (now(), study_id, spec_hash, idea_id, t["name"], json.dumps(t["params"]),
                           t["sharpe_per_period"], int(t["is_primary"])))

    def study(self, study_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM studies WHERE study_id = ?", (study_id,)).fetchone()
            return dict(row) if row else None

    def tested_versions(self, idea_id: str) -> int:
        """Distinct specs of this idea that have been run. Only these count as versions."""
        with self._conn() as c:
            return c.execute("SELECT COUNT(DISTINCT spec_hash) FROM studies WHERE idea_id = ?",
                             (idea_id,)).fetchone()[0]

    # -- idea queue ---------------------------------------------------------------
    # awaiting_approval: frozen with agent-written code, waiting for the owner to read and approve it;
    # approved: the owner approved it, ready to be backtested.
    IDEA_STATUSES = ("queued", "running", "tested", "skipped", "failed", "awaiting_approval", "approved")

    def add_idea(self, *, idea_id: str, source: str, source_id: str, title: str, url: str | None,
                 published: str | None, score: float | None, brief: str, reason: str = "") -> bool:
        """Queue an idea. Returns False if this idea or this source paper is already known."""
        with self._conn() as c:
            if c.execute("SELECT 1 FROM ideas WHERE idea_id = ? OR (source = ? AND source_id = ?)",
                         (idea_id, source, source_id)).fetchone():
                return False
            c.execute("INSERT INTO ideas (idea_id, at, source, source_id, title, url, published, status,"
                      " score, brief, reason, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (idea_id, now(), source, source_id, title, url, published, "queued", score, brief,
                       reason, now()))
            return True

    def get_idea(self, idea_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM ideas WHERE idea_id = ?", (idea_id,)).fetchone()
            return dict(row) if row else None

    def ideas(self, status: str | None = None) -> list[dict]:
        with self._conn() as c:
            q = "SELECT * FROM ideas" + (" WHERE status = ?" if status else "") + " ORDER BY score DESC, at"
            return [dict(r) for r in c.execute(q, (status,) if status else ())]

    def source_known(self, source: str, source_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM ideas WHERE source = ? AND source_id = ?",
                             (source, source_id)).fetchone() is not None

    def update_idea(self, idea_id: str, **fields) -> None:
        allowed = {"status", "reason", "run_id", "verdict", "score"}
        if not fields or set(fields) - allowed:
            raise ValueError(f"can only update {sorted(allowed)}")
        if "status" in fields and fields["status"] not in self.IDEA_STATUSES:
            raise ValueError(f"status must be one of {self.IDEA_STATUSES}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._conn() as c:
            c.execute(f"UPDATE ideas SET {cols}, updated = ? WHERE idea_id = ?",
                      (*fields.values(), now(), idea_id))

    def latest_study_for_spec(self, spec_hash: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM studies WHERE spec_hash = ? ORDER BY at DESC LIMIT 1",
                            (spec_hash,)).fetchone()
            return dict(row) if row else None

    def calls_between(self, start: str, end: str, agent: str) -> list[dict]:
        """Calls made by a remote service (which cannot see our run id) during a run."""
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM model_calls WHERE agent = ? AND at >= ? AND at <= ? ORDER BY id",
                (agent, start, end))]

    def log(self, kind: str, payload: dict, run_id: str | None = None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO events (at, run_id, kind, payload) VALUES (?,?,?,?)",
                      (now(), run_id, kind, json.dumps(payload, default=str)))

    def events(self, run_id: str) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,))]
