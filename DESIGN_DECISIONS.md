# ArbSentinel: design decisions and challenges

Living document. Written as the project is built, so it records what actually
happened, including the dead ends and my own mistakes. Last updated 2026-10-27
(session 3: preflight check, the plan for the first real recording, and a plain-English guide in section 6).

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

### D26. `preflight`: fail before a run that cannot be repeated
A volatile market day happens once. If the recording dies at 2pm because the disk is full, the
database sits in a synced folder, or the feed is blocked, that day is gone. `arbsentinel preflight`
checks Python version, that the database folder is writable and not cloud-synced, that the Cboe
feed answers and parses, how much disk the planned polls will use (it measures a real snapshot),
that FRED answers, and when the market next opens. Each check is `ok`, `warn` or `fail`; any
`fail` gives a non-zero exit code. A missing FRED rate is only a `warn`, because recording does not
use the rate (replay does). A cloud-synced folder is a `warn`, not a `fail`, because it may work,
but the message says what can go wrong. Every outside dependency is passed in, so the checks are
tested without a network.

### D27. The labelling rubric is fixed before any real event exists
If I write the rules for "real" and "noise" after seeing the flagged events, I will unconsciously
pick rules that make the precision number look good. So the rules are written now, in section 6.4,
before the first recording. They are not tuned later. If we change them, that is reported as a
second labelling pass, not as a replacement.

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
That the chain `timestamp` is UTC and roughly the time Cboe served the response (see C18: it can differ from our fetch time by tens of seconds), and `last_trade_time` is New York wall-clock.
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

### C18. The Cboe timestamp is not exactly our fetch time
On the first real recording (2026-10-29, 3-minute polls), the gaps between stored timestamps
ranged from about 2:36 to 3:47 even though the recorder sleeps a fixed 180 seconds. A gap
shorter than the sleep cannot happen if the stamp were our fetch time, so the stamp is when
Cboe generated or cached the response. My earlier note that it "matched the fetch time" came
from one after-hours call and was too strong. Consequences: snapshot times are accurate to
roughly a minute, not a second. That is negligible for time-to-expiry (a minute against
days), so detection is unaffected, and the content fingerprint, not the timestamp, still
decides whether a poll is new. It does mean we cannot line a snapshot up against an exact
news second, which matters when we read the Fed reaction on a future event day.

### C19. First live recording: zero flags, and one empty chain from the feed
Recorded 2026-10-29, 09:32 to 15:23 ET, 115 snapshots, 3-minute polls. Replay with default
settings (rate 4.22%, config 7e6ddc19a9b1) flagged 0 incidents. Sanity checks that the scan
really ran: 25 expiries per snapshot, median 4,723 strike intervals. Raw mode (no filters, no
floor) found 4 violating pairs in 1 incident, largest edge 0.048 points against a 0.074 floor.
So the floor, not luck, is what kept it quiet, and the closest case was still below it.
One snapshot (09:41 ET) had 0 usable strikes. The raw payload shows bid, ask and sizes all 0.0
on every contract and the spot unchanged from the previous poll, and the next poll had a
different contract count (29,376 then 28,872). So Cboe served an empty, rebuilt chain once;
our parser read it correctly. Lesson: the feed can return an all-zero chain, and the code must
skip it rather than report "no arbitrage". Not a precision result: no incidents means nothing
to label. The FOMC day (2026-10-28) was missed, so the volatile-window test is still open.

## 3. Testing record
286 test cases (parametrized cases counted; not a quality claim by itself). Mutation checks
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
Precision on a real volatile window (the 2026-10-29 session had 0 incidents, see C19; needs `record` through a live session and hand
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

## 6. Plain-English guide, and what we are doing now (session 3, 2026-10-27)

This section is for you to read and be able to explain out loud. No new maths, just the same
ideas said simply, with a small example you can do on paper.

### 6.1 The whole project in one paragraph
Option prices cannot be set completely independently. Prices at different strikes are tied
together by rules. If the prices on screen break a rule, then either the market really is
mispriced or the screen is showing bad data. ArbSentinel checks the rules on a real option chain
and flags breaks. The hard part is not finding breaks, it is telling a real break from a bad
quote. So the project has two halves: a detector, and a way to measure how often its flags are
real. We built the detector and tested it on fake errors we planted. We have NOT yet measured how
often its flags on real data are real. That measurement (precision) is what we do next, and it
needs real data from a busy market day.

### 6.2 The main rule, with numbers you can check by hand
Put-call parity says: for the same strike and expiry, (call price - put price) is fixed by where
the index is going to be at expiry (the forward price, F). Rearranged, every strike lets you work
out F from its call and put. If two strikes imply different F, something is off.

We use real buy and sell prices, not the middle:
- You can sell at the **bid** and buy at the **ask**. The middle (mid) is a price nobody offers you.
- So each strike gives a range for F, not a point:
  low = K + (call bid - put ask), high = K + (call ask - put bid).

Example, with the interest rate set to 0 to keep it simple. Say F is really 7650.
- Strike 7650: call 50/51, put 49/50. low = 7650 + (50 - 50) = 7650. high = 7650 + (51 - 49) = 7652. Range [7650, 7652].
- Strike 7700: call 25/26, put 75/76. low = 7700 + (25 - 76) = 7649. high = 7700 + (26 - 75) = 7651. Range [7649, 7651].
- The ranges overlap ([7650, 7651] is in both), so no rule is broken.

Now suppose the 7700 call is quoted 29/30 instead. low = 7700 + (29 - 76) = 7653, high = 7700 + (30 - 75) = 7655.
Range [7653, 7655] against [7650, 7652]: they do not touch. The gap is 7653 - 7652 = **1 point**.
That 1 point is the profit if you could trade both at those prices. We then ask: is 1 point more
than what trading would cost (fees, one tick, a rate-error allowance)? Only if it beats the
**cost floor** do we flag it. This is why wide spreads cannot cause false flags: a wide spread
makes the ranges wider, and wider ranges overlap more easily.

Why "overlap" and not "mid is different": two ranges that overlap can both be true at the same
time, so there is no proof of anything wrong. Only non-overlapping ranges prove the prices
cannot both be fair.

### 6.3 Why we need real data now, and why today is not a recording day
- **Recall** (what we measured so far) answers: "if I plant an error of known size, do I find it?"
  That tests the code. It says nothing about real flags.
- **Precision** answers: "when it flags something on real data, how often is it really wrong
  prices and not noise?" That needs real flags, reviewed by a person.
- A calm day gives nothing to review (our one saved snapshot gave 0 flags). A busy day, when
  quotes move fast and some go stale, is when both real breaks and noise show up.
- **Tomorrow, Wed Oct 28, is a good candidate.** The Fed's own calendar lists an FOMC meeting on
  Oct 27 to 28, with a 2:00 pm entry and a 2:30 pm press conference on the 28th. (The page does
  not say in words that 2:00 is the statement time, so treat that as likely, not confirmed.)
- **Today the options market is already closed** (it closes at 4:15 pm Eastern; it was 4:25 pm
  when we started). I also could not find a database in your project folder, so I am assuming
  the Monday recording did not happen (tell me if it did and where the file is). Nothing is lost
  except a few days.
- The feed is delayed about 15 minutes and has one timestamp per snapshot. So the reaction to a
  2:00 pm announcement shows up in snapshots from about 2:15 pm. And we cannot check how old each
  individual quote is. That means stale quotes are exactly the noise we expect to see, and we
  cannot filter them automatically. That is a limit of this free data, and it goes in the results.

### 6.4 The plan

**Today (about 15 minutes, on your own PC):**
1. In the project folder run `pip install -e ".[dev]"` then `python -m pytest`. You want 285 passed.
2. Make a plain local folder, for example `D:\arbdata` (or any local folder outside OneDrive). Do NOT keep the database inside OneDrive:
   a file that is written every few minutes inside a synced folder can get locked or create
   conflict copies. This is a real problem, not a theory.
3. Run `python -m arbsentinel preflight --db D:\arbdata\arb.db --polls 140`. You want the last line to say
   "Ready". Send me the output if any line says `[warn]` or `[FAIL]`.
4. Windows: set sleep to "Never" while plugged in, stay plugged in, and pause Windows updates for
   tomorrow. Closing the laptop lid will stop the recording.

**Tomorrow, Wed Oct 28:** start it about 9:00 am Eastern, before the open, then leave it:

    python -m arbsentinel record --db D:\arbdata\arb.db --count 140 --interval 180 --market-hours-only

It waits for 9:30, takes a snapshot every 3 minutes, skips polls where nothing changed, survives
a failed poll, and stops by itself at 4:15 pm. 3-minute polls is about 135 snapshots and about
240 MB. I chose 3 minutes instead of 5 so the Fed reaction gets more snapshots. That is a trade:
more requests to Cboe's free endpoint (whose terms of use we have not read yet).
Run `python -m arbsentinel status --db D:\arbdata\arb.db` any time to see how it is going.

**Thursday Oct 29 (together):**
1. `python -m arbsentinel replay --db D:\arbdata\arb.db` ONCE, with the default settings. Do not tune the
   filters after looking at the results. If we change settings later, that makes a second,
   separate result with its own config id, and we report both honestly.
2. `python -m arbsentinel events --db D:\arbdata\arb.db --export events.csv`
3. For each incident run `python -m arbsentinel events --db D:\arbdata\arb.db --show ID` and label it using
   the rubric below. Put labels in the CSV, then `--import` it.
4. `python -m arbsentinel precision --db D:\arbdata\arb.db`

**Labelling rubric (written before seeing any event, see D27):**
- **noise**: you can point at a concrete bad-quote reason on screen. Examples: a leg with only
  1 or 2 contracts of size while its neighbours have many; a spread several times wider than the
  neighbouring strikes; neighbouring strikes that are themselves crossed or one-sided; a
  last-trade time hours older than the rest while the market has moved.
- **real**: none of those reasons can be found, AND the edge is at least 2 times the cost floor.
  The 2x is a choice I made now, not tuned. "Real" here means "looks like an executable
  inconsistency in delayed data". We cannot trade or check live, so it does not mean proven profit.
- **unclear**: anything else. Unclear incidents are reported next to the number, never hidden.

**What the result can and cannot say (decided in advance):**
- If there are **0 incidents** in about 135 snapshots: that is a valid finding ("0 flags across
  N snapshots on an FOMC day"), but there is no precision number. We say that. We do not invent one.
- If there are **a few** (say under 10): we report real/noise/unclear counts and the wide
  confidence interval. With few events the interval is very wide, and we say so.
- If there are **many**: we label all of them, not a sample, because that is the rule.
- A resume line is written only from the real numbers: N incidents, how many real, the interval,
  and the dates. One session is one session; we do not claim it works on other days.

### 6.5 The rate lesson, in plain words
The debug pass found the rate problem (C16). The simple version: parity needs an
interest rate. We use the 3-month Treasury rate. For expiries far away, the market uses a
different rate, the error multiplies with distance, and the tool flagged thousands of "violations"
that were only rate error. So now it refuses expiries past 120 days. Lesson to say out loud: a
check that is correct on the near month can be badly wrong on the far month, and the way I found
it was by looking at a wider range than the default, not by trusting the default.

### 6.6 Check yourself (answer in your own words before reading the answers)
1. Why do we use bid and ask instead of the mid price?
2. In the example in 6.2, why is the gap 1 point and not 4?
3. Why can a wide bid/ask spread never cause a false flag by itself?
4. What is the difference between recall and precision? Which one have we measured on real data?
5. Why is the American-option rule an inequality and the European one an equality?
6. Why are 11 violating pairs from one bad quote counted as one incident?
7. Why do we refuse expiries more than 120 days out? What would you say if asked "is 120 exact"?
8. Why did we write the labelling rubric before looking at events?
9. The feed is 15 minutes delayed and has one timestamp per snapshot. Name one thing that
   limits, and one thing it does not limit.
10. If tomorrow gives 0 flags, what can you honestly say, and what can you not say?

**Answers (try first):**
1. Bid and ask are the prices you can actually trade at (sell at bid, buy at ask). The mid is a
   price nobody is offering, so edges built on mids can be fake.
2. Because the ranges are compared, not the points: the lower edge of one range (7653) minus the
   upper edge of the other (7652) is 1. That is the part that cannot be explained by the spreads.
3. A wider spread makes each strike's range wider. Wider ranges overlap more, so fewer pairs fail
   the overlap test. The spread works against a flag, not for it.
4. Recall: if I plant an error of a known size, do I find it (tests the code). Precision: of the
   things flagged on real data, how many are really wrong prices (tests the claim). Only recall
   (on planted errors in real chains) has been measured. Precision has not.
5. A European option can only be exercised at expiry, so its price is pinned exactly to the
   forward and the interest rate: an equality. An American option can be exercised early, which
   adds value that depends on the model, so we only get one-way bounds (inequalities) that hold
   no matter what: for example a higher strike call cannot be worth more than a lower strike call.
6. One bad quote disagrees with every clean strike, so it creates many pairs from one cause.
   They are not independent evidence, and counting them separately would inflate N and the
   confidence in the result. We group pairs that share a strike into one incident.
7. Parity needs the right interest rate. We use the 3-month Treasury rate. On the one snapshot I
   checked, the rate that makes the forwards consistent drifts away from it as the expiry gets
   further out, and past about 4 months the gap is larger than the cost floor allows. So long
   expiries produced false flags. 120 days is not exact: it is a guard rail picked from one
   snapshot, between a case that was fine (98 days) and one that was not (159 days).
8. To avoid choosing rules that flatter the result after seeing the data. Rules fixed in advance
   make the precision number mean something.
9. It limits: we cannot check how old each quote is (so stale quotes are noise we can't filter),
   and the data is not live. It does not limit: the maths of the parity test, or the
   hand-labelling, because those only need the quotes in the snapshot.
10. You can say "0 flags in N snapshots on an FOMC day with these settings". You cannot give a
    precision figure, and you cannot say the tool "works" in general, because with zero flags
    there was nothing to be right or wrong about.
