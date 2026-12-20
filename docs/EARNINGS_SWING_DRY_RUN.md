# Dry-run example

Fictional test fixture only. ABC and the prices below do not represent a real recommendation.

```text
ABC | Bullish | CONFIRMED
Trigger: 2 completed 4h closes beyond 102.12 | Entry reference: 107.00
Invalidation: 97.88 | Target: 110.00 | Horizon: 10 sessions
Instrument: No executable option quote | Planned-exit R/R: Unavailable
Underlying R/R: 0.33 (advisory) | Evidence: Unvalidated | Probability: Unvalidated
Risks/data limitations: R/R below advisory threshold; confirmed setup remains visible; Stops cannot guarantee fills through gaps; stop-limit orders may not fill; Daily and four-hour thesis; no two-minute exit rule; No calibrated probability or demonstrated options expectancy
```

The configured advisory threshold is 20. The low-RR price setup stays CONFIRMED; no trade or alert was sent.
