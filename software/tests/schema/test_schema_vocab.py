"""Vocabulary counts, hierarchy, property, enumeration, and datatype sanity tests."""

from __future__ import annotations

import random
import unittest

from schemaorg import markdown
from schemaorg.model import Vocabulary
from schemaorg.sdo_uri import SdoUri
from schemaorg.term_view import TermKind, TermView, TermViewCatalog
from schemaorg.testing import load_catalog, load_vocab

TYPECOUNT_UPPERBOUND = 1500
TYPECOUNT_LOWERBOUND = 500


class SchemaVocabularyTests(unittest.TestCase):
    """Fast in-memory sanity assertions against the loaded schema.org Vocabulary."""

    vocab: Vocabulary
    catalog: TermViewCatalog

    @classmethod
    def setUpClass(cls) -> None:
        cls.vocab = load_vocab()
        cls.catalog = load_catalog()

    def _term(self, term_id: str) -> TermView:
        view = self.catalog.get(term_id)
        assert view is not None, f"Missing term {term_id}"
        return view

    def test_alltypes(self) -> None:
        type_range = range(TYPECOUNT_LOWERBOUND, TYPECOUNT_UPPERBOUND)
        self.assertIn(len(self.vocab.types), type_range)

    def test_simplePath(self) -> None:
        paths = [p for p in self._term("CreativeWork").superPaths if "Thing" in p]
        self.assertEqual(len(paths), 1, paths)

    def test_dualPath(self) -> None:
        paths = [p for p in self._term("Restaurant").superPaths if "Thing" in p]
        self.assertEqual(len(paths), 2, paths)

    def test_inverseDualPath(self) -> None:
        paths = [p for p in self._term("Thing").superPaths if "Restaurant" in p]
        self.assertEqual(
            len(paths),
            0,
            "0 supertype paths from Thing to Restaurant.",
        )

    def test_gotThing(self) -> None:
        self.assertIsNotNone(
            self.catalog.get("Thing"),
            msg="Thing node should be accessible.",
        )

    def test_gotFooBarThing(self) -> None:
        self.assertIsNone(
            self.catalog.get("FooBar"),
            msg="FooBar node should NOT be accessible.",
        )

    def test_NewsArticleIsType(self) -> None:
        self.assertEqual(
            self._term("NewsArticle").termType,
            TermKind.TYPE,
            "NewsArticle is a class.",
        )

    def test_QuantityisDataType(self) -> None:
        self.assertEqual(
            self._term("Quantity").termType,
            TermKind.DATATYPE,
            "Quantity is a DataType.",
        )

    def test_ItemAvailabilityIsEnumeration(self) -> None:
        self.assertEqual(
            self._term("ItemAvailability").termType,
            TermKind.ENUMERATION,
            "ItemAvailability is an Enumeration.",
        )

    def test_EnumerationIsEnumeration(self) -> None:
        self.assertEqual(
            self._term("Enumeration").termType,
            TermKind.ENUMERATION,
            "Enumeration is an Enumeration type.",
        )

    def test_ArticleSupertypeNewsArticle(self) -> None:
        self.assertIn(
            "NewsArticle",
            self._term("Article").subs.ids,
            "NewsArticle is a sub-type of Article",
        )

    def test_NewsArticleSupertypeArticle(self) -> None:
        self.assertNotIn(
            "Article",
            self._term("NewsArticle").subs.ids,
            "Article is not a sub-type of NewsArticle",
        )

    def test_ThingSupertypeThing(self) -> None:
        self.assertNotIn(
            "Thing", self._term("Thing").subs.ids, "Thing subClassOf Thing."
        )

    def test_DataTypeSupertypeDataType(self) -> None:
        self.assertNotIn(
            "DataType",
            self._term("DataType").subs.ids,
            "DataType subClassOf DataType.",
        )

    def test_PersonSupertypeThing(self) -> None:
        self.assertIn(
            "Person", self._term("Thing").subs.ids, "Person subClassOf Thing."
        )

    def test_ThingNotSupertypePerson(self) -> None:
        self.assertNotIn(
            "Thing", self._term("Person").subs.ids, "Thing not subClassOf Person."
        )

    def test_StoreSupertypeLocalBusiness(self) -> None:
        self.assertIn(
            SdoUri("LocalBusiness").uri,
            self.vocab.ancestors.get(SdoUri("Store").uri, ()),
            "Store subClassOf LocalBusiness.",
        )

    def test_StoresArePlaces(self) -> None:
        self.assertIn(
            SdoUri("Place").uri,
            self.vocab.ancestors.get(SdoUri("Store").uri, ()),
            "Store subClassOf Place.",
        )

    def test_StoresAreOrganizations(self) -> None:
        self.assertIn(
            SdoUri("Organization").uri,
            self.vocab.ancestors.get(SdoUri("Store").uri, ()),
            "Store subClassOf Organization.",
        )

    def test_PersonNotAttribute(self) -> None:
        self.assertNotEqual(
            self._term("Person").termType,
            TermKind.PROPERTY,
            "Not true that Person is a Property.",
        )

    def test_GetImmediateSubtypesOk(self) -> None:
        self.assertIn(
            "NewsArticle",
            self._term("Article").subs.ids,
            "NewsArticle is in immediate subtypes of Article.",
        )

    def test_GetImmediateSubtypesWrong(self) -> None:
        self.assertNotIn(
            "NewsArticle",
            self._term("CreativeWork").subs.ids,
            "NewsArticle is not in immediate subtypes of CreativeWork.",
        )

    def test_actorSupersedesActors(self) -> None:
        self.assertIn(
            "actors", self._term("actor").supersedes, "actor supersedes actors."
        )

    def test_actorsSuperseded(self) -> None:
        p_actors = self._term("actors")
        self.assertTrue(
            p_actors.superseded,
            f"actors property has been superseded. {p_actors.superseded} {p_actors.supersededBy}",
        )

    def test_actorNotSuperseded(self) -> None:
        self.assertFalse(
            self._term("actor").superseded,
            "actor property has not been superseded.",
        )

    def test_offersNotSuperseded(self) -> None:
        self.assertFalse(
            self._term("offers").superseded,
            "offers property has not been superseded.",
        )

    def test_actorNotSupersededByOffers(self) -> None:
        self.assertNotIn(
            "actor",
            self._term("offers").supersedes,
            msg="actor property doesn't supersede offers property.",
        )

    def test_offersNotSupersededByActor(self) -> None:
        self.assertNotIn(
            "offers",
            self._term("actor").supersedes,
            msg="offers property doesn't supersede actors property.",
        )

    def test_suggestedAnswerSuperproperties(self) -> None:
        self.assertIn(
            "suggestedAnswer",
            self._term("acceptedAnswer").supers.ids,
            msg="suggestedAnswer should be in acceptedAnswer superproperties.",
        )

    def test_acceptedAnswerSuperpropertiesArrayLen(self) -> None:
        aa_supers = self._term("acceptedAnswer").supers
        self.assertEqual(
            len(aa_supers),
            1,
            msg=f"acceptedAnswer superproperties should have len 1. Actual: {len(aa_supers)}.",
        )

    def test_answerSubproperty(self) -> None:
        self.assertIn(
            "acceptedAnswer",
            self._term("suggestedAnswer").subs.ids,
            msg="acceptedAnswer is a subPropertyOf suggestedAnswer.",
        )

    def test_answerSubproperties(self) -> None:
        self.assertEqual(
            tuple(self._term("suggestedAnswer").subs.ids),
            ("acceptedAnswer",),
            msg="suggestedAnswer subproperties should be ('acceptedAnswer',).",
        )

    def test_offerSubpropertiesArrayLen(self) -> None:
        self.assertEqual(
            len(self._term("offers").subs),
            0,
            "offers subproperties() gives array of len 0.",
        )

    def test_alumniSuperproperty(self) -> None:
        p_alumni = self._term("alumni")
        p_suggested_answer = self._term("suggestedAnswer")
        self.assertNotIn(
            "alumni",
            p_suggested_answer.supers.ids,
            msg="not suggestedAnswer subPropertyOf alumni.",
        )
        self.assertNotIn(
            "suggestedAnswer",
            p_alumni.supers.ids,
            msg="not alumni subPropertyOf suggestedAnswer.",
        )
        self.assertNotIn(
            "alumni", p_alumni.supers.ids, msg="not alumni subPropertyOf alumni."
        )
        self.assertNotIn(
            "alumniOf",
            p_alumni.supers.ids,
            msg="not alumni subPropertyOf alumniOf.",
        )
        self.assertNotIn(
            "suggestedAnswer",
            p_suggested_answer.supers.ids,
            msg="not suggestedAnswer subPropertyOf suggestedAnswer.",
        )

    def test_alumniInverse(self) -> None:
        p_alumni = self._term("alumni")
        p_alumni_of = self._term("alumniOf")
        p_suggested_answer = self._term("suggestedAnswer")

        assert p_alumni_of.inverse is not None
        assert p_alumni.inverse is not None
        self.assertEqual(
            "alumni", p_alumni_of.inverse.id, msg="alumniOf inverseOf alumni."
        )
        self.assertEqual(
            "alumniOf", p_alumni.inverse.id, msg="alumni inverseOf alumniOf."
        )
        self.assertNotEqual(
            "alumni", p_alumni.inverse.id, msg="Not alumni inverseOf alumni."
        )
        self.assertNotEqual(
            "alumniOf",
            p_alumni_of.inverse.id,
            msg="Not alumniOf inverseOf alumniOf.",
        )
        self.assertIsNone(
            p_suggested_answer.inverse, msg="suggestedAnswer has no inverseOf."
        )

    def test_EventStatusTypeIsEnumeration(self) -> None:
        self.assertEqual(
            self._term("EventStatusType").termType,
            TermKind.ENUMERATION,
            msg="EventStatusType is an Enumeration.",
        )

    def test_EventStatusTypeIsntEnumerationValue(self) -> None:
        self.assertNotEqual(
            self._term("EventStatusType").termType,
            TermKind.ENUMERATIONVALUE,
            msg="EventStatusType is not an Enumeration value.",
        )

    def test_EventCancelledIsEnumerationValue(self) -> None:
        self.assertEqual(
            self._term("EventCancelled").termType,
            TermKind.ENUMERATIONVALUE,
            msg="EventCancelled is an Enumeration value.",
        )

    def test_booleanDataType(self) -> None:
        self.assertEqual(self._term("Boolean").termType, TermKind.DATATYPE)
        self.assertEqual(self._term("DataType").termType, TermKind.DATATYPE)
        self.assertNotEqual(self._term("Thing").termType, TermKind.DATATYPE)
        self.assertNotEqual(self._term("Duration").termType, TermKind.DATATYPE)

    def test_localbusiness2supertypes(self) -> None:
        self.assertGreater(
            len(self._term("LocalBusiness").supers),
            1,
            msg="LocalBusiness is subClassOf Place + Organization.",
        )

    def test_restaurant_non_multiple_supertypes(self) -> None:
        self.assertEqual(
            len(self._term("Restaurant").supers),
            1,
            msg="Restaurant only has one *direct* supertype.",
        )

    def test_article_non_multiple_supertypes(self) -> None:
        self.assertEqual(
            len(self._term("Article").supers),
            1,
            msg="Article only has one direct supertype.",
        )


class MarkDownTest(unittest.TestCase):
    def test_emph(self) -> None:
        markstring = "This is _em_, __strong__, ___strong em___"
        html = markdown.Markdown.parse(markstring)
        self.assertMultiLineEqual(
            html,
            "This is <em>em</em>, <strong>strong</strong>, <em><strong>strong em</strong></em>",
            "Markdown string not formatted correctly",
        )

    def test_wikilink_wpre_override(self) -> None:
        html = markdown.Markdown.parse(
            "See [[Thing]].", wpre="https://schema.org/"
        )
        self.assertEqual(
            html, 'See <a class="localLink" href="https://schema.org/Thing">Thing</a>.'
        )
        self.assertEqual(
            markdown.Markdown.parse("See [[Thing]]."),
            'See <a class="localLink" href="/Thing">Thing</a>.',
        )

    def test_email_obfuscation_is_deterministic_and_restores_rng(
        self,
    ) -> None:
        state_before = random.getstate()
        first = markdown.Markdown.parse("Contact <test@example.com>.")
        second = markdown.Markdown.parse("Contact <test@example.com>.")
        self.assertEqual(first, second)
        self.assertIn("href=", first)
        self.assertEqual(random.getstate(), state_before)


if __name__ == "__main__":
    unittest.main()
