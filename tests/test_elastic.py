"""Query auto-fixes applied before a query is sent to Elasticsearch."""

import pytest
from mcp.server.fastmcp.exceptions import FastMCPError

from helpers.elastic import es_fix_query


def test_size_is_capped():
    assert es_fix_query({"size": 500, "query": {"match_all": {}}})["size"] == 20


def test_size_misplaced_in_aggs_is_moved_to_the_root():
    fixed = es_fix_query({"query": {"match_all": {}}, "aggs": {"size": 0, "by_year": {"terms": {"field": "year"}}}})
    assert fixed["size"] == 0
    assert "size" not in fixed["aggs"]


def test_exact_clauses_in_must_are_moved_to_filter():
    query = {"query": {"bool": {"must": [{"term": {"year": 2024}}, {"match": {"title": "climate"}}]}}}
    bool_clause = es_fix_query(query)["query"]["bool"]
    assert bool_clause["filter"] == [{"term": {"year": 2024}}]
    assert bool_clause["must"] == [{"match": {"title": "climate"}}]


def test_empty_bool_arrays_are_removed():
    query = {"query": {"bool": {"must": [], "filter": [{"term": {"year": 2024}}]}}}
    assert es_fix_query(query)["query"]["bool"] == {"filter": [{"term": {"year": 2024}}]}


def test_source_is_dropped_for_aggregation_only_queries():
    assert "_source" not in es_fix_query({"size": 0, "_source": ["id"], "query": {"match_all": {}}})


def test_the_input_is_not_mutated():
    query = {"size": 500, "query": {"match_all": {}}}
    es_fix_query(query)
    assert query["size"] == 500


@pytest.mark.parametrize(
    ("clause", "value"),
    [
        ("term", "t6Cq5"),
        ("terms", ["t6Cq5", "other"]),
        ("prefix", {"value": "t6"}),
        ("wildcard", {"value": "t6*"}),
    ],
)
def test_keyword_clauses_in_nested_filters_are_rewritten(clause, value):
    query = {"query": {"bool": {"filter": [{clause: {"affiliations.id": value}}]}}}
    report = {}
    fixed = es_fix_query(query, report, {"affiliations.id"})
    assert fixed["query"]["bool"]["filter"] == [{clause: {"affiliations.id.keyword": value}}]
    assert report == {"fixed": {"term_on_text": ["affiliations.id"]}}
    assert query["query"]["bool"]["filter"] == [{clause: {"affiliations.id": value}}]


def test_keyword_fix_leaves_other_fields_and_existing_keyword_paths_untouched():
    query = {"query": {"bool": {"filter": [
        {"term": {"year": 2024}},
        {"term": {"title.keyword": "example"}},
        {"match": {"title": {"query": "example", "term": {"title": "literal"}}}},
    ]}}}
    report = {}
    assert es_fix_query(query, report, {"title"}) == query
    assert report == {}


def test_keyword_fix_handles_aggregation_filters_without_changing_terms_aggregations():
    query = {"aggs": {
        "by_title": {"terms": {"field": "title", "size": 5}},
        "filtered": {
            "filter": {"term": {"title": "example"}},
            "aggs": {"groups": {"filters": {"filters": {"term": {"prefix": {"title": "ex"}}}}}},
        },
    }}
    report = {}
    fixed = es_fix_query(query, report, {"title", "size"})
    assert fixed["aggs"]["by_title"]["terms"] == {"field": "title", "size": 5}
    assert fixed["aggs"]["filtered"]["filter"] == {"term": {"title.keyword": "example"}}
    assert fixed["aggs"]["filtered"]["aggs"]["groups"]["filters"]["filters"]["term"] == {
        "prefix": {"title.keyword": "ex"}
    }
    assert report == {"fixed": {"term_on_text": ["title", "title"]}}


def test_keyword_fix_rejects_duplicate_target_instead_of_overwriting():
    query = {"query": {"terms": {"title": ["one"], "title.keyword": ["two"]}}}
    with pytest.raises(FastMCPError, match="duplicate_field"):
        es_fix_query(query, keyword_fields={"title"})
