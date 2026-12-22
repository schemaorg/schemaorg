Welcome to SchemaExamples
=======================
   
   A module in the schemaorg repository for the accessing and processing of Example entries designed for use with User Interfaces displaying descriptions of terms in the [Schema.org](https://schema.org) vocabulary.
   
   An 'Example' entry is of the following text format:

 TYPES: #eg-0000 Type/property, Type/property, etc.

 PRE-MARKUP:

 MICRODATA:

 RDFA:

 JSON:


```#eg-0000``` - a mandatory, globally unique authored example ID. Use either a zero-padded sequential ID (`#eg-NNNN`; numeric `#eg-N` IDs are normalized to 4 digits) or an issue-based ID (`#eg-<issue>`, e.g. `#eg-1234a`, `#eg-1234b` when adding multiple examples for one issue). Any other unique non-whitespace `#<id>` token is preserved as-is.
```Type/Property```  - The label of terms associated with the example
Text contained following PRE-MARKUP, MICRODATA, RDFA, & JSON headings is reproduced as example contents in the UI.

Example IDs are validated for global uniqueness when loading examples (and during `build --no-site` / `run_tests`), determine the lexicographical display order of examples on each term page, and act as persistent HTML anchor deep-links (e.g. `https://schema.org/Person#eg-0001`). Missing or duplicate IDs raise a `ValueError`.

One or more Examples are usually stored in a single file, by convention, with the '-examples.txt' suffix.

The `schemaorg.examples` package contains three main classes across two modules:

 * `Example` (`schema_examples.py`) - Class for representing, modifying and serialising an example entry
 * `SchemaExamples` (`schema_examples.py`) - Container loaded from example file(s) (via `SchemaExamples.from_files` or `SchemaExamples.from_layout`) providing mappings between Schema.org terms and associated examples
 * `SchemaExampleParser` (`schema_example_parser.py`) - Iterator parsing example entries from text or files



