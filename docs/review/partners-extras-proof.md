# partners-extras: proof packet, round 1 (Requester, 2026-12-08)

Branch partners-extras, worktree E:/GitHub repos/smst-wt-extras, off gamma aa2f396. Commits:
- 745ff5f: parser v17. Adds the run `end` block, per-node `hpKnown`, and the ascension guard. Touches the ingest rebuild keep-on-fail logic and adds DuckDB columns.
- f03bbc8 and 5def1d4: Partners page.
  - Ascension range: tile, lineup column, and a disagreement check.
  - Final bosses and Most lethal fights tables.
  - List panels.
  - Summary card style.
  - Full-width tables.
  - The heads were removed and the captions dropped, both by the owner.

Diff: partners-extras-r1.diff.

Design, signed off by Terra:
- partners-extras-design.md, Part A, revisions 2-7. Terra r7 signed off.
- partners-look-design.md, revisions 2-3. Terra's last finding there was the captions, which the owner removed.

Owner rulings and approved copy: review-board.md.

## Burden of proof
1. Every number is right, or shown as not known, never guessed:
   - Final boss outcomes, A10's two stages included.
   - Lethal deaths.
   - Ascension ranges.
2. Nothing marks a player as better.
3. The page uses only existing classes, tokens and symbols, per AGENTS.md Styling.
4. Parser v17:
   - Old records keep working.
   - New fields are null when missing.
   - The ascension guard rejects new uploads but keeps published runs during a rebuild.
   - DuckDB matches the record.
5. No regressions: Partners Hype and OP are unchanged against aa2f396 on the same data (doer's table below). The tests and check_styles pass.

## Evidence (doer-reported; verify)
- Tests:
  - test_partners: 46.
  - infra/tests: 572 pass, 5 skipped.
  - test_run_db: 12.
  - check_styles: OK.
- Hype/OP, same local data, aa2f396 vs current:
  - milworkz with atkins+beerozz: 2 3 3 / 1 2 2, both builds.
  - With atkins+beerozz+splitswigs: 1 3 0 1 / 0 0 0 1, both builds.
- Screenshots: shots/extras-*.png (1920; iPhone 16 portrait and landscape).

## Known open: what reviewers must judge
- Only runs parsed by v17 carry `end`. Until profiles are rebuilt from raw, Most lethal fights shows losses as Not known.
  - How does a rebuild happen after deploy? Automatic on a parser version bump, or a manual tools/ or ingest call?
  - Is it safe on gamma? Does gamma share prod's data?
- `end` maps "" and "NONE.NONE" to null, so "none" and "absent" are not told apart.
- `hpAfter` keeps its 0 fill. `hpKnown` is the presence flag; records before v17 lack it.
