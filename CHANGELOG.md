# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[semantic versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Breaking

Each of these changes an exit status, an output format or what an input is
allowed to be. The migration is in the same bullet.

- **Funnel plans use whole deals.** JSON `deals_needed` is now
  `ceil(target / ACV)` (it was the fraction, 88.9 for $4M at $45k; now 89),
  and every `required_volume`, `spend` and `cac` follows from it, so each is
  up to one deal's worth higher. The fraction is in `deals_needed_exact`; to
  reproduce an old figure, multiply it by `deals_needed_exact / deals_needed`.
- **Rubric tiers are validated.** A rubric whose lowest tier starts above 0,
  an empty `tiers` array, a tier without a numeric `min` from 0 to 1 or
  without a `label`, two tiers with the same `min` or label, and a tier
  labelled `OUT` or `UNKNOWN` are now rubric errors (exit 2) in
  `gtmkit scoring` and `gtmkit qualify`. To migrate, add a tier for scores
  below your lowest one, for example `{"min": 0, "label": "Not a fit"}`.
- **A boolean criterion no longer scores an unrecognized value as false.**
  Values other than `true`/`yes`/`y`/`1`/`t` and `false`/`no`/`n`/`0`/`f` are
  now unreadable: excluded from fit and coverage and listed. To keep a value
  such as `absent` scoring as false, change it to `false` in the records, or
  model the field as a categorical criterion with that value in its `map`.
- **Sizing specs with unrecognized keys are refused** (exit 2). The spec may
  hold `name`, `currency`, `bottom_up`, `top_down`, `sam_share` and
  `som_share`; `bottom_up` may hold `units`, `attach_rate` and
  `annual_price`; `top_down` may hold `market_total` and `share`. To migrate,
  rename a misspelled key to the one the error suggests, or remove a key the
  tool never read.
- **Value-case ramps are validated.** A ramp entry above 1, or more entries
  than `horizon_years`, is now a spec error (exit 2). To migrate, move growth
  beyond the run rate into the driver's formula or inputs (with a source),
  and drop ramp entries past the horizon.
- **More vague sources are refused** (exit 2): any source that starts with
  `industry standard`, `industry average`, `industry benchmark`, `industry
  research`, `research shows`, `studies show`, `data shows`, `best
  practice(s)`, `common practice(s)`, `widely known` or `generally accepted`,
  and an analyst-firm name with only a year. To migrate, name the artifact
  (report, table, page, date) the number comes from.
- **Other input that used to be accepted is now an input error** (exit 2),
  each with a message naming the fix: a non-finite amount or rate on the
  command line (`--target nan`) or as a deal `amount`; the same funnel stage
  name twice; `--cost-stage` without `--cost-per-unit` or `--cpm`; a rubric
  band edge that is not a number; a disqualifier without a `value`, with a
  non-numeric `value` for `<`, `<=`, `>` or `>=`, or with a `value` that is
  not an array for `in` or `not in`.
- **New exit statuses** where a traceback used to end the run: 130 for
  Ctrl-C, 141 when the reader of a pipe stops early, 70 for a bug in gtmkit,
  1 for a closed standard output, and 2 for input nested too deeply to
  process. A script that treated any non-zero
  status as failure needs no change; one that matched exit 1 for these cases
  should match the new numbers.

### Added

- `gtmkit funnel --out FILE`, as every other analysis has. The 0.4.0 note
  that `--out` behaves the same "in every analysis" was not true of the
  funnel until now.
- The exit statuses above, the same from `gtmkit`, `python3 -m gtmkit` and
  `python3 -m gtmkit.<analysis>`. A bug is reported in one line with the
  issue tracker's address; `GTMKIT_DEBUG=1` shows the traceback instead.
- Every option of every analysis has help text (fourteen had none, among
  them the funnel's `--target-revenue`, `--audience-ceiling` and
  `--currency`), and every analysis's `--help` ends with its exit statuses.
- `gtmkit value-case` runs `valuecase`, and `gtmkit init valuecase` and
  `gtmkit init qualify` print the `value-case` and `deal` starters, so each
  name works in the other place. `gtmkit help <analysis>` shows that
  analysis's help, and `gtmkit <analysis> --version` prints the version.
- `-` reads an input from standard input in every analysis (the value-case
  spec, `sizing --spec`, `scoring --records` or `--rubric`, `pricing
  --responses`, the deal spec, the pipeline records or `--stages`), so an
  agent can pipe what it built instead of writing a file. Records on standard
  input are read as JSON when they start with `[` or `{`, as CSV otherwise;
  two inputs cannot both be `-`.
- `gtmkit sizing market.json`, `gtmkit pricing survey.csv` and
  `gtmkit scoring accounts.csv --rubric rubric.json` take their input file
  as an argument, as `valuecase`, `qualify` and `pipeline` always have, so
  every analysis that reads a file names it the same way. `--spec`,
  `--responses` and `--records` still work; giving the input both ways is a
  usage error (exit 2). The `gtmkit` listing, the README and the skills show
  the argument form.
- `gtmkit.numbers`, the one strict reader for numbers in CSV and JSON inputs
  and on the command line (see Fixed).
- New JSON fields, all additive: `summary.payback_relapse`,
  `summary.discounted_payback_relapse` and `floor_case.payback_relapse`
  (value case); `plateaus` and `plateau_notes` (pricing);
  `reconciliation.supported_range`, `bottom_up.attach_rate_given` and
  `bottom_up.notes` (sizing); `currency`, `deals_needed_exact` and
  `at_close_volume` (funnel); `columns_not_found`, and per record
  `unreadable` and a numeric criterion's matched `band` (scoring).
  `finance.payback_relapse(cash_flows, rate=None)` is public.

### Changed

- A pricing row rejected for a price it cannot read says why:
  `non-numeric price (too_cheap: 'n/a' is not a number)` where it said
  `non-numeric price`.
- Amounts and rates on the command line are read like file values, so
  `4,000,000` and `$45,000` are accepted.
- **One definition of ROI.** `finance.roi()` took only net cash flows and
  inferred the totals from each period's sign, while `finance.summarize()`
  (and so a value case's JSON `summary.roi`) divided the gross benefit and
  cost totals, so a year with 200 of benefit and 190 of cost gave an ROI of
  110% from one and 38% from the other. `roi()` now also takes
  `benefit_flows` and `cost_flows`, `summarize()["roi"]` is that function,
  and its docstring says how inferred totals understate both sides. Results
  are unchanged for every input either accepted before, except that a total
  cost below zero (credits larger than the costs) now has no ROI instead of
  dividing by a negative number.
- 583 tests, up from 504, including a subprocess test of each stream
  failure and `tests/test_hostile.py` for every input that used to end in a
  traceback.

### Fixed

- **Payback for a phased investment.** Payback was the first time the running
  total climbed out of a deficit, even when a later outlay pushed it back
  below zero. A $50k pilot with $200k a year of benefit and a $750k rollout in
  year 2 printed a discounted payback of "3 mo" beside an NPV of -$35.9k.
  Payback is now the recovery that lasts: that case reports "never within the
  modeled horizon", the same case with a $600k rollout reports 3 yr 4 mo
  (was 3 mo), and the brief and the HTML report say when the case first broke
  even and when it fell back below zero. The 0.3.0 note that an investment
  that never recovers reports no payback now holds for these shapes too. Cash
  flows with one recovery, including the Northwind example, are unchanged.
- **A score below every tier got the lowest tier's label.** In a rubric with
  tiers at 0.75 and 0.55, a 32% fit was labelled "Tier 2", and `qualify` with
  a one-tier MEDDPICC rubric called a 33% floor COMMIT. Such a rubric is now
  refused with a message naming the tier to add (see Breaking).
- **European number formats were misread.** `pricing` stripped commas, so a
  survey answer of `19,50` was read as 1950; the row passed validation and
  moved the optimal price by 18% in a 70-row survey. `pipeline` stripped
  separators, so `€5.000,00` became 5 and `12.500` became 12.50, both kept in
  the totals. `scoring` read `1,50` as 150. A decimal comma, a point that
  could group thousands, and a percent sign are now refused with the reason:
  pricing and pipeline list the row, and scoring lists the value as
  unreadable. `pricing` also accepts the `£`, `€` and `¥` symbols and the
  `--currency` code, where it rejected `£35` as non-numeric.
- **Sizing used a misspelled key's absence as a 100% attach rate.** A
  `bottom_up` with `attach` instead of `attach_rate` printed a TAM 3.3x too
  large while the assumption ledger listed the 0.3 the author typed. Unknown
  keys in the spec, `bottom_up` and `top_down` are now refused with the key
  they most resemble. An `attach_rate` left out on purpose is still allowed,
  and the method line and a note say every unit was assumed to buy.
- **GBP and EUR analyses printed dollar signs.** `sizing`'s "How it was
  built" column (`x $4.7k annual price`, `$610M published market`) and the
  funnel's CAC sentence ignored the currency. Both use it now, and a test runs
  every analysis in a currency other than USD and fails on any `$`.
- **The funnel table could not be multiplied out with `--win-rate`.** The
  last stage's volume times its rate was not the deals needed, because the
  win rate was applied out of sight. The table now has an `at close` row
  converting at the win rate.
- **The funnel rounded deals down, or to zero.** A $100 target at a $45k ACV
  said "0 deals must close", and $210k at $9k said 23, which lands $207k.
  The plan now needs whole deals, rounded up (1 and 24), says how many the
  ACV implies exactly ("23.3 at this ACV"), and shows every volume rounded up.
- **Scoring parse traps.** A `NaN` headcount failed every band comparison and
  scored the top band; `#N/A` in a boolean column was scored as false and
  counted toward coverage; `3%` was silently treated as missing. `NaN`,
  `#N/A`, `n.a.`, `TBD` and `--` now count as missing. A boolean accepts
  `false`, `no`, `n`, `0` and `f` as false, and a present value that cannot
  be read (`3%`, `maybe`) is left out of fit and coverage and listed under
  "Values that could not be read" with the reason, instead of being scored
  as false or called missing.
- **Scoring matched CSV headers to criterion ids exactly.** A file with
  `Employees` and `Churn` columns had every value ignored and every record
  called unresearched. Headers now match ids ignoring case, with spaces and
  hyphens read as underscores, as `pipeline` already did. A criterion that no
  column matches is named above the results, and a file without the
  `--name-field` column is labelled by its first column, with a note, instead
  of "(unnamed)" on every row.
- **Non-finite numbers were accepted and printed.** `pipeline --target nan`
  printed `£nan — £0 closed, £nan to go` and exited 0, `--target inf` printed
  `£infB`, and a deal `amount` of `NaN` or `Infinity` printed `$nan` or
  `$infB`. These are now input errors, and `fmt_currency` raises on a
  non-finite amount, so one can never be printed again.
- **Tracebacks on hostile input.** Each of these now prints one line naming
  the problem and exits 2: a formula that fails only at a range bound (the
  square root of a negative, a power too large for a float, `floor` of
  infinity, a complex result compared with a number), a formula longer than
  2,000 characters or nested more than 100 levels, a NUL in a formula, an
  input value, range bound, ramp or cost entry of 400 digits, JSON nested
  100,000 levels deep (in every analysis), a rubric band edge that is text, a
  criterion that is not an object, a disqualifier without a `value` or with
  one its operator cannot compare against (a text threshold for `<` used to
  never match, and a text value for `in` was searched letter by letter), a
  rubric `scale` or weight too large to represent, and JSON records that are
  not objects (`scoring` and `pipeline`). A pipeline amount of `1e200`, which
  overflowed the forecast's variance, is excluded as too large.
- **Pipes, Ctrl-C and non-UTF-8 output ended in tracebacks.** A large output
  piped into `head` ended in `BrokenPipeError`, Ctrl-C in
  `KeyboardInterrupt`, a closed standard output in `AttributeError`, and
  `PYTHONIOENCODING=ascii` (or a non-UTF-8 locale) in `UnicodeEncodeError`
  on the first dash. Each now has its exit status (see Breaking); redirected
  output is always written as UTF-8, and a terminal that cannot show a
  character shows `?`.
- **JSON saved with a UTF-8 byte-order mark was refused everywhere.**
  Notepad's "UTF-8 with BOM" and PowerShell 5's `Out-File -Encoding utf8`
  write one, and every analysis said `Unexpected UTF-8 BOM`. Every input is
  now read as UTF-8 with or without the mark, and a test runs a marked copy
  of each shipped example and compares the output.
- **Ramp values above 1 and ramps longer than the horizon were accepted.** A
  ramp of `[5, 5, 5, 5]` turned a $200k driver into $1M a year with no
  warning, and entries past the horizon were dropped silently.
- **Van Westendorp was quadratic.** 3,000 responses took 8.5 seconds and
  10,000 about a minute and a half, because every response was counted at
  every grid price. Each column is now sorted once and counted by bisection;
  on the same machine 3,000 responses take 0.05 seconds and 20,000 about
  0.25, with the same points.
- **Value-case sensitivity was quadratic.** Every ranged input re-evaluated
  every driver, and every evaluation parsed its formula again, so a case
  with 300 drivers took 5 seconds, 1,000 about a minute and 3,000 over six
  minutes. An override now re-evaluates only the drivers that read the
  overridden input, each formula is parsed once, and the tornado is computed
  once for the brief, the floor case and the advice: 3,000 drivers take
  about a second on Python 3.9 and 0.7 seconds on 3.12 on the same machine.
  Each year's benefit total is now exactly rounded (`math.fsum`), as the
  cost and summary totals already were, which is what makes recomputing one
  driver exact; in a case with many drivers a total in the JSON can differ
  from 0.4.2 in its last digits. The shipped example's brief, JSON and HTML
  report are unchanged byte for byte.
- **A Van Westendorp plateau was reported as one price.** When every "too
  cheap" answer was at most £40 and every "too expensive" answer at least
  £47, nobody rejected any price between them, but the report said "Optimal
  price point | £40"; one more response moved it to £47. A point whose curves
  run level and equal across a stretch of prices is now shown as that range
  (`£40–£47`) in the table and the interpretation, with a note. The JSON
  `points` values are unchanged: each is the low end of its range.
- **Sizing advised a range narrower than its inputs support.** When the two
  methods agreed, the verdict said to report the span between their central
  estimates: £42.7M to £44.1M, a 3% band, when each method's own ranges
  spanned 3x. It now recommends the overlap of the two stated ranges (for the
  shipped example $147M to $648M, where it said $302.6M to $374M), names both
  central estimates, and says when the ranges do not overlap.
- **Two documentation claims the code did not meet.** The rubric reference
  said `--format json` names the band each numeric value matched; the detail
  now carries `band`. The CI workflow said the oldest and newest Pythons run
  on macOS and Windows; only 3.12 does, and the comment now says so.
- **The vague-source check matched whole sources only.** `industry standard`
  was refused but `Industry standard benchmarks say 18%` and `Gartner, 2025`
  passed `--check`. A source that starts with a claim is now refused whatever
  follows, and a bare analyst-firm name is refused with a year too; a
  citation that merely begins with such a word (`Gartner Market Guide ...,
  figure 4`, `Internal data warehouse export ...`) still passes. The spec
  reference lists both kinds.
- A SOM computed without a SAM was labelled "% of SAM". It now says "% of
  TAM (no SAM given)".
- Pipeline notes about one deal, row or value are singular: "1 deal worth
  £22.5k closes after the period end and is left out", where they said
  "close ... and are".
- A pricing sample with no variation (every answer the same price, or every
  respondent giving the same four answers) was diagnosed as "two distinct
  segments". The interpretation now says what it is and what to check.
- `python3 -m gtmkit.report`, `.finance`, `.expr`, `.evidence`, `.fmt` and
  `.numbers` exited 0 without a word. Each now says it is a library module
  and how to list the analyses, and exits 2.
- SECURITY.md states the formula limits (exponent 64, 2,000 characters, 100
  levels of nesting), and a test keeps them equal to the code's.

## [0.4.2] — 2026-11-29

- An input saved as UTF-16 without a byte-order mark decodes as UTF-8 with a
  NUL beside every character, so it was never rejected. On Python 3.9 the CSV
  inputs (`pricing --responses`, `scoring --records`, the `pipeline` records)
  ended in a traceback, and on 3.11 and later they misread the file. Every
  analysis now reports such a file as not UTF-8 text in one line and exits 2,
  and so it does for a CSV file the `csv` module cannot parse.
- SECURITY.md said formulas may call six functions. There are seven (`abs`,
  `ceil`, `floor`, `max`, `min`, `round`, `sqrt`); the policy names them all,
  and a test keeps it in step with `gtmkit/expr.py`.

## [0.4.1] — 2026-11-24

- A funnel with zero reachable audience reports the positive target as unreachable
  and exits 1. Invalid costs, ceilings, or conversion rates produce an input
  error. A zero unit cost keeps its cost stage and reports zero spend and CAC.
- **JSON and Python API correction.** Without a supplied audience ceiling,
  `feasible` is now `null` (Python `None`), previously `true`. For a
  pass/fail gate, supply an audience ceiling and test for an explicit `true`.
  The CLI still exits 0 for a valid unverified plan. Library results now include
  the ceiling used in the calculation so their Markdown renders the same verdict.

## [0.4.0] — 2026-11-24

The engine installs with pip behind one `gtmkit` command, and a value case
renders as an HTML report to share.

### Install

- `pip install git+https://github.com/erickdronski/gtm-skills` installs the
  `gtmkit` package and command, with no dependencies. It is not published on
  PyPI. The skills stay in the repository: use the Claude Code plugin or a
  clone for them.
- `gtmkit` lists every analysis with an example, and `gtmkit <analysis>`
  passes its arguments unchanged to the module, so it takes exactly what
  `python3 -m gtmkit.<analysis>` takes. `python3 -m gtmkit` is the same front
  door without installing, and names itself that way in its listing, its
  errors and the command `init` says to run next.
- `gtmkit init value-case|deal|sizing` prints a starter spec, or writes it with
  `--out` and will not overwrite an existing file without `--force`. Each
  starter is a byte-for-byte copy of the shipped example; a test fails if one
  drifts.
- The MEDDPICC rubric `gtmkit qualify` reads ships inside the package as well,
  so the command each starter names next runs after a pip install. A clone or
  the plugin still reads the skill's own copy; a test keeps the two identical.

### Engine

- IRR handles long monthly cash flows and small or large amounts. The HTML
  and Markdown reports flag multiple sign changes in the cash flows, where
  several rates can be valid for the same investment.
- `gtmkit valuecase --format html` writes one self-contained HTML file: the
  headline and margin of safety, the evidence grade, a tornado of every ranged
  input, the cash flow, value drivers, where the value comes from, the floor
  case, the full assumption ledger, the cost lines, and the spec's `meta`
  fields. No JavaScript and no external fonts, images or stylesheets; light and
  dark themes, a print stylesheet, and a phone layout down to 320px. Figures
  come from the same code as the markdown brief, every number a chart shows is
  also written out, every spec string is escaped, and identical input gives
  identical bytes.
- `--out` that cannot be written prints one line and exits 1 in every
  analysis, instead of a traceback.
- An input file that is not UTF-8 (PowerShell 5's `>` writes UTF-16), or is a
  directory, prints one line and exits 2 in every analysis, instead of a
  traceback.
- `gtmkit valuecase --check` builds the whole model, so a range bound that
  breaks a formula (a denominator whose low bound is 0) is a spec error before
  any output is written. An unreadable or non-UTF-8 spec file and a `meta` that
  is not an object are spec errors too.
- The markdown brief says how many attribution and sensitivity rows it leaves
  out after the first twelve.
- The markdown brief's footer no longer says that no number in it was written
  by hand: its ledger prints the spec's own inputs. It now makes the same
  claim as the HTML report's footer, that the computed figures come from the
  library and the inputs, sources and other text from the spec, with numbers
  rounded for display.
- The margin of safety never rounds up to 100%, which would say benefits
  could fall to nothing: a case that breaks even 99.5% below plan says 99.5%.
- A floor NPV of exactly zero is no longer called negative: the verdict now
  says the case does not clear zero at the floor. A case with no cost says it
  breaks even with no benefits at all, not that it clears zero.
- A value case's markdown, HTML and JSON are the same on every supported
  Python. Its totals are now exactly rounded (`math.fsum`): Python 3.12's
  `sum()` adds floats differently from 3.9-3.11, so a total on a rounding
  boundary could print as $619.4k on one and $619.5k on the other.

### Skills

- `value-case` shows the `--format html` command, and the spec reference says
  where `meta` appears in the report.

### Tooling

- The skill linter checks `gtmkit <analysis>` commands as well as
  `python3 -m gtmkit.<module>` ones.
- The README's quoted brief is checked line by line against the example's
  output, and its report screenshot for size.
- A source distribution built from the repository carries the engine only, as
  the wheel does: `MANIFEST.in` keeps out the tests, which cannot run without
  the rest of the repository.
- 492 tests, up from 346. CI also builds the wheel, installs it, and runs the
  installed `gtmkit` command, every starter with the command it names, and the
  HTML report outside the repository.

## [0.3.0] — 2026-11-20

- Value cases support shared inputs with one evidence record and explicit
  references across drivers. Sensitivity ranges, scenario overrides, and the
  floor case move every reference together. Inline inputs retain their
  existing driver-local behavior.
- The Northwind example now uses one ticket-deflection assumption for both
  affected benefit streams. Its NPV swing is $311.6k across the 10–24% range.
  The base NPV remains $105.2k.
- Simple and discounted payback now measure the first recovery from a
  cumulative deficit even when the outlay occurs after kickoff. An investment
  that never recovers reports no payback within the modeled horizon.
- Includes earlier fixes on the default branch for sensitivity decision flips,
  finite financial inputs, and installation of the complete skill pack.

## [0.2.0] — 2026-10-06

Deal qualification and pipeline math move from the model into the engine.

### Engine

- `gtmkit.qualify` — MEDDPICC for one deal, with each element's provenance
  (confirmed, stated, assumed, unknown) kept apart from its score: believed
  tier beside a floor case, evidence mix by weight, stage-aware failure
  patterns, and the next element to confirm
- `gtmkit.pipeline` — coverage against target next to the coverage the stage
  probabilities require, weighted forecast with range and standard deviation,
  commit / best case / pipeline view, past-due, pushed, and stale flags, and
  concentration; every stage probability goes through the assumption ledger
- `gtmkit.evidence.MIN_SOURCE_CHARS` is public, so the deal ledger holds a
  confirmed source to the same floor

### Skills

- `deal-qualification` — scores deals on `gtmkit.qualify` and reviews
  pipelines on `gtmkit.pipeline`; new `references/deal-spec.md` and
  `references/pipeline-format.md`
- `exec-comms` — pipeline and forecast slides computed by the engine
- `campaign-plan` — subtracts what open pipeline is expected to close before
  working the funnel backwards
- The MEDDPICC rubric gains stages, a `confirm_by` stage and an `action` per
  element, and `paper_lead_days`; `gtmkit.scoring` ignores them

### Examples

- `examples/deal/kestrel-expansion.json` — one deal with its evidence recorded
- `examples/pipeline/pipeline.csv` is now a full 18-deal export that still
  carries MEDDPICC levels, with a sourced `examples/pipeline/stages.json`

### Tooling

- The skill linter checks every flag on every `python3 -m gtmkit.<module>`
  command in SKILL.md and references/, not only that the module exists
- 326 tests, up from 205; CI runs both new examples

## [0.1.0] — 2026-08-13

Initial release.

### Skills

- `value-case` — business cases with sensitivity, floor case, and evidence grade
- `icp-scoring` — ICP definition and account scoring with coverage reporting
- `campaign-plan` — inverse funnel math from target to required spend
- `market-sizing` — TAM/SAM/SOM with bottom-up and top-down reconciliation
- `pricing-strategy` — value metric, packaging, Van Westendorp analysis
- `positioning` — positioning and messaging hierarchy
- `competitive-brief` — battlecards with honest weaknesses and trap questions
- `deal-qualification` — MEDDPICC scoring separating confirmed from assumed
- `exec-comms` — board updates, QBRs, escalations, decision memos

### Engine

- `gtmkit.finance` — NPV, IRR, payback, break-even, summary metrics
- `gtmkit.evidence` — the assumption ledger and evidence grading
- `gtmkit.expr` — whitelist-based safe formula evaluation
- `gtmkit.valuecase` — business case model with proportional-sensitivity attribution
- `gtmkit.funnel` — inverse funnel planning with audience ceiling checks
- `gtmkit.sizing` — bottom-up and top-down sizing with reconciliation
- `gtmkit.pricing` — Van Westendorp with per-respondent monotonicity validation
- `gtmkit.scoring` — weighted rubric scoring with coverage gating
- `gtmkit.fmt` — executive-readable number and table formatting

### Tooling

- 188 tests, standard library only
- `tools/validate_skills.py` — frontmatter, trigger quality, dead links, budgets
- CI across Python 3.9–3.13, plus a job that runs every shipped example
