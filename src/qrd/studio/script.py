"""Video scripts: a fixed set of scene types the renderer knows how to draw from real data."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

SceneKind = Literal["title", "statement", "formula", "curves", "weights", "checks", "verdict"]

LIMITS = {"short": {"scenes": (4, 7), "words": 150}, "explainer": {"scenes": (7, 14), "words": 650}}


class Scene(BaseModel):
    kind: SceneKind
    narration: str = Field(min_length=5, max_length=900)
    on_screen: str = Field(default="", max_length=160, description="Short caption or heading for the scene")
    latex: str = Field(default="", max_length=240, description="Only for kind=formula: one LaTeX math expression")

    @model_validator(mode="after")
    def formula_needs_latex(self):
        if self.kind == "formula" and not self.latex.strip():
            raise ValueError("a formula scene needs latex")
        if "\\input" in self.latex or "\\write" in self.latex or "\\include" in self.latex:
            raise ValueError("latex may only contain math")
        return self


class Script(BaseModel):
    format: Literal["short", "explainer"]
    title: str = Field(min_length=5, max_length=90)
    scenes: list[Scene]

    @model_validator(mode="after")
    def fits_format(self):
        lo, hi = LIMITS[self.format]["scenes"]
        if not lo <= len(self.scenes) <= hi:
            raise ValueError(f"a {self.format} needs {lo} to {hi} scenes, got {len(self.scenes)}")
        words = sum(len(s.narration.split()) for s in self.scenes)
        if words > LIMITS[self.format]["words"]:
            raise ValueError(f"a {self.format} allows {LIMITS[self.format]['words']} words of narration, got {words}")
        if self.scenes[0].kind != "title":
            raise ValueError("the first scene must be the title")
        if not any(s.kind == "verdict" for s in self.scenes):
            raise ValueError("a script must include the verdict scene")
        return self

    def texts(self) -> list[str]:
        return [self.title] + [t for s in self.scenes for t in (s.narration, s.on_screen, s.latex)]


DISCLAIMER = ("Research only, not investment advice. Backtest on index returns from the Kenneth R. French "
              "Data Library; past results do not predict future returns. Narration is AI-generated.")

WRITER = """You write scripts for short educational videos about one tested trading idea. The audience
is curious investors and students. Explain the strategy's math plainly, show what the test found, and
be honest: a rejected idea is a useful result, never spin it as a success.

Format: {fmt}. {fmt_rule}
Scene kinds the renderer can draw (it draws charts from the real data; you only narrate):
- title: opening; on_screen is the video title.
- statement: one idea in words; on_screen is a caption of at most 12 words.
- formula: one equation, given as LaTeX math in `latex` (no text commands); narrate what each symbol means.
- curves: growth of $1 for the strategy, buy and hold, and a constant portfolio at the same average exposure,
  with the holdout period shaded.
- weights: the strategy's share invested in the market over time.
- checks: the pass/fail table of the verdict gate.
- verdict: the verdict and the main reason.

Rules:
- Use only the scene kinds listed in the fact sheet's available_scenes.
- The fact sheet is the record of what was run; where the spec's text disagrees (for example the number of
  trials), the fact sheet wins. trials = trials run in this study; trials_charged = trials counted in the
  Deflated Sharpe, including earlier versions of the idea.
- Every number you write (in narration, captions or formulas) must come from the fact sheet or the spec
  below, rounded as shown there or as a percentage of it. Code rejects the script otherwise. Prefer few
  numbers; say "about" only with an allowed number.
- No advice, no predictions, no hype words. Say the data are index returns and the test is a backtest.
- Keep narration sentences short; it is read aloud.
{fix}
Fact sheet (JSON):
{facts}

Frozen spec (JSON):
{spec}

Reply with only one ```json fenced block matching this schema:
{schema}"""

FORMAT_RULES = {
    "short": "Vertical video under 60 seconds: 4 to 7 scenes, at most 150 words of narration in total. "
             "Open with a question, show the rule in one formula, show one chart, end with the verdict.",
    "explainer": "Landscape video of 3 to 4 minutes: 7 to 14 scenes, at most 650 words in total. Cover the "
                 "idea and its source, the rule step by step with one or two formulas, how the test avoids "
                 "look-ahead and counts every trial, the charts, each gate check, the verdict and its limits.",
}
