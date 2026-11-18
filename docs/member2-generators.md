# Member 2 artifact generators

Two additional SQLite profiles extend the generator beyond Chrome URLs and visits.
Both are dependency-free (no Faker), draw every value from the stage seed and a
fixed UTC anchor (2026-01-01), and verify the written database against the
pre-insertion ground truth before the case is accepted. Same seed, same bytes.

| Plugin | File | Tables | One record per | Options |
|---|---|---|---|---|
| `sqlite-chrome-downloads` | `History` | `downloads`, `downloads_url_chains`, `downloads_slices` | `downloads` row | `records` (default 200), `username` |
| `sqlite-android-sms` | `mmssms.db` | `sms`, `threads`, `canonical_addresses`, `android_metadata` | `sms` row | `records` (default 200), `contacts` (1-100), `service_senders` |

## What the data contains

**Chrome downloads.** About 82% complete, 9% cancelled (`state` 2, reason 40, no
current path) and 9% interrupted (`state` 4, network reason 20-22, `.crdownload`
current path). About a third arrive through a two-step redirect chain; `url` is
the final chain entry and `original_url` the first. Repeated names are uniquified
as Chrome does (`report (1).pdf`). Completed executables are marked user-validated
(`danger_type` 6). Domains use the reserved `.example` TLD. This is a
downloads-only History file; `urls`/`visits` come from the Chrome history generators.

**Android SMS.** Inbox (type 1) and sent (type 2) messages across numbered threads,
plus three invented service senders (OTP short code, bank, parcel). Phone numbers
use the fictional 555-01xx range. Bodies deliberately include commas, double
quotes, apostrophes and emoji (4-byte UTF-8) to exercise CSV export and encoding.
`date_sent` is null in truth for sent messages (stored as 0, as on Android).

Timestamps in truth are implicit-UTC ISO text. On disk they are Chrome microseconds
since 1601 (downloads) and Unix milliseconds (SMS), always at whole seconds.

## Run them

~~~cmd
python -m synthdfbench generate --config examples/chrome-downloads.toml
python -m synthdfbench experiment --config examples/android-sms.toml --severities 0.1 0.25 0.5
~~~

Or choose **Chrome download history** / **Android SMS messages** under
**Create experiment** in the dashboard.

Score a raw single-table CSV export (e.g. Autopsy's SQLite viewer) with the generic
evaluator. The example options cover the columns present in that one table:

~~~cmd
python -m synthdfbench evaluate cases/CASE-ID --results downloads.csv --evaluator generic-csv --evaluator-options examples/chrome-downloads-csv-options.json
python -m synthdfbench evaluate cases/CASE-ID --results sms.csv --evaluator generic-csv --evaluator-options examples/android-sms-csv-options.json
~~~

The downloads example omits URL fields (they live in `downloads_url_chains`) and
`last_access_time`; the SMS example omits `date_sent`. In a raw export these are
stored as 0 where truth is null. Adjust `column_map` for Autopsy's parsed
"Web Downloads" or "Messages" reports, whose headers differ.

## Mutator compatibility

`member3-database-truncation`, `sqlite-tail-truncate` and `noop` work with both
profiles. `member3-partial-page-overwrite` currently targets only `urls`/`visits`
pages and rejects these databases with a clear error.

## Limits

Values are synthetic and schema-faithful, not captured from real devices. The
SMS conversations are drawn line by line, not as coherent dialogues. MMS,
`downloads_slices` rows and deleted (freelist) records are not generated yet.
Autopsy's Recent Activity and Android modules locate these files by path; place
them at the expected paths in a filesystem image before testing those modules.
