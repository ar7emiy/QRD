# Brief: volatility-managed US equity exposure

**Origin:** replication of a published result, adapted to an unlevered cash account.

**Source:** Alan Moreira and Tyler Muir, "Volatility-Managed Portfolios", NBER Working Paper 22208
(https://www.nber.org/papers/w22208), Journal of Finance 2017.

**Claim to test:** scaling equity exposure inversely to recent realized volatility raises
return per unit of risk, because volatility is persistent while expected returns do not rise
proportionally when volatility rises.

**Our constraints:**
- US stock market index versus T-bills only (dataset `ff_us_market_daily`).
- No leverage, no shorting: weight between 0 and 1. The paper's levered version is not testable here;
  say how that changes what the test can show.
- Decisions at a close, trades no earlier than the next close; trading costs included.
- A small, predeclared set of lookbacks, with the primary fixed before testing.
- Historical window from 1990 to the end of 2025; the prospective (paper-forward) period starts after today.

**What would count against it:** no factor-adjusted alpha, no improvement over a constant portfolio
with the same average exposure, or the effect disappearing after costs or in the holdout.
