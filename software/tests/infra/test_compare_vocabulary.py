from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from schemaorg.layout import InputLayout, Releases
from schemaorg.progress import NullProgressReporter
from schemaorg.tasks.compare_vocabulary import (
    CompareVocabularyTask,
    select_release_rdf_file,
)
import scripts.compareterms as compareterms


class TestCompareVocabularyTask(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.input_layout = InputLayout(self.root)

        (self.root / "versions.json").write_text(
            json.dumps({
                "schemaversion": "2.0",
                "releaseLog": {"2.0": "2026-02-01", "1.0": "2026-01-01"},
            }),
            encoding="utf-8",
        )
        rel_dir = self.root / "data" / "releases" / "2.0"
        rel_dir.mkdir(parents=True)
        (rel_dir / "schemaorg-all-https.ttl").write_text(
            "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Thing a rdfs:Class ; rdfs:label "Thing" ; rdfs:comment "Old comment" .\n'
            'schema:OldType a rdfs:Class ; rdfs:label "OldType" .\n',
            encoding="utf-8",
        )

        src_dir = self.root / "data"
        (src_dir / "schema.ttl").write_text(
            "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Thing a rdfs:Class ; rdfs:label "Thing" ; rdfs:comment "New comment" .\n'
            'schema:NewType a rdfs:Class ; rdfs:label "NewType" .\n'
            "schema:PendingType a rdfs:Class ;\n"
            '    rdfs:label "PendingType" ;\n'
            "    schema:isPartOf <https://pending.schema.org> .\n"
            "schema:AtticType a rdfs:Class ;\n"
            '    rdfs:label "AtticType" ;\n'
            "    schema:isPartOf <https://attic.schema.org> .\n",
            encoding="utf-8",
        )

    def test_compares_default_source_against_previous_release(self) -> None:
        report = CompareVocabularyTask(
            input_layout=self.input_layout,
            previous_spec=None,
            current_spec=None,
            exclude_layers=[],
            include_layers=[],
            progress=NullProgressReporter(),
        ).run()

        self.assertEqual(report.previous_count, 2)
        self.assertEqual(report.current_count, 4)
        self.assertEqual(
            report.added,
            (
                "https://schema.org/AtticType",
                "https://schema.org/NewType",
                "https://schema.org/PendingType",
            ),
        )
        self.assertEqual(report.dropped, ("https://schema.org/OldType",))
        self.assertEqual(len(report.changed), 1)
        self.assertEqual(report.changed[0].term, "https://schema.org/Thing")
        self.assertEqual(
            [str(o) for _, _, o in report.changed[0].added], ["New comment"]
        )
        self.assertEqual(
            [str(o) for _, _, o in report.changed[0].dropped], ["Old comment"]
        )

        formatted = compareterms.format_diff_report(
            report, show_names=True, show_triples=True
        )
        self.assertIn("Dropped term https://schema.org/OldType", formatted)
        self.assertIn("New term https://schema.org/NewType", formatted)
        self.assertIn("Changed term: https://schema.org/Thing", formatted)
        self.assertIn("New comment", formatted)

        summary = compareterms.format_diff_report(
            report, show_names=False, show_triples=False
        )
        self.assertNotIn("Dropped term ", summary)
        self.assertNotIn("Changed term:", summary)

    def test_layer_filtering_supports_extensions_with_include_override_and_core(
        self,
    ) -> None:
        # -e extensions -i pending keeps core + pending and drops attic.
        ext_with_pending = CompareVocabularyTask(
            input_layout=self.input_layout,
            previous_spec=None,
            current_spec="source",
            exclude_layers=["extensions"],
            include_layers=["pending"],
            progress=NullProgressReporter(),
        ).run()
        self.assertEqual(
            ext_with_pending.added,
            (
                "https://schema.org/NewType",
                "https://schema.org/PendingType",
            ),
        )

        # -e core keeps only extensions.
        only_extensions = CompareVocabularyTask(
            input_layout=self.input_layout,
            previous_spec=None,
            current_spec="source",
            exclude_layers=["core"],
            include_layers=[],
            progress=NullProgressReporter(),
        ).run()
        self.assertEqual(only_extensions.previous_count, 0)
        self.assertEqual(
            only_extensions.added,
            (
                "https://schema.org/AtticType",
                "https://schema.org/PendingType",
            ),
        )

    def test_loads_nquads_http_ttl_and_rejects_empty_dir(self) -> None:
        nq_path = self.root / "hist.nq"
        nq_path.write_text(
            "<http://schema.org/Thing> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
            "<http://www.w3.org/2000/01/rdf-schema#Class> <http://schema.org/3.9> .\n",
            encoding="utf-8",
        )
        http_ttl = self.root / "http.ttl"
        http_ttl.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <http://schema.org/> .\n"
            "schema:Thing a rdfs:Class .\n",
            encoding="utf-8",
        )
        with self.assertNoLogs("schemaorg.sdo_uri", level="WARNING"):
            report = CompareVocabularyTask(
                input_layout=self.input_layout,
                previous_spec=str(nq_path),
                current_spec=str(http_ttl),
                exclude_layers=[],
                include_layers=[],
                progress=NullProgressReporter(),
            ).run()
        self.assertEqual(report.previous_count, 1)
        self.assertEqual(report.current_count, 1)
        self.assertEqual(report.added, ())
        self.assertEqual(report.dropped, ())
        self.assertEqual(report.changed, ())

        empty_dir = self.root / "empty"
        empty_dir.mkdir()
        with self.assertRaises(FileNotFoundError):
            CompareVocabularyTask(
                input_layout=self.input_layout,
                previous_spec=str(empty_dir),
                current_spec=str(http_ttl),
                exclude_layers=[],
                include_layers=[],
                progress=NullProgressReporter(),
            ).run()

        with self.assertRaises(FileNotFoundError):
            CompareVocabularyTask(
                input_layout=self.input_layout,
                previous_spec=str(self.root / "missing.ttl"),
                current_spec=str(http_ttl),
                exclude_layers=[],
                include_layers=[],
                progress=NullProgressReporter(),
            ).run()

    def test_predicate_formatting_uses_known_prefixes_without_minting_ns(
        self,
    ) -> None:
        prev_ttl = self.root / "prev.ttl"
        prev_ttl.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            'schema:Thing a rdfs:Class ; rdfs:label "Thing" .\n',
            encoding="utf-8",
        )
        curr_ttl = self.root / "curr.ttl"
        curr_ttl.write_text(
            "@prefix dct: <http://purl.org/dc/terms/> .\n"
            "@prefix ex: <http://example.org/custom/> .\n"
            "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"
            "schema:Thing a rdfs:Class ;\n"
            '    rdfs:label "Thing" ;\n'
            "    owl:equivalentClass <http://example.org/Thing> ;\n"
            "    skos:closeMatch <http://example.org/Other> ;\n"
            "    dct:source <http://example.org/src> ;\n"
            '    ex:customTag "v1" ;\n'
            '    <http://example.org/unbound/tag> "v1" .\n',
            encoding="utf-8",
        )

        report = CompareVocabularyTask(
            input_layout=self.input_layout,
            previous_spec=str(prev_ttl),
            current_spec=str(curr_ttl),
            exclude_layers=["attic"],
            include_layers=[],
            progress=NullProgressReporter(),
        ).run()

        formatted = compareterms.format_diff_report(
            report, show_names=False, show_triples=True
        )
        self.assertIn("owl:equivalentClass", formatted)
        self.assertIn("skos:closeMatch", formatted)
        self.assertIn("dct:source", formatted)
        self.assertIn("ex:customTag", formatted)
        self.assertIn("http://example.org/unbound/tag", formatted)
        self.assertNotIn("ns1:", formatted)

    def test_select_release_rdf_file_covers_modern_and_historical_layouts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist_root = Path(tmp)
            (hist_root / "versions.json").write_text(
                json.dumps({
                    "schemaversion": "9.0",
                    "releaseLog": {
                        "9.0": "2020-07-01",
                        "8.0": "2020-05-01",
                        "3.0": "2016-05-01",
                        "2.0": "2015-05-01",
                        "1.9": "2015-01-01",
                        "1.8": "2014-01-01",
                    },
                }),
                encoding="utf-8",
            )
            releases_root = hist_root / "data" / "releases"
            for ver, names in (
                ("9.0", ("schemaorg-all-https.ttl", "schema.nt")),
                ("8.0", ("schema.nt", "all-layers.nt", "all-layers.nq")),
                ("3.0", ("schema.nt", "all-layers.nq")),
                ("2.0", ("schema.nt",)),
                ("1.9", ("README.md",)),
            ):
                d = releases_root / ver
                d.mkdir(parents=True, exist_ok=True)
                for name in names:
                    (d / name).write_text("", encoding="utf-8")

            releases = Releases(InputLayout(hist_root))
            self.assertEqual(
                select_release_rdf_file(releases, "9.0").name,
                "schemaorg-all-https.ttl",
            )
            self.assertEqual(
                select_release_rdf_file(releases, "8.0").name, "all-layers.nt"
            )
            self.assertEqual(
                select_release_rdf_file(releases, "3.0").name, "all-layers.nq"
            )
            self.assertEqual(
                select_release_rdf_file(releases, "2.0").name, "schema.nt"
            )
            with self.assertRaises(FileNotFoundError):
                select_release_rdf_file(releases, "1.9")
            with self.assertRaises(FileNotFoundError):
                select_release_rdf_file(releases, "1.8")

    def test_source_and_dir_loads_normalize_foreign_stubs_like_releases(
        self,
    ) -> None:
        rel_file = (
            self.root / "data" / "releases" / "2.0" / "schemaorg-all-https.ttl"
        )
        rel_file.write_text(
            "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "<http://example.org/Ext> a rdfs:Class .\n"
            'schema:Thing a rdfs:Class ; rdfs:label "Thing" ;\n'
            "    owl:equivalentClass <http://example.org/Ext> .\n",
            encoding="utf-8",
        )
        src_ttl = (
            "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "<http://example.org/ForeignMeta> a rdfs:Resource .\n"
            'schema:Thing a rdfs:Class ; rdfs:label "Thing" ;\n'
            "    owl:equivalentClass <http://example.org/Ext> .\n"
        )
        (self.root / "data" / "schema.ttl").write_text(src_ttl, encoding="utf-8")

        src_dir = self.root / "custom_src"
        src_dir.mkdir()
        (src_dir / "schema.ttl").write_text(src_ttl, encoding="utf-8")

        for current_spec in ("source", str(src_dir)):
            with self.subTest(current_spec=current_spec):
                report = CompareVocabularyTask(
                    input_layout=self.input_layout,
                    previous_spec="2.0",
                    current_spec=current_spec,
                    exclude_layers=[],
                    include_layers=[],
                    progress=NullProgressReporter(),
                ).run()
                self.assertEqual(report.added, ())
                self.assertEqual(report.dropped, ())
                self.assertEqual(report.changed, ())

    def test_compareterms_cli_parses_bool_flags_and_prints_report(self) -> None:
        self.assertTrue(compareterms._parse_bool_arg("Yes"))
        self.assertFalse(compareterms._parse_bool_arg("no"))
        with self.assertRaises(argparse.ArgumentTypeError):
            compareterms._parse_bool_arg("maybe")

        a = self.root / "a.ttl"
        b = self.root / "b.ttl"
        a.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "schema:Thing a rdfs:Class .\n",
            encoding="utf-8",
        )
        b.write_text(
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
            "@prefix schema: <https://schema.org/> .\n"
            "schema:Thing a rdfs:Class .\n"
            "schema:Added a rdfs:Class .\n",
            encoding="utf-8",
        )

        stdout = io.StringIO()
        with patch("sys.stdout", stdout):
            compareterms.main(["-p", str(a), "-c", str(b), "-n", "Yes", "-t"])
        self.assertIn("New term https://schema.org/Added", stdout.getvalue())

        with patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                compareterms.main(["-p", str(a), "-c", str(b), "-t", "bogus"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
