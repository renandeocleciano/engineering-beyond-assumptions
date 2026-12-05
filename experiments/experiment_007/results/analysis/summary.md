# Experiment 007 — Matrix Analysis Notes

Recorded 2026-12-05. Source: `results/matrix/summary.json` (24/24 cells ok).

| Scenario | Amplification | Completions | Reading |
| --- | --- | --- | --- |
| A immediate | 5.0 | 0/12 | Retry storm burned budget during outage |
| B backoff | ~4.9–5.0 | 2–5/12 | Jitter preserved residual recovery capacity |
| C breaker | 1.25 | 12/12 | Local CB cut HTTP pressure |
| D breaker+budget | 1.25 | 12/12 | Combined protection completed all offered ops |
| E blind replay | 3.5 | 0/6 | Replay while unhealthy amplified HTTP |
| F controlled | 1.5 | 3/6 | Rejected unhealthy replay; recovered after gate |
| G multi local | 1.75 | 16/16 | No measured half-open overload at this capacity |
| H coordinated | 1.75 | 16/16 | Same outcomes as G — coordination delta inconclusive |

Do not publish G≪H or half-open storm superiority claims from this matrix alone.
