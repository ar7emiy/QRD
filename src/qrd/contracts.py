"""Research contracts: what an LLM may propose, and what code will accept.

``ResearchIdea`` and ``DataRequirement`` are adapted from the author's private research
code. ``Implementation`` maps the idea onto strategy families the deterministic engine supports.
Only the "custom" family carries agent-written code, and that code runs only in the sandbox, after
code checks, look-ahead tests and the owner's approval (see qrd.quant.custom).
"""
from __future__ import annotations

from datetime import date
from typing import Optional, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DataRequirement(Contract):
    name: str = Field(min_length=3)
    units: str = Field(min_length=1)
    availability_rule: str = Field(min_length=10)
    revision_policy: str = Field(min_length=10)
    missing_data_action: Literal["skip_signal", "freeze_new_risk", "exit_under_existing_plan"]


StrategyFamily = Literal["volatility_managed", "time_series_momentum", "buy_and_hold", "composite", "custom"]
Rebalance = Literal["daily", "weekly", "monthly"]


class Implementation(Contract):
    """How the engine expresses the idea. Every entry in ``trials`` counts as a trial."""
    dataset: str = Field(min_length=3)
    family: StrategyFamily
    trials: dict[str, dict[str, Any]] = Field(min_length=1)
    primary: str
    rebalance: Rebalance
    execution_lag_days: int = Field(ge=1, le=5)
    cost_bps: float = Field(ge=0, le=100)
    max_weight: float = Field(gt=0, le=1.0)
    code: Optional[str] = Field(
        default=None, max_length=12000,
        description='Only for family "custom": Python source defining weights(data, params). '
                    'Every trial runs this same code with its own params.')

    @model_validator(mode="after")
    def primary_is_a_trial(self):
        if self.primary not in self.trials:
            raise ValueError("primary must name one of the trials")
        if (self.family == "custom") != (self.code is not None):
            raise ValueError('code is required for family "custom" and not allowed for any other family')
        return self


class ResearchIdea(Contract):
    idea_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    version: int = Field(ge=1)
    origin: Literal["independent", "replication"]
    title: str = Field(min_length=5)
    economic_mechanism: str = Field(min_length=30)
    falsification: list[str] = Field(min_length=1)
    source_urls: list[HttpUrl] = Field(min_length=1)
    publication_date: Optional[date] = Field(
        default=None, description="When the source first became public (working paper or journal); "
                                  "used to report results before and after publication separately")
    universe: list[str] = Field(min_length=1, max_length=50)
    data_requirements: list[DataRequirement] = Field(min_length=1)
    signal_rule: str = Field(min_length=20)
    entry_rule: str = Field(min_length=20)
    exit_rule: str = Field(min_length=20)
    sizing_rule: str = Field(min_length=20)
    benchmarks: list[str] = Field(min_length=1)
    primary_metric: str = Field(min_length=5)
    rejection_rules: list[str] = Field(min_length=1)
    max_trials: int = Field(ge=1, le=12)
    historical_start: date
    historical_end: date
    prospective_start: date
    research_only: Literal[True] = True

    @model_validator(mode="after")
    def dates_and_identity(self):
        if self.historical_start >= self.historical_end or self.prospective_start <= self.historical_end:
            raise ValueError("Historical window must end before the prospective test starts")
        if len(set(self.universe)) != len(self.universe):
            raise ValueError("Duplicate instruments in research universe")
        return self


class StudySpec(ResearchIdea):
    """A complete, runnable research specification."""
    implementation: Implementation

    @model_validator(mode="after")
    def trials_within_budget(self):
        if len(self.implementation.trials) > self.max_trials:
            raise ValueError(f"{len(self.implementation.trials)} trials exceed max_trials={self.max_trials}")
        return self


class Issue(Contract):
    severity: Literal["blocking", "major", "minor"]
    category: str = Field(min_length=3)
    description: str = Field(min_length=10)
    fix: str = Field(min_length=5)


class Critique(Contract):
    """The Skeptic's review. Blocking issues stop a spec; majors are revised if rounds remain."""
    decision: Literal["approve", "revise", "reject"]
    issues: list[Issue] = Field(default_factory=list)
    summary: str = Field(min_length=10)

    @property
    def blocking(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "blocking"]

    @property
    def major(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "major"]


def code_checks(spec: StudySpec, today: date) -> list[str]:
    """Rules code enforces regardless of what any reviewer says."""
    problems = []
    if spec.historical_end >= today:
        problems.append("historical_end must be in the past")
    if spec.prospective_start <= today:
        problems.append("prospective_start must be in the future")
    return problems
