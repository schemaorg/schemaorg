"""ShEx and SHACL shape renderer."""

from __future__ import annotations

from collections import defaultdict
import functools
import json
import logging
from typing import Any

from rdflib import BNode, Graph, Namespace, RDF, RDFS, URIRef
from rdflib.collection import Collection
from rdflib.compare import to_canonical_graph
from rdflib.term import Node

from schemaorg import constants
from schemaorg.renderers.postprocess import graph_layers, protocol_swap
from schemaorg.sdo_uri import SDO_HTTP as SCHEMA
from util.sort_dict import sort_dict

# Shapes target the http://schema.org/ namespace to match @vocab in JSON-LD context.
BASE: Namespace = Namespace(f"{SCHEMA}validation#")
SHACL: Namespace = Namespace("http://www.w3.org/ns/shacl#")
PREFIX: str = "ValidSchema"

log: logging.Logger = logging.getLogger(__name__)


def _shape_uri(term_uri: URIRef) -> URIRef:
    return BASE[f"{PREFIX}{str(term_uri).removeprefix(str(SCHEMA))}"]


def _bnode(
    prefix: str,
    shape: URIRef | None,
    prop: URIRef,
    range_shape: URIRef | None = None,
) -> BNode:
    def sid(term: Node | None) -> str:
        return (
            str(term).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            if term
            else "shape"
        )

    return BNode("_".join([prefix, sid(shape), sid(prop), sid(range_shape)]))


class ShapesRenderer:
    """ShEx and SHACL shapes of one graph, indexed once per instance."""

    def __init__(self, graph: Graph) -> None:
        self.graph = graph
        self._ancestor_cache: dict[URIRef, list[URIRef]] = {}

    def warm(self) -> None:
        """Populate shared indexes and ancestor cache before forking workers."""
        shapes, *_ = self._index
        for shape in shapes:
            self._ancestors(shape)

    @functools.cached_property
    def http_graph(self) -> Graph:
        swap = protocol_swap(layers=graph_layers(self.graph))

        def http(node: Node) -> Node:
            return URIRef(swap(str(node))) if isinstance(node, URIRef) else node

        out = Graph(bind_namespaces="none")
        out.bind("schema", swap(constants.SCHEMA_URI))
        for s, p, o in self.graph:
            out.add((http(s), http(p), http(o)))
        return out

    @functools.cached_property
    def _index(
        self,
    ) -> tuple[
        list[URIRef],
        set[URIRef],
        dict[URIRef, list[URIRef]],
        dict[URIRef, list[URIRef]],
        dict[URIRef, list[URIRef]],
    ]:
        source = self.http_graph
        domain_includes: dict[URIRef, list[URIRef]] = defaultdict(list)
        range_includes: dict[URIRef, list[URIRef]] = defaultdict(list)
        subclass_of: dict[URIRef, list[URIRef]] = defaultdict(list)

        for s, o in source.subject_objects(SCHEMA.domainIncludes):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                domain_includes[o].append(s)
        for s, o in source.subject_objects(SCHEMA.rangeIncludes):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                range_includes[s].append(o)
        for s, o in source.subject_objects(RDFS.subClassOf):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                subclass_of[s].append(o)

        for mapping in (domain_includes, range_includes, subclass_of):
            for values in mapping.values():
                values.sort(key=str)

        shapes = sorted(
            (
                s
                for s in source.subjects(RDF.type, RDFS.Class)
                if isinstance(s, URIRef) and s in SCHEMA
            ),
            key=str,
        )

        # Literal-bearing shapes: schema:DataType, its subclasses, its instances,
        # and subclasses of its instances.
        datatypes: set[URIRef] = {URIRef(SCHEMA.DataType)}
        for dt_sub in source.transitive_subjects(RDFS.subClassOf, SCHEMA.DataType):
            if isinstance(dt_sub, URIRef):
                datatypes.add(dt_sub)
        for dt_inst in source.subjects(RDF.type, SCHEMA.DataType):
            if isinstance(dt_inst, URIRef):
                datatypes.add(dt_inst)
                datatypes.update(
                    dt_sub
                    for dt_sub in source.transitive_subjects(RDFS.subClassOf, dt_inst)
                    if isinstance(dt_sub, URIRef)
                )

        return shapes, datatypes, domain_includes, range_includes, subclass_of

    def _ancestors(self, shape: URIRef) -> list[URIRef]:
        if shape not in self._ancestor_cache:
            _, _, _, _, subclass_of = self._index
            seen: set[URIRef] = set()
            stack = list(subclass_of.get(shape, ()))
            while stack:
                cur = stack.pop()
                if cur != shape and cur not in seen:
                    seen.add(cur)
                    stack.extend(subclass_of.get(cur, ()))
            self._ancestor_cache[shape] = sorted(seen, key=str)
        return self._ancestor_cache[shape]

    def _structured_datatype_subs(
        self,
    ) -> tuple[set[URIRef], dict[URIRef, list[URIRef]]]:
        _, datatypes, domain_includes, _, _ = self._index
        structured = {s for s in datatypes if domain_includes.get(s)}
        subs: dict[URIRef, list[URIRef]] = defaultdict(list)
        for sub in sorted(structured, key=str):
            for anc in self._ancestors(sub):
                if anc in datatypes:
                    subs[anc].append(sub)
        return structured, subs

    def shex(self) -> str:
        shapes, datatypes, domain_includes, range_includes, subclass_of = self._index

        def shex_prop(prop: URIRef) -> dict[str, Any]:
            node: dict[str, Any] = {
                "type": "TripleConstraint",
                "predicate": prop,
                "min": 0,
                "max": -1,
            }
            prop_range = sorted(
                (_shape_uri(x) for x in range_includes.get(prop, ()) if x in SCHEMA),
                key=str,
            )
            if len(prop_range) == 1:
                node["valueExpr"] = prop_range[0]
            elif prop_range:
                node["valueExpr"] = {"type": "ShapeOr", "shapeExprs": prop_range}
            return node

        ext_parents = {
            k: [x for x in v if x in SCHEMA and x not in datatypes]
            for k, v in subclass_of.items()
        }

        def ext_ancestors(term: URIRef) -> set[URIRef]:
            seen: set[URIRef] = set()
            stack = list(ext_parents.get(term, ()))
            while stack:
                cur = stack.pop()
                if cur != term and cur not in seen:
                    seen.add(cur)
                    stack.extend(ext_parents.get(cur, ()))
            return seen

        def _object_shape(shape: URIRef) -> dict[str, Any]:
            props = domain_includes.get(shape, ())
            allowed_types = sorted([*ext_ancestors(shape), shape], key=str)
            type_expr: dict[str, Any] = {
                "type": "TripleConstraint",
                "predicate": RDF.type,
                "valueExpr": {"type": "NodeConstraint", "values": allowed_types},
            }
            expr: dict[str, Any] = {
                "type": "Shape",
                "expression": (
                    {
                        "type": "EachOf",
                        "expressions": [
                            type_expr,
                            *(shex_prop(p) for p in props),
                        ],
                    }
                    if props
                    else type_expr
                ),
                "extra": [RDF.type],
            }
            if parents := sorted(
                (_shape_uri(x) for x in ext_parents.get(shape, ())),
                key=str,
            ):
                expr["extends"] = parents
            return expr

        structured_datatypes, structured_subs = self._structured_datatype_subs()

        def shex_shape(shape: URIRef) -> dict[str, Any]:
            if shape in datatypes:
                lit_expr: dict[str, Any] = {
                    "type": "NodeConstraint",
                    "nodeKind": "literal",
                }
                if shape in structured_datatypes:
                    expr: dict[str, Any] = {
                        "type": "ShapeOr",
                        "shapeExprs": [lit_expr, _object_shape(shape)],
                    }
                elif subs := structured_subs.get(shape):
                    expr = {
                        "type": "ShapeOr",
                        "shapeExprs": [lit_expr, *(_shape_uri(s) for s in subs)],
                    }
                else:
                    expr = lit_expr
            else:
                expr = _object_shape(shape)

            return {"type": "ShapeDecl", "id": _shape_uri(shape), "shapeExpr": expr}

        return json.dumps(
            sort_dict({"type": "Schema", "shapes": [shex_shape(s) for s in shapes]})
        )

    def shacl(self) -> str:
        shapes, datatypes, domain_includes, range_includes, _ = self._index
        valid_text = _shape_uri(URIRef(SCHEMA.Text))

        dest = Graph(bind_namespaces="none")
        dest.bind("sh", SHACL)
        dest.bind("schema", SCHEMA)
        dest.bind("", BASE)

        _, structured_subs = self._structured_datatype_subs()

        for shape in shapes:
            node = _shape_uri(shape)
            dest.add((node, RDF.type, SHACL.NodeShape))
            dest.add((node, SHACL.targetClass, shape))
            props = domain_includes.get(shape, ())
            if shape in datatypes and not props:
                if subs := structured_subs.get(shape):
                    or_node = _bnode("or", shape, SHACL.nodeKind)
                    or_collection = Collection(dest, or_node)
                    dest.add((node, SHACL["or"], or_node))
                    lit_node = _bnode("t", shape, SHACL.nodeKind, SHACL.IRIOrLiteral)
                    dest.add((lit_node, SHACL.nodeKind, SHACL.IRIOrLiteral))
                    or_collection.append(lit_node)
                    for sub in subs:
                        sub_node = _bnode("t", shape, SHACL.nodeKind, sub)
                        dest.add((sub_node, SHACL["class"], sub))
                        or_collection.append(sub_node)
                else:
                    dest.add((node, SHACL.nodeKind, SHACL.IRIOrLiteral))
                continue

            if shape not in datatypes:
                dest.add((node, SHACL.nodeKind, SHACL.BlankNodeOrIRI))
            for prop in props:
                prop_node = _bnode("prop", shape, prop)
                dest.add((node, SHACL.property, prop_node))
                dest.add((prop_node, SHACL.path, prop))
                # Schema.org allows Text on every property ("Role or Text" pattern).
                prop_range = sorted(
                    {
                        *(
                            _shape_uri(x)
                            for x in range_includes.get(prop, ())
                            if x in SCHEMA
                        ),
                        valid_text,
                    },
                    key=str,
                )

                if len(prop_range) > 1:
                    or_node = _bnode("or", shape, prop)
                    or_collection = Collection(dest, or_node)
                    dest.add((prop_node, SHACL["or"], or_node))
                    for range_shape in prop_range:
                        t = _bnode("t", shape, prop, range_shape=range_shape)
                        dest.add((t, SHACL.node, range_shape))
                        or_collection.append(t)
                else:
                    dest.add((prop_node, SHACL.node, prop_range[0]))

        for prefix, ns in self.graph.namespaces():
            if prefix and str(prefix) != "schema":
                dest.bind(prefix, ns)

        return str(dest.serialize(format="turtle", sort_keys=True))

    def subclasses(self) -> str:
        subclasses = Graph(bind_namespaces="none")
        subclasses.bind("schema", SCHEMA)
        subclasses.bind("rdfs", RDFS)
        for s, p, o in sorted(
            self.http_graph.triples((None, RDFS.subClassOf, None)),
            key=lambda t: (str(t[0]), str(t[1]), str(t[2])),
        ):
            subclasses.add((s, p, o))

        log.info("Canonicalizing subclasses graph (%d)", len(subclasses))
        ns_mgr = subclasses.namespace_manager
        subclasses = to_canonical_graph(subclasses)
        subclasses.namespace_manager = ns_mgr
        return str(subclasses.serialize(format="turtle", sort_keys=True))
