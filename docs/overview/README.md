# Basic Formal Ontology (BFO) 2020 at a glance

![Basic Formal Ontology (BFO) 2020 overview: Entity; Continuants; Continuants in detail; Occurrents](overview.svg)

Drawn from BFO 2020, release 2024-01-29. Counts include imported terms where the release contains them.

## What is inside

| Layer | Parts |
| --- | --- |
| Entity | Continuant (1), Occurrent (1) |
| Continuants | Independent continuant (1), Specifically dependent continuant (1), Generically dependent continuant (1) |
| Continuants in detail | Material entity (4), Immaterial entity (11), Quality (2), Realizable entity (4) |
| Occurrents | Process (2), Process boundary (1), Temporal region (5), Spatiotemporal region (1) |

## Relationships on the map

- Independent continuant → `bearer of` → Specifically dependent continuant
- Generically dependent continuant → `participates in` → Process
- Material entity → `has continuant part` → Immaterial entity
- Material entity → `environs` → Process
- Process boundary → `temporal part of` → Process
- Independent continuant → `is carrier of` → Generically dependent continuant
- Independent continuant → `participates in` → Process
- Specifically dependent continuant → `concretizes` → Generically dependent continuant
- Material entity → `material basis of` → Realizable entity
- Immaterial entity → `environs` → Process boundary

## Try a query

This lists the largest class families. It works in any SPARQL 1.1 tool.

```sparql
# The classes with the most direct subclasses: a quick way to see how an ontology is organized.
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?children (SAMPLE(STR(?l)) AS ?label) ?class WHERE {
  { SELECT ?class (COUNT(DISTINCT ?child) AS ?children) WHERE {
      ?child rdfs:subClassOf ?class FILTER(isIRI(?class) && isIRI(?child))
    } GROUP BY ?class ORDER BY DESC(?children) LIMIT 12 }
  OPTIONAL { ?class rdfs:label|skos:prefLabel ?l FILTER(LANG(?l) = "" || LANGMATCHES(LANG(?l), "en")) }
} GROUP BY ?class ?children ORDER BY DESC(?children) ?class
```

## Browse the graph

[`webvowl/`](webvowl/) holds a static [WebVOWL](https://github.com/VisualDataWeb/WebVOWL) graph of the main terms. It needs no server code. From the repository root:

```bash
python -m http.server -d docs/overview/webvowl 8000
```

Then open <http://localhost:8000>. It also works as it is on GitHub Pages. WebVOWL keeps its MIT license.
