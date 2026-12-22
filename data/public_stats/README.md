# Public usage statistics

Monthly Schema.org usage snapshots live here, grouped by provider. See [About Usage Statistics](https://schema.org/docs/usage_stats.html) for general background on the dataset.

## Directory layout

Provider snapshots go under `data/public_stats/{provider}/YYYY/MM/`, where `YYYY` is a 4-digit year and `MM` is a zero-padded 2-digit month (`01` to `12`).

```text
data/public_stats/
  {provider}/
    YYYY/
      MM/
        data_YYYY_MM.csv
        data_YYYY_MM.json
        summary_YYYY_MM.json
```

Each monthly folder holds three regular files whose `YYYY_MM` stamp matches its parent `YYYY/MM/` path: `data_YYYY_MM.csv` and `data_YYYY_MM.json` for the detail snapshot, plus `summary_YYYY_MM.json` for aggregated row counts. Because the files have no date field, the date stays in each filename. Downloaded copies keep their date and will not collide when saved together.

There is no `latest` symlink or manifest file. To find a provider's newest snapshot, scan `YYYY/` and then `MM/`.

Every provider directory needs at least one monthly snapshot. Skipped months have no folder. The layout checks in [test_schema_stats.py](../../software/tests/schema/test_schema_stats.py) reject empty year or month folders, deeper subdirectories, non-hidden symlinks, and other unindexed entries. They allow `README.md` only at `data/public_stats/` and `data/public_stats/{provider}/`.

## File structure

The loader reads all snapshot files as UTF-8. Every string field must be non-blank (at least one non-whitespace character), and every record must have the exact set of fields listed for its file type.

### Detail files

`data_YYYY_MM.json` is a non-empty JSON array of objects, while `data_YYYY_MM.csv` is a CSV file with a header row. Both files must have the same rows in the same order.

| Field | Type | Validation rule | Current Google snapshots |
| --- | --- | --- | --- |
| `Class` | string | Non-blank | `Itemtype`, `Predicate` |
| `Name` | string | Unique per file; starts with `https://schema.org/` plus a non-blank term | `https://schema.org/<term>` (e.g. `https://schema.org/Person`) |
| `Domain Bucket` | string | Non-blank | `< 1K`, `1K - 10K`, `10K - 100K`, `100K - 1M`, `1M - 10M`, `10M+` |

The checks do not limit `Class` and `Domain Bucket` to those values, nor do they enforce a sort order or CSV column order. Google's current snapshots use the CSV header `Class,Name,Domain Bucket` and sort rows lexicographically by `Name`.

### Summary file

`summary_YYYY_MM.json` is a JSON array of objects, with at most one entry per `(Class, Domain Bucket)` pair.

| Field | Type | Validation rule |
| --- | --- | --- |
| `Class` | string | Non-blank |
| `Domain Bucket` | string | Non-blank |
| `count` | integer | `0` or greater; booleans fail |

Rows with `count` above `0` must match the detail file's row counts per `(Class, Domain Bucket)` pair exactly. The check still allows rows where `count` is `0`; only the count comparison skips them.

## Cadence

Snapshots come out monthly on a best-effort basis, though occasional months may be omitted. Google skipped `2026_09` and has no plans to backfill it (see [issue #4976](https://github.com/schemaorg/schemaorg/issues/4976)).

## Deprecated flat paths for Google

Consumers should migrate from these legacy paths directly under `data/public_stats/google/` to `YYYY/MM/`:

- `data/public_stats/google/YYYY_MM.csv`
- `data/public_stats/google/YYYY_MM.json`
- `data/public_stats/google/summary_YYYY_MM.json`

For one release cycle, every existing and new Google snapshot stays mirrored byte for byte at those paths as a regular file. We assume that window runs through the next tagged Schema.org release after `30.1` (see [versions.json](../../versions.json)). A follow-up in [issue #5009](https://github.com/schemaorg/schemaorg/issues/5009) will remove the flat files. Other and new providers use `YYYY/MM/` only.
