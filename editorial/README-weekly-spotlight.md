# Alpha’s Research Spotlight evidence inbox

The existing Saturday Weekly Reads workflow can add one Spotlight for the actual,
unique completed edition. No case is required: an empty, stale, unreviewed,
held or inadequately sourced inbox skips the Spotlight without deleting history
or manufacturing a company story. No API, live research job or language model
is needed for this publication step. The weekly edition remains separate.

Add only intentionally public editorial evidence to
`weekly_spotlight_candidates.json` (this repository is public). Its schema is
`alpha-spotlight-evidence/1` and the ordered `candidates` array gives editorial
priority. A dossier has three objects:

- `case`: the intended edition’s Saturday (`week`), exact exchange `sym`, `name`,
  `sector`, `title`, `summary`, exactly three `metrics` (each with a `figure`,
  period/scope in `context`, and source `{title,url}`), `evidence`, `counterpoint`
  and a concrete `checkpoint: {text,source:{title,url}}`.
- `primary_sources`: each attested public link as `{title,url,kind,locator}`.
  Accepted kinds: `issuer-filing`, `exchange-disclosure`, `regulator-document`,
  `issuer-statement`, and `industry-primary-data` (the industry publisher’s own
  directly compiled/collected table, not commentary or a reprint). Use the exact accessible page, filing, docket or exhibit
  and source title. Each metric and the checkpoint must point to a listed
  source. Link a dated regulator listing if the expected decision does not
  yet exist; do not invent the future decision or an unsupported date.
- `proof`: `{kind,attested_by,checked_at,content_sha256}`. `owner-approved`
  means the owner actually approved these exact bytes. Do not claim this for
  a partly verified packet. `editorial-verified` and `source-verified` record a
  named independent verification process, not owner approval; they are
  off unless `SPOTLIGHT_ALLOW_INDEPENDENT_VERIFICATION=1` is deliberately
  configured on the publishing repository. Verify each row against the
  actual linked document before attesting. The timestamp is UTC, recent, and
  not in the future. Review both the supporting evidence and counterpoint for
  erroneous scope, causal inference, trading advice or predicted prices.

Compute `content_sha256` using `weekly_spotlight.digest({"case":case,
"primary_sources":primary_sources})` after copy and source review. This protects
against accidental edits between review and publishing; it is not a digital
signature. The trusted boundary is the repository’s review and main-branch
permissions. The validator checks shape, exact digest, declared provenance and
an independent-mode opt-in; it does **not** fetch or authenticate the filings or
the person who typed a reviewer name. Keep independent verification and review
provenance out of generated prose.

The public archive is `docs/weekly_reads.json` → `spotlights`. Each entry keeps
its `week` and never replaces prior editions or older Spotlights. `published_at`
is the UTC time the packet was staged for its joint commit, not a receipt
validating what a public browser had already seen. The exact pushed source
commit and public-page check are separate delivery controls. Long studies keep
their existing corrections log and review semantics. The writer refuses to
force another edition for an already completed week; versioned corrections
remain separate. If a later human review changes a study or marks a hold, readers and
any delivery guard must compare the exact latest edition content with the pinned version;
Spotlight history and original hashes are never rewritten to bypass this check.

Run the gate’s offline checks: `python -m unittest test_weekly_spotlight`.
Use synthetic fixtures, not the live weekly generator, to test safely.
