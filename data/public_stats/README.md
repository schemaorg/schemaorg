# Public usage statistics

This directory stores monthly Schema.org usage statistics snapshots grouped by provider. For general background on the dataset, see [About Usage Statistics](https://schema.org/docs/usage_stats.html).

## Directory layout

Snapshots live under `data/public_stats/{provider}/YYYY/MM/`, where `YYYY` is a 4-digit year and `MM` is a zero-padded 2-digit month (`01` to `12`).

```text
data/public_stats/
  {provider}/
    YYYY/
      MM/
        data_YYYY_MM.csv
        data_YYYY_MM.json
        summary_YYYY_MM.json
```

Each monthly folder holds three regular files (not symlinks) whose `YYYY_MM` stamp matches its parent `YYYY/MM/` folder: `data_YYYY_MM.csv` and `data_YYYY_MM.json` for the detail snapshot, and `summary_YYYY_MM.json` for aggregated row counts. The date stays in each filename because the file contents have no date field. Standalone downloads stay self-describing and avoid filename collisions when saved together.

This directory has no `latest` symlink and no manifest file. Consumers find a provider's newest snapshot by scanning `YYYY/` and then `MM/`.

Every provider directory must contain at least one monthly snapshot, and skipped months have no folder. Repository checks in [test_schema_stats.py](../../software/tests/schema/test_schema_stats.py) reject empty year or month folders, deeper subdirectories, and unindexed entries. `README.md` is permitted only at `data/public_stats/` and `data/public_stats/{provider}/`.

## File structure

All snapshot files are read as UTF-8.

### Detail files (`data_YYYY_MM.csv` and `data_YYYY_MM.json`)

`data_YYYY_MM.json` is a non-empty JSON array of objects, and `data_YYYY_MM.csv` is a CSV file with a header row. Every row must contain the exact three fields below, with no extra or missing fields.

| Field | Type | Enforced by repository checks | Current Google snapshots |
| --- | --- | --- | --- |
| `Class` | string | Non-empty, not whitespace-only | `Itemtype`, `Predicate` |
| `Name` | string | Unique per file; starts with `https://schema.org/` followed by a non-empty term | `https://schema.org/<term>` (for example, `https://schema.org/Person`) |
| `Domain Bucket` | string | Non-empty, not whitespace-only | `< 1K`, `1K - 10K`, `10K - 100K`, `100K - 1M`, `1M - 10M`, `10M+` |

The CSV and JSON detail files for a month must hold the same rows in the same order. Repository checks do not restrict `Class` or `Domain Bucket` to a fixed set of values, and they do not enforce a sort order or CSV column order. Google's current snapshots use the CSV header `Class,Name,Domain Bucket` and sort rows lexicographically by `Name`.

### Summary file (`summary_YYYY_MM.json`)

`summary_YYYY_MM.json` is a JSON array of objects. Every object must contain the exact three fields below, with no extra or missing fields.

| Field | Type | Enforced by repository checks |
| --- | --- | --- |
| `Class` | string | Non-empty, not whitespace-only |
| `Domain Bucket` | string | Non-empty, not whitespace-only |
| `count` | integer | Non-negative integer (booleans rejected) |

Each `(Class, Domain Bucket)` pair must appear at most once per file. The non-zero entries must match the detail file's row counts per `(Class, Domain Bucket)` pair exactly; entries with `count` equal to `0` are permitted and ignored in that comparison.

## Cadence

Snapshots are published monthly on a best-effort basis. Occasional months may be omitted without creating a folder. For example, Google's `2026_09` snapshot was skipped with no planned backfill (see [issue #4976](https://github.com/schemaorg/schemaorg/issues/4976)).

## Deprecation of flat Google paths

Legacy flat paths directly under `data/public_stats/google/` are deprecated:

- `data/public_stats/google/YYYY_MM.csv`
- `data/public_stats/google/YYYY_MM.json`
- `data/public_stats/google/summary_YYYY_MM.json`

All existing and newly published Google snapshots remain mirrored byte-for-byte as regular files (not symlinks) at those flat paths for one release cycle. That window is assumed to run through the next tagged Schema.org release after `30.1` (see [versions.json](../../versions.json)), pending removal in a follow-up tracked in [issue #5009](https://github.com/schemaorg/schemaorg/issues/5009).

Other and new providers use `YYYY/MM/` only, with no flat snapshot files at the provider root. Consumers should migrate to the `YYYY/MM/` paths.
