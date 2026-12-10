from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
