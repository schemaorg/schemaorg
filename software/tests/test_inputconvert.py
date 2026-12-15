from __future__ import annotations

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

import rdflib
import scripts.inputconvert as inputconvert


class TestInputConvert(unittest.TestCase):
    def test_derived_formats_and_round_trip(self) -> None:
        self.assertEqual(inputconvert.OUTTYPES["ttl"], "turtle")
        self.assertEqual(inputconvert.OUTTYPES["jsonld"], "json-ld")
        self.assertEqual(inputconvert.OUTTYPES["nq"], "nquads")
        self.assertEqual(inputconvert.OUTTYPES["rdf"], "xml")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "sample.ttl"
            src.write_text(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ':Thing a rdfs:Class ; rdfs:label "Thing" ; :category "drop" .\n',
                encoding="utf-8",
            )
            nq_dir = root / "nq"
            inputconvert.main(["-i", str(src), "-o", str(nq_dir), "-f", "nq"])
            nq_file = nq_dir / "sample.nq"
            self.assertNotIn("drop", nq_file.read_text(encoding="utf-8"))

            ttl_dir = root / "ttl"
            inputconvert.main(["-i", str(nq_file), "-o", str(ttl_dir), "-f", "ttl"])
            graph = rdflib.Graph().parse(ttl_dir / "sample.ttl", format="turtle")
            self.assertEqual(len(graph), 2)

            # Named-graph N-Quads must survive conversion to flat Turtle.
            named_nq = root / "named.nq"
            named_nq.write_text(
                "<https://schema.org/Thing> "
                "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
                "<http://www.w3.org/2000/01/rdf-schema#Class> "
                "<https://pending.schema.org/> .\n",
                encoding="utf-8",
            )
            flat_dir = root / "flat"
            inputconvert.main(["-i", str(named_nq), "-o", str(flat_dir), "-f", "ttl"])
            flat_graph = rdflib.Graph().parse(flat_dir / "named.ttl", format="turtle")
            self.assertEqual(len(flat_graph), 1)

            # Refuses silent in-place and cross-input overwrites before writing any file.
            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                inputconvert.main(["-i", str(src), "-f", "ttl"])

            same_stem_nq = root / "sample.nq"
            same_stem_nq.write_text(
                nq_file.read_text(encoding="utf-8"), encoding="utf-8"
            )
            before = src.read_text(encoding="utf-8")
            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                inputconvert.main(
                    ["-i", str(same_stem_nq), str(src), "-f", "ttl"]
                )
            self.assertEqual(src.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
