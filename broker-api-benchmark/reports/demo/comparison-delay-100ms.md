# Run comparison: `baseline` (baseline) vs `delay-100ms` (candidate)

The runs differ in: scenario. Read the deltas with that in mind.

A verdict of increase or decrease means the 95% confidence intervals of the two runs do not overlap. `n/a` is unknown, never zero.

| Plan | Broker | Metric | Quantile | Baseline n | Candidate n | Baseline | Candidate | Delta | Delta % | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| rest-full | dhan | rtt | p50 | 520 | 520 | 29.9 ms | 29.9 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | rtt | p95 | 520 | 520 | 34.7 ms | 34.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | rtt | p99 | 520 | 520 | 151 ms | 151 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | ttfb | p50 | 520 | 520 | 29.9 ms | 29.9 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | ttfb | p95 | 520 | 520 | 34.7 ms | 34.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | ttfb | p99 | 520 | 520 | 151 ms | 151 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | quote_age | p50 | 520 | 520 | 1.03 s | 1.03 s | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | quote_age | p95 | 520 | 520 | 1.23 s | 1.23 s | 0 ns | +0.0% | no_significant_change |
| rest-full | dhan | quote_age | p99 | 520 | 520 | 1.25 s | 1.25 s | 0 ns | +0.0% | no_significant_change |
| rest-full | groww | rtt | p50 | 520 | 520 | 40.0 ms | 140 ms | 100 ms | +249.9% | increase |
| rest-full | groww | rtt | p95 | 520 | 520 | 44.7 ms | 145 ms | 100 ms | +224.0% | increase |
| rest-full | groww | rtt | p99 | 520 | 520 | 157 ms | 257 ms | 100 ms | +63.7% | no_significant_change |
| rest-full | groww | ttfb | p50 | 520 | 520 | 40.0 ms | 140 ms | 100 ms | +249.9% | increase |
| rest-full | groww | ttfb | p95 | 520 | 520 | 44.7 ms | 145 ms | 100 ms | +224.0% | increase |
| rest-full | groww | ttfb | p99 | 520 | 520 | 157 ms | 257 ms | 100 ms | +63.7% | no_significant_change |
| rest-full | groww | quote_age | p50 | 520 | 520 | 290 ms | 390 ms | 99.9 ms | +34.4% | increase |
| rest-full | groww | quote_age | p95 | 520 | 520 | 295 ms | 395 ms | 99.9 ms | +33.9% | increase |
| rest-full | groww | quote_age | p99 | 520 | 520 | 407 ms | 507 ms | 100 ms | +24.6% | no_significant_change |
| rest-full | upstox | rtt | p50 | 520 | 520 | 50.1 ms | 50.1 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | rtt | p95 | 520 | 520 | 54.7 ms | 54.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | rtt | p99 | 520 | 520 | 169 ms | 169 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | ttfb | p50 | 520 | 520 | 50.1 ms | 50.1 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | ttfb | p95 | 520 | 520 | 54.7 ms | 54.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | ttfb | p99 | 520 | 520 | 169 ms | 169 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | quote_age | p50 | 520 | 520 | 300 ms | 300 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | quote_age | p95 | 520 | 520 | 305 ms | 305 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | upstox | quote_age | p99 | 520 | 520 | 419 ms | 419 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | rtt | p50 | 520 | 520 | 60.0 ms | 60.0 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | rtt | p95 | 520 | 520 | 64.7 ms | 64.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | rtt | p99 | 520 | 520 | 179 ms | 179 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | ttfb | p50 | 520 | 520 | 60.0 ms | 60.0 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | ttfb | p95 | 520 | 520 | 64.7 ms | 64.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | ttfb | p99 | 520 | 520 | 179 ms | 179 ms | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | quote_age | p50 | 520 | 520 | 1.16 s | 1.16 s | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | quote_age | p95 | 520 | 520 | 1.26 s | 1.26 s | 0 ns | +0.0% | no_significant_change |
| rest-full | zerodha | quote_age | p99 | 520 | 520 | 1.27 s | 1.27 s | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | rtt | p50 | 520 | 520 | 42.8 ms | 42.8 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | rtt | p95 | 520 | 520 | 47.7 ms | 47.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | rtt | p99 | 520 | 520 | 163 ms | 163 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | ttfb | p50 | 520 | 520 | 42.8 ms | 42.8 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | ttfb | p95 | 520 | 520 | 47.7 ms | 47.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | ttfb | p99 | 520 | 520 | 163 ms | 163 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | dhan | quote_age | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | dhan | quote_age | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | dhan | quote_age | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | groww | rtt | p50 | 520 | 520 | 53.3 ms | 153 ms | 100 ms | +187.8% | increase |
| rest-ltp | groww | rtt | p95 | 520 | 520 | 57.7 ms | 158 ms | 100 ms | +173.3% | increase |
| rest-ltp | groww | rtt | p99 | 520 | 520 | 172 ms | 272 ms | 100 ms | +58.0% | no_significant_change |
| rest-ltp | groww | ttfb | p50 | 520 | 520 | 53.3 ms | 153 ms | 100 ms | +187.8% | increase |
| rest-ltp | groww | ttfb | p95 | 520 | 520 | 57.7 ms | 158 ms | 100 ms | +173.3% | increase |
| rest-ltp | groww | ttfb | p99 | 520 | 520 | 172 ms | 272 ms | 100 ms | +58.0% | no_significant_change |
| rest-ltp | groww | quote_age | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | groww | quote_age | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | groww | quote_age | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | upstox | rtt | p50 | 520 | 520 | 62.8 ms | 62.8 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | upstox | rtt | p95 | 520 | 520 | 67.7 ms | 67.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | upstox | rtt | p99 | 520 | 520 | 181 ms | 181 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | upstox | ttfb | p50 | 520 | 520 | 62.8 ms | 62.8 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | upstox | ttfb | p95 | 520 | 520 | 67.7 ms | 67.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | upstox | ttfb | p99 | 520 | 520 | 181 ms | 181 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | upstox | quote_age | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | upstox | quote_age | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | upstox | quote_age | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | zerodha | rtt | p50 | 520 | 520 | 73.2 ms | 73.2 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | zerodha | rtt | p95 | 520 | 520 | 77.7 ms | 77.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | zerodha | rtt | p99 | 520 | 520 | 194 ms | 194 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | zerodha | ttfb | p50 | 520 | 520 | 73.2 ms | 73.2 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | zerodha | ttfb | p95 | 520 | 520 | 77.7 ms | 77.7 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | zerodha | ttfb | p99 | 520 | 520 | 194 ms | 194 ms | 0 ns | +0.0% | no_significant_change |
| rest-ltp | zerodha | quote_age | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | zerodha | quote_age | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| rest-ltp | zerodha | quote_age | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | dhan | tick_age | p50 | 5200 | 5200 | 15.1 ms | 15.1 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | dhan | tick_age | p95 | 5200 | 5200 | 17.7 ms | 17.7 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | dhan | tick_age | p99 | 5200 | 5200 | 18.0 ms | 18.0 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | dhan | tick_gap | p50 | 5199 | 5199 | 500 ms | 500 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | dhan | tick_gap | p95 | 5199 | 5199 | 504 ms | 504 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | dhan | tick_gap | p99 | 5199 | 5199 | 505 ms | 505 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | dhan | ws_recovery | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | dhan | ws_recovery | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | dhan | ws_recovery | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | groww | tick_age | p50 | 5200 | 5200 | 20.1 ms | 20.1 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | groww | tick_age | p95 | 5200 | 5200 | 22.7 ms | 22.7 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | groww | tick_age | p99 | 5200 | 5200 | 23.0 ms | 23.0 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | groww | tick_gap | p50 | 5199 | 5199 | 500 ms | 500 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | groww | tick_gap | p95 | 5199 | 5199 | 504 ms | 504 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | groww | tick_gap | p99 | 5199 | 5199 | 505 ms | 505 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | groww | ws_recovery | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | groww | ws_recovery | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | groww | ws_recovery | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | upstox | tick_age | p50 | 5200 | 5200 | 25.0 ms | 25.0 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | upstox | tick_age | p95 | 5200 | 5200 | 27.7 ms | 27.7 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | upstox | tick_age | p99 | 5200 | 5200 | 28.0 ms | 28.0 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | upstox | tick_gap | p50 | 5199 | 5199 | 500 ms | 500 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | upstox | tick_gap | p95 | 5199 | 5199 | 504 ms | 504 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | upstox | tick_gap | p99 | 5199 | 5199 | 505 ms | 505 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | upstox | ws_recovery | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | upstox | ws_recovery | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | upstox | ws_recovery | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | zerodha | tick_age | p50 | 5200 | 5200 | 30.1 ms | 30.1 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | zerodha | tick_age | p95 | 5200 | 5200 | 32.8 ms | 32.8 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | zerodha | tick_age | p99 | 5200 | 5200 | 32.9 ms | 32.9 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | zerodha | tick_gap | p50 | 5199 | 5199 | 500 ms | 500 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | zerodha | tick_gap | p95 | 5199 | 5199 | 504 ms | 504 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | zerodha | tick_gap | p99 | 5199 | 5199 | 505 ms | 505 ms | 0 ns | +0.0% | no_significant_change |
| ws-ticks | zerodha | ws_recovery | p50 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | zerodha | ws_recovery | p95 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |
| ws-ticks | zerodha | ws_recovery | p99 | 0 | 0 | n/a | n/a | n/a | n/a | unknown |

