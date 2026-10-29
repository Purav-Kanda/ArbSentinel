# ArbSentinel

A verifier for options quotes. It checks real option chains against the no-arbitrage
relationships that must hold in a working market, flags violations, and is built to
tell a real violation apart from quote noise.

**Status: detection built, precision not yet measured.** European put-call parity,
American vertical bounds, noise filters with a stated cost floor, a synthetic recall
test, and the tooling for a labelled precision study are done. No precision figure
exists yet, because that needs a real volatile window reviewed by hand (see Results).

## Problem

Option prices are not free to move independently. If two strikes imply different
forward prices for the same index, a trader could lock in a risk-free profit, so in
a healthy market that does not happen for long. When a checker says it does happen,
it is usually wrong: the quotes were stale, out of sync, or the spread was wider than
the "violation". The hard part is not the formula, it is not crying wolf.

## Install

```bash
git clone <this repo> && cd arbsentinel
pip install -e ".[dev]"
python -m pytest          # tests
python -m ruff check .    # style and bug-pattern checks
```

Python 3.10+. The core uses only the standard library (plus `tzdata` on Windows).
No API keys are needed for the SPX checks. `.env.example` lists the Alpaca keys used
only by `scan-american`.

## First example

```bash
arbsentinel scan                                  # live delayed SPX chain, all expiries 7-60 days out
arbsentinel scan --expiry 2026-11-20 --raw        # one expiry, no filters or cost floor
arbsentinel scan --file chain.json --rate-percent 4.22   # offline and reproducible
arbsentinel spotcheck                             # market hours: is the spot gap still there?
arbsentinel preflight --db D:\arbdata\arb.db   # first: is everything ready?
arbsentinel record --db D:\arbdata\arb.db --count 140 --interval 180 --market-hours-only   # keep the db out of OneDrive
```

Real output from a saved 2026-10-23 snapshot:

```
SPXW 2026-11-20  T=28.0d
strikes used: 435  skipped: {'call_not_two_sided': 11}
forward consensus band: low=7647.99 high=7649.02 (consistent)
violations: 0
```

On Windows, if `arbsentinel` is "not recognized" (pip's script folder is not on PATH), use `python -m arbsentinel ...` instead; it is identical.

With Docker: `docker build -t arbsentinel . && docker run --rm arbsentinel scan`

## Commands

| command | what it does |
|---|---|
| `scan` | European put-call parity on a live or saved SPXW chain |
| `scan-american` | vertical-spread bounds on American single-name options (Alpaca; parser unverified live) |
| `recall` | synthetic-injection recall curve and minimum detectable error |
| `spotcheck` | diagnostic: does the option-implied forward curve line up with the quoted spot? |
| `record` | poll the live chain into SQLite; `--market-hours-only` waits for the open and stops at the close; skips polls where the market content did not change |
| `replay` | rescan stored snapshots, save one event per incident |
| `events` | export events to CSV for labelling, import labels back, or `--show ID` to print the quotes around one incident (`--config-id` when several scan settings exist) |
| `preflight` | before a long recording: checks Python, folder, feed, disk, rate and the next market open |
| `status` | what a database holds: snapshot count, time span, labelling progress per scan setting |
| `precision` | confirmed precision from labelled incidents, with a confidence interval |

## How it works

**Parity (European).** For a call C and put P at strike K: `C - P = e^(-rT) (F - K)`,
where F is the forward price. Dividends are absorbed into F, so spot and dividend
yield are never needed. Each strike gives an interval for F from tradable prices, not
mids:

```
low  = K + e^(rT) (C_bid - P_ask)  <=  F  <=  K + e^(rT) (C_ask - P_bid) = high
```

If one strike's `low` is above another's `high`, no single F fits and the pair is
flagged, with the locked-in profit `e^(-rT) (low_i - high_j)` in index points. Wide
spreads widen the intervals, so spread noise makes a flag harder, not easier.
The risk-free rate comes from FRED (3-month Treasury, DGS3MO) at run time.

**Vertical bounds (American).** Early exercise breaks parity, so single-name options
get inequalities that hold for any American option: calls `C(K1) >= C(K2)` and
`C(K1) - C(K2) <= K2 - K1`; puts `P(K2) >= P(K1)` and `P(K2) - P(K1) <= K2 - K1`. The
width is not discounted, because early exercise can happen immediately. These bounds
are looser than the European ones, so they catch less. They need no interest rate.

**Incidents, not pairs.** One mispriced option violates against every clean partner strike,
so a single cause can produce dozens of violating pairs. Pairs sharing a strike are folded
into one incident (connected components over strikes), with the likely culprit strike named.
Incidents are the unit that gets labelled and counted, because pairs from one cause are not
independent evidence. Separate bad strikes that share a clean partner merge into one
incident, which undercounts: the safe direction for a precision claim.

**Noise handling.** Beyond the interval test: a minimum quoted size, quote-staleness and
call/put sync-gap checks (only when the source gives per-quote timestamps), and a cost
floor of fees + one tick + a rate-uncertainty term. No "max spread" filter, because the
intervals already handle spread. Reasons and provenance are in `DESIGN_DECISIONS.md`.

## Results

Everything below is measured on one real snapshot (Cboe delayed SPX chain, 2026-10-23
22:00 UTC, after the close), default filters and cost floor. Reproduce with
`arbsentinel recall --file <saved chain> --expiry 2026-11-20 --trials 500 --seed 0`.

**Scan.** 0 violations on all 25 SPXW expiries between 7 and 60 days out. That is one calm
snapshot and says nothing about recall or precision.

**Synthetic recall.** A known pricing error is injected into a clean real chain and we
check the detector flags that strike on the right side. Sizes are multiples of each
strike's own call-plus-put spread width. On expiry 2026-11-20 (435 usable strikes, no
baseline violations, 500 injections per size):

| injection size | 0.5x | 1x | 1.5x | 2x and above |
|---|---|---|---|---|
| recall | 16.0% | 98.8% | 100% | 100% |

Across three expiries and two seeds (300 per size) the ranges were 6.0 to 16.3% at 0.5x,
97.3 to 99.0% at 1x, and 100% from 1.5x. This is a measure of the code finding inconsistencies of a known size,
not of how often real market violations occur.

**Minimum detectable error** (smallest upward pricing error that gets flagged; 60 sampled
strikes, calls and puts, same expiry):

| distance of strike from forward | median error (index points) | per contract |
|---|---|---|
| under 1% | 1.44 (range 1.13 to 1.57) | about $144 |
| 1% to 3% | 1.54 (range 1.29 to 3.92) | about $154 |
| 3% or more | 7.46 (range 2.81 to 12.71) | about $746 |

The detector is much less sensitive in the wings, where bid/ask spreads are wide.

**Spot gap (open).** `arbsentinel spotcheck` on the same snapshot: 25 expiries fitted, forwards
within 1.94 points of a smooth curve, implied dividend yield 1.33%, but the fitted spot is
7632.07 against a quoted 7623.68: +8.39 points (+11 bp), about 8x the near-the-money
interval half-width (1.05). Cause unknown. It reproduces under a different method from my
first hand analysis, but it is still one after-hours snapshot, so it is not new evidence
about the cause. To be rerun during market hours.

**First live recording (2026-10-29, not a volatile day).** 115 snapshots, 09:32 to 15:23 ET,
3-minute polls, rate 4.22%, default settings: **0 incidents flagged**. With filters and cost floor
removed there were 4 violating pairs in 1 incident; the largest edge was 0.048 points against a
0.074 cost floor, so nothing came close to a flag. One poll (09:41 ET) came back from Cboe with
every bid and ask equal to 0; it was skipped correctly. The 2026-10-28 FOMC day was not
recorded. This shows the pipeline runs end to end on live data and stays quiet on a calm day.
It says nothing about precision, because there was nothing to label.

**Precision.** Not measured. The plan: `record` snapshots through a real volatile session,
`replay` them, export every flagged incident, label each `real`, `noise` or `unclear` by hand
against the quotes, then `precision` reports confirmed precision over N incidents with a 95%
interval. It prints INCOMPLETE REVIEW until every incident is labelled, and refuses to blend
results from different scan settings.

## Honest limitations

* The tool has been run on one real snapshot, after the close. Zero violations on a calm
  snapshot says nothing about precision, and recall here is synthetic.
* SPXW weeklies only for parity (European, PM-settled). AM-settled SPX is refused.
* Parity refuses expiries more than 120 days out unless you pass `--allow-long-dated`. On the
  one snapshot I checked, the rate that made the forwards consistent was 4.38% at 98 days,
  4.60% at 159 and 4.85% at 342, against the 4.20% 3-month rate we use. Past about 4 months
  that gap is bigger than the cost floor allows for, and the 250 and 342 day expiries produced
  thousands of violating pairs (one incident each) that were rate error, not arbitrage. 120 is a guard rail picked from one
  snapshot, not a measured constant.
* Cboe's public delayed-quotes endpoint is about 15 minutes delayed, unofficial, and its
  terms of use have not been reviewed. It could change without notice.
* That feed has one timestamp per chain, so the quote-staleness and call/put sync-gap
  filters cannot run on it. The scan says how many strikes went unchecked.
* The Alpaca parser (`scan-american`) was written without an API key. Its payload shape is
  an assumption and has never been run against the live API.
* The cost floor uses a fee figure read second-hand from Alpaca's page and a tick size
  from my understanding of SPX rules. Both are flagged in the code to be verified.
* A spot-price version of parity did not match the options within quote noise (about 8
  points, one snapshot). Unexplained. See the design document.
* The American bounds are loose by construction, so they will miss violations that exact
  early-exercise models would catch. Dividends are not modelled.
* The market clock knows 9:30 to 16:15 ET on weekdays, plus the 2026 holidays and the two 2026
  early closes (13:00), copied from Cboe's hours page on 2026-10-24. That page had no 2027
  schedule, so 2027 holidays are not modelled (the recorder's unchanged-content check still
  stops it storing duplicates). The 13:00 early-close time is the page's general figure and
  is not confirmed for SPX specifically.
* Detection only. No trading, no execution.
* Not built, on purpose, until precision is validated: calendar and butterfly constraints,
  a dashboard, cloud deployment.

## License

MIT. See `LICENSE`.
