# ArbSentinel: design decisions and challenges

Living document. Written as the project is built, so it records what actually
happened, including the dead ends and my own mistakes. Last updated 2026-10-24
(session 2: noise filters, American bounds, recall harness, storage and review tooling, incidents, recorder hardening, spotcheck).

## 1. Decisions

### D1. Detection only
No order placement, no broker connection. Execution adds regulatory and broker
complexity and nothing a verifier needs. The claim stays "these quotes are
inconsistent", not "this makes money".

### D2. Spot-free forward form of put-call parity
Textbook parity is `C - P = S - K e^(-rT)`. SPX pays dividends, so this is wrong unless
you also estimate a dividend yield q, and it needs a spot S synchronous with the option
quotes. Instead I solve for the forward at each strike, `F = K + e^(rT)(C - P)`.
Dividends and carry live inside F, and every strike must agree on the same F.
Why it is good: it removes two noisy inputs (S and q), so there are fewer ways for the
checker to be wrong. Same equality, rearranged.
Trade-off: it cannot catch an error shared by the whole chain (a wrong F for every
strike). That needs spot, see C2.

### D3. Tradable sides, never mid
Each strike gives an interval for F: selling the synthetic forward uses call bid and put
ask, buying uses call ask and put bid. A violation is two strikes whose intervals do not
overlap. Why it is good: bid/ask noise is handled by construction. A wide spread makes a
wide interval, which makes a violation harder to claim, with no tuned threshold. Mutation
test: swapping in mids made 11 tests fail.

### D4. Strict inequality against a floor; touching is not a violation
A pair is flagged only if `edge > floor`. Equal endpoints are not flagged.

### D5. Pure core, I/O at the edges
Parsers, pricing logic and scanners are pure functions of their inputs. Only the fetch
functions touch the network, each a few lines. Nearly all logic is tested with no network
and a saved snapshot reproduces a run exactly. Data types are frozen dataclasses.

### D6. Never drop data silently
Unparseable rows are counted. Unusable strikes come back with a reason and are printed.
Contract roots whose settlement I do not model raise an error. Time filters that cannot
run (no timestamps) are reported as unchecked, not silently treated as passed. Network
failures end in a one-line error. A verifier that quietly skips inputs can say "no
violations" for the wrong reason.

### D7. Standard library only for the core
Fewer dependencies, easier to review. One conditional dependency: `tzdata` on Windows (C5).

### D8. Risk-free rate from FRED at run time, keyless CSV
3-month Treasury (DGS3MO), fetched each run. FRED quotes a simple yield, so I convert with
`r = ln(1 + y*0.25)/0.25` (about 3 bp lower). Time to expiry is ACT/365 to 4:00pm New York.
Weakness: a 3-month bill is a proxy, not the OIS/SOFR curve a desk uses. The cost floor
carries an explicit rate-uncertainty term for this (D11).

### D9. Tests assert exact, hand-derived numbers
Example: with every leg half-spread h, shifting one call by d gives edge `d - 4h` exactly,
so tests assert specific edges and assert nothing is flagged inside the spread or exactly
touching. Mutation checks are run on every module (section 3).

### D10. Do not add a filter the math already handles
I did not build a "maximum bid/ask spread" filter. Wide spreads already widen the forward
interval and make a flag harder, so the filter would be a second, tuned threshold doing
the same job badly. What remains are things the intervals cannot see: quoted size,
quote staleness, and call/put timestamp gap. Fewer knobs means fewer numbers I would have
to defend as arbitrary.

### D11. The cost floor, and why each part is there
Floor (index points per contract) = fees + one tick + rate uncertainty.
* **Fees.** Every leg pays a per-contract fee. A parity trade has 4 legs, a vertical has 2.
  Default $0.59 per contract is the SPXW fee Alpaca listed for premiums of $1 or more
  (read second-hand on 2026-10-16; re-verify). Divided by the 100x multiplier: 4 legs is
  0.024 points.
* **Tick.** Options trade in discrete steps; an edge below one step cannot be captured
  reliably. 0.05 is my understanding of the SPX increment under $3. To verify with Cboe.
* **Rate uncertainty.** Our r is a proxy. If r is off by 25 bp, a pair of strikes dK apart
  has its forward gap move by about `0.0025 * T * dK`. This term grows with strike
  distance, so far-apart pairs must clear a bigger floor. Parity only.
Total for a near-the-money pair 28 days out: about 0.074 + 0.0025*0.077*dK points, i.e.
roughly $7 to $10 per contract. Fees are the small part; the tick and the rate term are
doing most of the work. These are my reasoned defaults, not values fitted to data, and I
chose them before looking at any flagged events.

### D12. Time filters run only when timestamps exist
`quote_time` is optional on a quote. Cboe has none, Alpaca has per-quote times. If a time
filter is switched on and a quote lacks a timestamp, the filter does not reject it (no
basis) and the scan reports how many strikes went unchecked. This keeps the code correct
for a better data source later without pretending the current one is verified.

### D13. American options: inequalities, undiscounted, rate-free
For strikes K1 < K2, valid for American options with or without dividends:
calls `C(K1) >= C(K2)` and `C(K1) - C(K2) <= K2 - K1`; puts `P(K2) >= P(K1)` and
`P(K2) - P(K1) <= K2 - K1`. The width is not multiplied by `e^(-rT)`, because an American
holder can exercise right away, so the discounted European bound is unsafe. Cost: the
bounds are looser, so fewer violations are caught. A test pins this: a call spread worth
4.95 on width 5 must not be flagged, though a European discounted bound (4.756 at r=5%,
T=1) would wrongly flag it.

### D14. Fast pair search, proven equal to brute force
Naive pair checking is O(n^2). Intervals are sorted by `high` and a bisect jumps to the
buy sides that could clear even the smallest floor; the exact test then decides. A property
test compares it against brute force on 25 random chains with random floors and rates.

### D15. Store raw snapshots, not just events
Detection logic will change as filters are tuned. If only flagged events were saved, new
logic could not be rerun on the same market data and a precision study could not be
reproduced. Snapshots are stored gzip-compressed. Events carry a config fingerprint (hash
of every setting plus the rate) so two settings never overwrite each other, and replay is
idempotent. Label import is all-or-nothing: one bad row changes nothing.

### D16. Recall is a curve plus a sensitivity table, not one number
Synthetic recall mostly measures how big the injected error is relative to the spread, so
a single headline would depend on my choice of injection size. I report recall by size,
and the smallest detectable error in index points by distance from the forward. Injections
that cannot form a valid quote (a price pushed to zero or below) are resampled and the
discard count is reported, not counted as misses.

### D17. The precision tool refuses to look finished
`precision` prints INCOMPLETE REVIEW until every event is labelled, excludes `unclear`
events from the ratio but reports them, and always shows a Wilson 95% interval, because a
few dozen events leave wide uncertainty. No target number exists anywhere in the code.

### D18. The unit of review is an incident, not a pair
One mispriced option violates against every clean partner, so my own 12-strike test produced
11 violating pairs from one cause. Labelling 11 rows for one cause wastes the reviewer's time,
and counting them would inflate N and treat dependent flags as independent evidence in a
precision interval. Pairs sharing a strike are folded into one incident with union-find; each
incident records its pair count and a likely culprit strike (the one in the most pairs). Two
separate bad strikes that share a clean partner merge, which undercounts incidents: the safe
direction for a precision claim, and stated as a limitation.

### D19. Never blend scan settings
Events are keyed by a fingerprint of every setting that changes what is flagged. If a database
holds events from more than one setting (for example a normal and a `--raw` replay), `precision`
and `events --export` refuse and list the choices, because mixing them would produce a
precision figure that describes no real configuration.

### D20. A recorder that cannot fool itself
Cboe stamps each response with the time it was served, so de-duplicating on time fails: polls
after the close differ only in timestamp and would be stored as new snapshots. The recorder
hashes the market content (quotes and sizes, not the timestamp) and skips polls that did not
change. `--market-hours-only` waits for the open, polls only 9:30 to 16:15 ET, and stops at the
close or on a weekend. A failed poll is counted and survived. Holidays and early closes are modelled for 2026 only (copied from Cboe's hours page,
which lists no 2027); the content hash covers anything the table misses.

### D21. A diagnostic for the open question, kept out of the detector
The spot gap (C2) is investigated by `spotcheck`, a separate module. It may use interval
midpoints because it makes no violation claim; the detector may not. Keeping them apart means
the open question cannot leak noise into the detection logic.

### D22. Make labelling possible before asking for labels
Precision rests on a human judging each incident, and a one-line summary is not enough to
judge. `events --show ID` prints the strikes around the flagged pair with call and put quotes,
sizes, each strike's forward interval, and how far its interval midpoint sits from the
expiry's median. The midpoint column is a reading aid only, never used to flag. It lives in
its own module (`neighborhood.py`) so display code cannot leak into detection. Limitation:
the rate is not stored with an event, so `--show` uses `--rate-percent` or today's FRED rate,
and the screen header says which.

### D23. Make the wrong thing hard: a tenor limit enforced in the domain layer
The review in C16 showed the detector gives confident false flags past about four months. A
README warning does not stop that, so `ScanConfig` refuses a window past 120 days and
`scan_snapshot` refuses an explicit far expiry, both with a message that names the flag that
overrides it (`--allow-long-dated`). The check lives in the domain layer, not the CLI, so
a script or a future caller cannot bypass it by accident. The override is part of the config
fingerprint, so results that allowed long-dated expiries are never mixed with ones that did not.

### D24. The recorder takes its clock, sleep and fetch as arguments
The polling loop used to sit inside the CLI command and was tested by patching globals. It is
now `recorder.record(...)`, with `fetch`, `now`, `sleep`, `say` and `warn` passed in. Tests use
plain fakes and check the summary object it returns. The CLI shrinks to wiring. Behaviour is
unchanged (the old CLI tests pass untouched); what improved is that the logic can be tested
without touching `time` or `cboe` globally.

### D25. Reject bad numbers at the door, in the type
`Quote` raises `ValueError` for NaN or infinite prices and sizes. Both parsers already count a
`ValueError` on a row as an unparsed row, so one validation point protects every source.
Doing it only in `is_two_sided` would not have helped: NaN compares False with everything, so a
NaN size slips past a "size below minimum" check. An unusable spot becomes `None` instead of
failing the whole snapshot, because the detector never uses the spot.

## 2. Challenges and what I did

### C1. The planned data source could not do the job
Alpaca free tier for SPX: SPX contract data sits on the paid OPRA feed, spot SPX is not
offered, and there is no historical option quote endpoint at all (free or paid), which
would have made the precision study impossible. Decision: SPX from Cboe's public delayed
chain, FRED for the rate, Alpaca free only for American single names.

### C2. Spot does not match the option-implied forward (open)
On 2026-10-23 a fit of `F(T) = S0 e^((r-q)T)` across 19 expiries was smooth to within 1.7
points and gave q = 1.39% (plausible). But fitted S0 was 7632.11 against the Cboe spot
7623.68: 8.4 points (11 bp), several times the quote noise. The spot is stamped 16:14:59
ET so simple staleness does not obviously explain it. Cause unknown. Plan: rerun during
market hours; the spot-free form stays primary until then.

### C3. A test fixture that broke the code in a useful way
Early synthetic chains gave deep out-of-the-money calls negative prices. The engine
correctly skipped those strikes, injected violations "vanished", 7 tests failed. The bug
was in the fixture, but the explicit skip reasons (D6) made it findable in minutes.

### C4. FRED hung on a custom User-Agent
The first live call timed out in the sandbox though curl worked. Observed: the endpoint
hung on my custom User-Agent and answered Python's default. I did not try to disguise the
client as a browser to get past the filter. I dropped the header. If FRED blocks it, the
fix is the official API with a key.

### C5. Windows has no time zone database
`zoneinfo` needs IANA data that Windows does not ship, and expiry time is 4:00pm New York,
so a missing database would break every run on the author's own machine. Fixed with a
`tzdata` dependency that installs only on Windows. Tests check both sides of the
2026-11-01 daylight-saving change.

### C6. The feed has no per-quote timestamps
Cboe gives one timestamp per chain. The planned "call and put timestamps within X ms"
filter cannot run on this source (D12). Paid OPRA data would restore it.

### C7. Assumptions verified by hand, not from documentation
That the chain `timestamp` is UTC fetch time and `last_trade_time` is New York wall-clock.
Both matched observations on two dates. Cboe does not document this endpoint.

### C8. I got the recall threshold wrong the first time
I first wrote that detection needs a shift above W_this + W_partner. The tests failed and
showed the right condition is the average, (W_this + W_partner)/2, so with similar spreads
the step is at 1x width, not 2x. I also first excluded every strike involved in any
baseline violation, partners included, which let one bad strike disqualify the whole
chain. Now only strikes that actually appear in a baseline violation are excluded.

### C9. The real recall curve is not a step
The synthetic chain gives a clean step at 1x. On the real chain recall is 16% at 0.5x
and 98.8% at 1x. Reason: real intervals differ in width and sit at different distances
from the consensus band, so a strike whose interval already pokes near the band edge is
caught by a small error. This is why I added the per-strike minimum detectable error
instead of relying on the multiple-of-spread view.

### C10. The wings are close to blind
3% or more from the forward, the median smallest detectable error is about 7.5 index points
(about $750 per contract) against about 1.4 points near the money. Wing quotes are wide, so
their intervals are wide. That is the correct behaviour of the method, but it means this
detector says little about the wings. Stated in the README.

### C11. Mutation testing found weak tests
Of 11 deliberate bugs in the new modules, 8 were caught at once. Three survived: one
equivalent (widening the search cutoff changes speed, not results), two real gaps (the
self-pair guard was never exercised because my test used a valid interval; the
all-or-nothing label import was not checked for the unknown-id case). Both gaps now have
tests and the mutants are caught.

### C12. A protected path, and an unverified parser
Remote tools cannot write `.github/`, so the CI workflow had to be placed by hand. The
Alpaca parser was written with no API key, against a payload shape taken from docs and
memory; it is tested only against my own fixture and is labelled unverified in the code,
README and CLI output.

### C13. Real data found a bug the synthetic tests could not
The first `spotcheck` run on the saved chain crashed: the file still lists the weekly that
expired at 4pm that day, and the code asked for the time to expiry of a contract that no longer
exists. The synthetic chains never contained an expired contract. Fixed by skipping expired
expiries, with a regression test built from the real situation.

### C14. A floating-point equality check
`fit_log_linear` rejected identical expiry times with `== 0`, but the mean of three identical
floats can differ from them in the last bit (`sum([0.1]*3)/3 != 0.1`), so the spread was
about 1e-34, not zero, and the guard never fired. A test caught it. Now the check is a
tolerance on the range of times.

### C15. The spot gap survived a second method
Refitting with a different method (25 expiries, median of near-the-money interval midpoints
instead of 19 expiries and raw medians) gave +8.39 points against the first analysis's +8.43.
That rules out a fitting artifact. It does not explain the gap, and it is still one
after-hours snapshot.

### C16. A debug pass found that long-dated flags were rate error
Running `scan` over a wide window (`--max-days 400`) on the saved chain gave 575 and 4,461
"violations" on the two longest expiries (250 and 342 days) and an inconsistent forward band
from about 126 days out. The default 7 to 60 day window had hidden it. I suspected the 3-month
rate and tested that by solving, per expiry, for the rate that makes the implied forwards flat
across strikes (flat slope of forward against strike, strikes within 15% of the forward):

| expiry | days out | rate that flattens the forwards (continuous) |
|---|---|---|
| 2026-12-31 | 69 | 4.27% |
| 2027-01-29 | 98 | 4.38% |
| 2027-03-31 | 159 | 4.60% |
| 2027-06-30 | 250 | 4.73% |
| 2027-09-30 | 342 | 4.85% |

The scan used 4.20% (continuous, from the 3-month yield). The shortfall grows with tenor and
passes the 25 bp the cost floor allows for around 4 months. The flagged pairs were far-wing
pairs (for example K=9285 against K=4800) where a small rate error multiplies by a wide strike gap. The
caveats: this is one snapshot, after the close, and the "flattening rate" is my own calculation
on quote midpoints, so I treat it as strong evidence for the cause, not a proof. It is also not
the same as a Treasury rate: FRED's 1-year yield on 2026-10-22 was 4.41% (bond-equivalent), well
below 4.85%, so tenor-matching Treasuries alone would not have fixed it. D23 is the response.

### C17. Fuzzing found three bugs hand-written tests missed
Feeding 3,000 randomly corrupted chains (nulls, strings, NaN, infinity, negatives, missing
fields) to the parser and detectors found: a bad `current_price` raised a raw `ValueError`,
which the recorder does not catch, so one malformed response would have ended a day-long
recording; infinite quotes passed validation and produced an infinite "violation"; and
`spot_check` divided by zero on a spot of 0. All fixed (D25) with regression tests. The fuzz
script is throwaway and not part of the test suite, because random-input tests that can fail
intermittently are worse than none; each bug has a fixed, deterministic test instead.

## 3. Testing record
255 test cases (parametrized cases counted; not a quality claim by itself). Mutation checks
run so far: mids instead of bid/ask, wrong discount direction, `>=` instead of `>`, dropped
width term in the call slope bound, wrong leg price in the monotone bound, flipped put
slope sign, size boundary `<` vs `<=`, flipped rate-term sign, flipped expected side,
wrong z in the interval, duplicate events allowed, non-atomic label import, removed
self-pair guard. A second round on the newer code: incidents never merged, non-transitive
grouping, culprit tie-break, market open and close boundaries, weekend off-by-one, fingerprint
including the fetch time, silently blending configs, recorder never skipping unchanged content,
spotcheck window bound, gap sign and implied-yield sign. All 12 were caught. A third round on the recorder
and tenor guard (unchanged counted as stored, sleeping after the last poll, failures not counted,
waiting consuming a poll, closed days not stopping, guard disabled, off-by-one at the limit,
explicit expiry unchecked) was caught the same way. Everything is
caught except the one equivalent mutant noted in C11.

## 4. Not done yet (so nothing here is claimed)
Precision on a real volatile window (needs `record` through a live session and hand
labelling); any precision or incident-count figure; live verification of the Alpaca parser;
rerun of `spotcheck` in market hours; 2027 holidays in the market clock (only 2026 is published on Cboe's page); Cboe terms of use; verification of the fee
and tick defaults; calendar and butterfly constraints (deliberately deferred until
precision is validated); cloud deployment (Phase 2, gated on validation).

## 5. Interview talking points (to be tested by quiz)
European vs American: equality vs inequality, and why the American width is undiscounted.
Why the forward form avoids spot and dividends. Why bid/ask beats mid and why intervals
overlapping is the right test. Why no max-spread filter. What each part of the cost floor
is for. Why recall is a curve and why it is not precision. What the 8-point spot gap could
and could not be. Why the wings are blind. Why incidents, not pairs, are the unit of precision.
