# Contributing to Schema.org

See [README](../README.md) for more details, especially on proposing schemas.

Essentials:

* Please join the [Schema.org Community Group](https://www.w3.org/community/schemaorg) over at W3C.
* Note the Schema.org official site (where schemas are published) [terms of service](https://schema.org/docs/terms.html), including CC license details.
* Please don't be offended if we [close your issue](https://github.com/schemaorg/schemaorg/issues/2050). We get 100s of suggestions, and they remain in the issue tracker.
* For software license see the [LICENSE](../LICENSE) file.
* See also our [how we work](https://schema.org/docs/howwework.html) and [repository README](https://github.com/schemaorg/schemaorg/blob/main/README.md) files.
* For recommendations concerning the coding, see the [CODE_README](CODE_README.md) file.

## Creating a Data Pull Request

Before creating a pull request to change the schema,
read the [Improving schemas](../README.md#improving-schemas) section.
If you add new types or properties, do not edit the files in the main `data` directory;
instead create new files in the `data/ext/pending` directory named
`issue-XXXX.ttl` and `issue-XXXX-examples.txt` where `XXXX` is the relevant issue number.
The build system merges all `.ttl` files into a single RDF graph (pending files do not overwrite `data/schema.ttl`).

When updating pre-existing terms:

* **Additive change to a core term** (e.g. expanding `:domainIncludes` or `:rangeIncludes`): create `data/ext/pending/issue-XXXX.ttl` starting with `@prefix : <https://schema.org/> .` and containing only the added triple(s) and `:source <https://github.com/schemaorg/schemaorg/issues/XXXX>`; do not add `:isPartOf` (core terms have none; adding it reclassifies them as pending) and do not repeat `rdfs:label`.
* **Change to an existing pending term**: edit its existing file under `data/ext/pending/` directly and cite the relevant issue.
* **Non-additive change to a core term** (e.g. updating `rdfs:comment`, restricting `:domainIncludes`/`:rangeIncludes`, or altering `rdfs:subClassOf`): edit `data/schema.ttl` directly, because pending files cannot remove or override core triples.

See [how we work](https://schema.org/docs/howwework.html#whenpending) for background.

### Turtle files

The `.ttl` files are in the [Turtle Syntax](https://en.wikipedia.org/wiki/Turtle_(syntax)).
Each new `.ttl` file must declare `@prefix : <https://schema.org/> .`, for example:

```turtle
@prefix : <https://schema.org/> .
:genre :domainIncludes :PerformingGroup ;
    :source <https://github.com/schemaorg/schemaorg/issues/XXXX> .
```

You can lint the files using `reorg lint <file>` (or `./software/scripts/reorg.py lint <file>`).

### Verifying Changes Before Opening a Pull Request

After editing `.ttl` or `*examples.txt` files, run `build --no-site` (or `build`
to also regenerate `software/site/`) and commit any resulting changes in
`data/releases/next/` so CI passes. See [SOFTWARE_README.md](SOFTWARE_README.md)
for setup and local preview instructions.

### Example files

These are text files which are divided into sections: `TYPES`,  `PRE-MARKUP`, `MICRODATA`, `RDFA`, `JSON`.
The python parser is in the [`schema_example_parser.py`](schemaorg/examples/schema_example_parser.py) file.
You need to populate at least the `TYPES` and at least one of the following examples section,
in general it is preferable to prioritise the `JSON` section.

The first token on the `TYPES:` line must be a globally unique `#<id>` identifier (e.g. `#eg-0487` or `#eg-<issue>`), followed by comma-separated terms the example applies to. See [`schemaorg/examples/README.md`](schemaorg/examples/README.md) for the full ID and format rules.

The `PRE-MARKUP` contains example HTML with no semantic annotations.
Use this to show an example of what an un-annotated web page would look like.

The `MICRODATA`  section should contain the same HTML but with microdata annotations.

The `RDFA` section should contain the same HTML with RDFA annotations.

The `JSON` section should contain the JSON-LD data, wrapped in a `<script type="application/ld+json">` tag.


```
TYPES: #eg-1234 Thing

PRE-MARKUP:

Introducing the <strong>Fnuffl</strong>.
More information <a href="http://example.com">here</a>.

MICRODATA:

<div itemscope itemtype="https://schema.org/Thing">
Introducing the <strong itemprop="name">Fnuffl</strong>.
More information <a itemprop="url" href="http://example.com/fnuffl">here</a>.
</div>

RDFA:

n/a

JSON:

<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "Thing",
  "name": "Fnuffl",
  "url": "http://example.com/fnuffl"
}
</script>

```
