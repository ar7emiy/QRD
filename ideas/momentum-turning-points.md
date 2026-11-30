# Brief: momentum turning points on the US stock market

**Origin:** replication of a published result, adapted to an unlevered cash account.

**Sources:**
- Christian Goulding, Campbell Harvey and Michele Mazzoleni, "Momentum Turning Points", Journal of
  Financial Economics 149(3), 2023, pp. 378-406 (https://doi.org/10.1016/j.jfineco.2023.05.007).
  Studies slow and fast trend signals on equity indices.
- The same authors, "Breaking Bad Trends", Financial Analysts Journal, 2023
  (https://doi.org/10.1080/0015198X.2023.2270084; open copy:
  https://people.duke.edu/~charvey/Research/Published_Papers/P167_Breaking_bad_trends.pdf).
  States the implementable rule used here (its equations 7 to 10 and Appendix C).

**Claim to test:** when the 12-month trend and a short-horizon trend disagree, the market is at a
possible turning point. Blending slow and fast trend after such months, with blend weights learned
only from earlier turning points, does better than a static 12-month trend rule.

**The published rule** (monthly; every input comes from months before the decision):
- Slow signal: average of the previous 12 monthly excess returns. Fast signal: average of the previous
  2 monthly excess returns (the main choice in the follow-up; 1 and 3 months are alternatives).
- States: Bull (slow >= 0, fast >= 0), Correction (slow >= 0, fast < 0), Bear (both < 0),
  Rebound (slow < 0, fast >= 0).
- Position: Bull +1, Bear -1, Correction 1 - 2*aCo, Rebound 2*aRe - 1. aCo and aRe are the weights on
  the fast strategy, from Appendix C: built from average returns and average squared returns in each
  earlier state, normalized by a constant C from earlier Bull and Bear months. They are estimated from
  all prior months, re-estimated every 30 months, clipped to [0, 1], and need at least 12 months in each
  state.

**Our constraints:**
- US stock market index versus T-bills only (dataset `ff_us_market_daily`), monthly excess returns
  compounded from daily data.
- No leverage, no shorting: weight = max(0, published position). So Bull 1, Bear 0 (cash),
  Correction max(0, 1 - 2*aCo), Rebound max(0, 2*aRe - 1). The paper's short positions in bear markets
  are not testable here; say how that changes what the test can show.
- Decisions at a month-end close, trades no earlier than the next close; trading costs included.
- Use the data before 1990 (from 1926) to warm up the blend weights; the evaluation window starts 1990.
- A small, predeclared set of trials, with the primary fixed before testing: fast window 2 months
  (primary), 1 month, 3 months, and the static 12-month rule with no blending, so the comparison the
  paper makes is part of the study.
- Historical window from 1990 to the end of 2025; the prospective (paper-forward) period starts after
  today.
- First public: presented at the AEA meetings in January 2021, journal issue September 2023. Use
  publication_date 2021-01-03 (the earlier date, so "after publication" is not overstated as unseen).
  The report shows before and after that date as a diagnostic, not part of the verdict.

**What would count against it:** no factor-adjusted alpha; no improvement over a constant portfolio
with the same average exposure; the dynamic rule not beating the static 12-month rule; or the effect
disappearing after costs or in the holdout.

**Implementation:** write the rule as a `composite` program of building blocks (no fixed family matches it),
which passes the same look-ahead test as every strategy.
