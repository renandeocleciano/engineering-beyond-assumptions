# Experiment 004 evidence

| Path | Contents |
| --- | --- |
| `pilot/` | **Preliminary** pilot/overload JSON (pre-remediation). Known defects: lazy Session “hold”, shared uvicorn processes, cumulative DB counters, mislabeled `retry_exhausted`, contaminated multi-second p99 under collapse. **Do not treat as corrected evidence.** |
| `corrected/pilot/` | Cold-start pilot after connection-hold fix |
| `corrected/matrix/` | Corrected below/near/over × strategies A–E, 3 reps each |
| `corrected/*/logs/` | Per-cell uvicorn logs |

## Corrected configuration (matrix)

- Latency mode: **`holding_connection`** (eager `session.connection()` then sleep)
- Hold: **100 ms**; pool **5+5**; theoretical hold capacity ≈ **100 ops/s**
- Attempt timeout: **1.5 × hold** (250 ms)
- Loads: below ≈40/s, near ≈85/s, over ≈200/s
- Each cell: fresh uvicorn PID, truncated lab DB, run-scoped measured keys (`e4-{run_id}-m-`)

## Preliminary vs corrected

| Topic | `pilot/` (preliminary) | `corrected/` |
| --- | --- | --- |
| Connection hold | Misnamed; Session created without checkout | True pool hold |
| Process lifecycle | Shared long-lived APIs | Cold-start per cell |
| DB accounting | Cumulative global counts | Per-run measured key prefix |
| Retry counters | First failures counted as exhausted | Corrected semantics (v2) |
