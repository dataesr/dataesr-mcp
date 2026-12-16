"""/scanr: schema discovery, entity resolution, searches and aggregations against a mocked Elasticsearch."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools.scanr import resolve, schema
from tools.scanr.search import MAX_RESPONSE_CHARS
from tools.scanr.registry import INDEXES

SCHEMA_YAML = """
_meta:
  description: Scientific publications
fields:
  id:
    type: keyword
    primary: true
  title.default:
    type: text
    has_keyword: true
    primary: true
    description: Publication title
    cross_index: scanr-projects.title.default
    ai_suggestion:
      notes: Use the title for free-text matching.
      examples: [Climate change]
  year:
    type: integer
    primary: true
    description: Publication year
  authors.name:
    type: keyword
    description: Author name
  internal_hash:
    type: text
    has_keyword: true
    exclude: true
resolve:
  search_fields: [title.default]
  source_fields: [id, title.default]
"""

SEARCH_RESPONSE = {
    "hits": {"total": {"value": 2}, "hits": [{"_source": {"id": "doi10.1/a"}}, {"_source": {"id": "doi10.1/b"}}]},
    "aggregations": {"values": {"buckets": [{"key": 2024, "doc_count": 2}], "sum_other_doc_count": 0}},
}


@pytest.fixture
def es(upstream):
    """Mock the schema file and the scanr-publications Elasticsearch index."""
    upstream.get("https://schemas.test/scanr-publications.yaml").respond(text=SCHEMA_YAML)
    return upstream.post("https://es.test/scanr-publications/_search").respond(json=SEARCH_RESPONSE)


def sent_body(route) -> dict:
    return json.loads(route.calls.last.request.content)


def test_lists_the_scanr_tools(connect):
    assert set(connect("/scanr").tool_names()) == {
        "scanr_list_indexes",
        "scanr_get_schema",
        "scanr_describe_field",
        "scanr_resolve",
        "scanr_index_search",
        "scanr_field_values",
        "scanr_send_feedback",
    }


def test_send_feedback_logs_structured_report(connect, caplog):
    caplog.set_level("INFO", logger="helpers.metrics")

    result = connect("/scanr").call(
        "scanr_send_feedback",
        {
            "tool": "scanr_index_search",
            "expected": "At least one matching record",
            "observed": "Returned no records despite a known match",
        },
    )

    assert result.data == {"status": "recorded"}
    records = [record for record in caplog.records if record.name == "helpers.metrics"]
    assert len(records) == 1
    assert records[0].message.startswith("tool_feedback ")
    assert json.loads(records[0].message.removeprefix("tool_feedback ")) == {
        "expected": "At least one matching record",
        "observed": "Returned no records despite a known match",
        "reported_tool": "scanr_index_search",
    }


def test_list_indexes_includes_primary_fields_and_counts(connect, upstream):
    for name in INDEXES:
        upstream.get(f"https://schemas.test/{name}.yaml").respond(text=SCHEMA_YAML)
        upstream.post(f"https://es.test/{name}/_search").respond(
            json={"hits": {"total": {"value": 42}, "hits": []}}
        )
    result = connect("/scanr").call("scanr_list_indexes", {}).data
    assert len(result["indexes"]) == len(INDEXES)
    publication = next(item for item in result["indexes"] if item["index"] == "scanr-publications")
    assert publication["doc_count"] == 42
    assert "title.default" in publication["primary_fields"]


def test_get_schema_hides_excluded_fields_and_gives_aggregation_paths(connect, es):
    result = connect("/scanr").call("scanr_get_schema", {"index": "scanr-publications"}).data
    fields = result["fields"]
    assert "internal_hash" not in fields
    assert fields["title.default"]["aggregation_field"] == "title.default.keyword"
    assert fields["year"] == {
        "type": "integer",
        "aggregation_field": "year",
        "description": "Publication year",
    }


def test_get_schema_secondary_filter_excludes_primary_fields(connect, es):
    result = connect("/scanr").call("scanr_get_schema", {"index": "scanr-publications", "schema_filter": "secondary"}).data
    assert set(result["fields"]) == {"authors.name"}


def test_get_schema_can_search_prefix_and_paginate(connect, es):
    first = connect("/scanr").call(
        "scanr_get_schema",
        {"index": "scanr-publications", "schema_filter": "all", "search": "author", "prefix": "authors.*", "limit": 1},
    ).data
    assert list(first["fields"]) == ["authors.name"]
    assert first["fields"]["authors.name"]["description"] == "Author name"
    second = connect("/scanr").call(
        "scanr_get_schema",
        {"index": "scanr-publications", "schema_filter": "all", "prefix": "authors.*", "limit": 1, "offset": 1},
    ).data
    assert second["fields"] == {}


def test_describe_field_returns_full_metadata_and_suggests_unknown(connect, es):
    described = connect("/scanr").call("scanr_describe_field", {"index": "scanr-publications", "field": "title.default"}).data
    assert described["description"] == "Publication title"
    assert described["aggregation_field"] == "title.default.keyword"
    assert described["notes"] == "Use the title for free-text matching."
    assert described["cross_index"] == "scanr-projects.title.default"
    assert described["examples"] == ["Climate change"]
    missing = connect("/scanr").call("scanr_describe_field", {"index": "scanr-publications", "field": "titel.default"})
    assert missing.is_error
    assert "title.default" in missing.text


def test_index_search_returns_total_and_hits(connect, es):
    query = {"query": {"match": {"title.default": "climate"}}, "_source": ["id"]}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query}).data
    assert result["total"] == 2
    assert [hit["id"] for hit in result["hits"]] == ["doi10.1/a", "doi10.1/b"]
    assert es.calls.last.request.headers["authorization"] == "es-key"


def test_tool_metrics_log_zero_hits_and_clamps_without_query_text(connect, es, caplog):
    es.respond(json={"took": 7, "hits": {"total": {"value": 0}, "hits": []}})
    caplog.set_level("INFO", logger="server.tool_metrics")

    result = connect("/scanr").call(
        "scanr_index_search",
        {
            "index": "scanr-publications",
            "search_query": {
                "query": {"match": {"title.default": "sensitive query text"}},
                "size": 500,
            },
        },
    )

    assert not result.is_error
    records = [record for record in caplog.records if record.name == "server.tool_metrics"]
    assert len(records) == 1
    assert records[0].message.startswith("tool_metrics ")
    assert "sensitive query text" not in records[0].message
    metrics = json.loads(records[0].message.removeprefix("tool_metrics "))
    assert metrics["tool"] == "scanr_index_search"
    assert metrics["es_took_ms"] == 7
    assert metrics["hit_count"] == 0
    assert metrics["zero_hits"] is True
    assert metrics["clamped_keys"] == ["size_capped_from"]
    assert metrics["error_code"] is None


def test_tool_metrics_log_error_code(connect, es, caplog):
    es.respond(400, json={"error": {"type": "parsing_exception", "reason": "bad clause"}})
    caplog.set_level("INFO", logger="server.tool_metrics")

    result = connect("/scanr").call(
        "scanr_index_search",
        {"index": "scanr-publications", "search_query": {"query": {"match_all": {}}}},
    )

    assert result.is_error
    records = [record for record in caplog.records if record.name == "server.tool_metrics"]
    assert len(records) == 1
    metrics = json.loads(records[0].message.removeprefix("tool_metrics "))
    assert metrics["tool"] == "scanr_index_search"
    assert metrics["error_code"] == "parsing_exception"
    assert metrics["es_took_ms"] is None
    assert metrics["hit_count"] is None
    assert metrics["zero_hits"] is None


def test_index_search_preserves_histogram_and_terms_bucket_order(connect, es):
    histogram = [{"key": 2020.0, "doc_count": 1}, {"key": 2021.0, "doc_count": 5}]
    terms = [{"key": 2021, "doc_count": 5}, {"key": 2020, "doc_count": 1}]
    es.respond(json={"aggregations": {"per_year": {"buckets": histogram}, "top_years": {"buckets": terms}}})
    aggs = {
        "per_year": {"histogram": {"field": "year", "interval": 1}},
        "top_years": {"terms": {"field": "year", "size": 2}},
    }
    result = connect("/scanr").call(
        "scanr_index_search", {"index": "scanr-publications", "search_query": {"size": 0, "aggs": aggs}}
    )
    assert not result.is_error
    assert sent_body(es)["aggs"] == aggs
    assert result.data["aggregations"]["per_year"]["buckets"] == histogram
    assert result.data["aggregations"]["top_years"]["buckets"] == terms


def test_index_search_fixes_keyword_filter_and_reports_it(connect, upstream):
    schema_with_affiliation = SCHEMA_YAML.replace(
        "  year:\n", "  affiliations.id:\n    type: text\n    has_keyword: true\n  year:\n"
    )
    upstream.get("https://schemas.test/scanr-publications.yaml").respond(text=schema_with_affiliation)
    es = upstream.post("https://es.test/scanr-publications/_search").respond(
        json={"hits": {"total": {"value": 201000, "relation": "eq"}, "hits": []}}
    )
    query = {"query": {"term": {"affiliations.id": "t6Cq5"}}, "size": 0}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query}).data
    assert result["total"] == 201000
    assert result["clamped"]["fixed"]["term_on_text"] == ["affiliations.id"]
    assert sent_body(es)["query"] == {"term": {"affiliations.id.keyword": "t6Cq5"}}


def test_keyword_fields_exclude_hidden_fields(connect, es):
    query = {"query": {"term": {"internal_hash": "value"}}}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query})
    assert result.is_error
    assert not es.called
    assert asyncio.run(schema.index_keyword_fields("scanr-publications")) == {"title.default"}


def test_index_search_requests_exact_total_by_default(connect, es):
    es.respond(json={"hits": {"total": {"value": 23552, "relation": "eq"}, "hits": []}})
    query = {"query": {"match": {"title.default": "climate"}}, "size": 0}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query}).data
    assert result["total"] == 23552
    assert result["total_relation"] == "eq"
    assert sent_body(es)["track_total_hits"] is True
    assert sent_body(es)["timeout"] == "10s"
    assert "track_total_hits" not in query


@pytest.mark.parametrize(("threshold", "relation"), [(100, "gte"), (30000, "eq"), (False, None)])
def test_index_search_preserves_total_hits_setting(connect, es, threshold, relation):
    total = {"value": 100, "relation": relation} if relation else 100
    es.respond(json={"hits": {"total": total, "hits": []}})
    query = {"query": {"match_all": {}}, "size": 0, "track_total_hits": threshold}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query}).data
    assert sent_body(es)["track_total_hits"] == threshold
    if relation:
        assert result["total_relation"] == relation
    else:
        assert "total_relation" not in result


def test_index_search_size_is_capped_at_50(connect, es):
    query = {"query": {"match_all": {}}, "size": 500}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query}).data
    assert sent_body(es)["size"] == 20
    assert result["clamped"]["size_capped_from"] == 500


def test_index_search_defaults_source_to_primary_fields(connect, es):
    connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": {"query": {"match_all": {}}}})
    assert sent_body(es)["_source"] == ["id", "title.default", "year"]


def test_deep_paging_is_rejected_before_searching(connect, es):
    query = {"query": {"match_all": {}}, "from": 1000, "size": 20}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query})
    assert result.is_error
    assert not es.called


def test_scripts_are_rejected_before_searching(connect, es):
    query = {"query": {"match_all": {}}, "script_fields": {"x": {"script": {"source": "1"}}}}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query})
    assert result.is_error
    assert not es.called


def test_stale_schema_is_served_when_refresh_fails(connect, upstream, monkeypatch):
    monkeypatch.setattr(schema, "SCHEMA_TTL", 0)
    route = upstream.get("https://schemas.test/scanr-publications.yaml").respond(text=SCHEMA_YAML)
    session = connect("/scanr")
    assert not session.call("scanr_get_schema", {"index": "scanr-publications"}).is_error
    route.respond(500)
    result = session.call("scanr_get_schema", {"index": "scanr-publications"})
    assert not result.is_error
    assert "title.default" in result.data["fields"]


def test_resolve_returns_candidates(connect, es):
    es.respond(json={"hits": {"hits": [{"_source": {"id": "p1", "title": {"default": "Open science"}}}]}})
    result = connect("/scanr").call("scanr_resolve", {"index": "scanr-publications", "resolve_query": "open science"}).data
    assert result["candidates"][0]["id"] == "p1"
    assert sent_body(es)["query"]["multi_match"] == {"query": "open science", "fields": ["title.default"]}


def test_resolve_uses_schema_aware_search(connect, es, monkeypatch):
    mock_search = AsyncMock(return_value=({"hits": {"hits": []}}, {}))
    monkeypatch.setattr(resolve, "scanr_es_search", mock_search)
    result = connect("/scanr").call("scanr_resolve", {"index": "scanr-publications", "resolve_query": "science"})
    assert not result.is_error
    assert mock_search.await_args.args == ("scanr-publications", {
        "query": {"multi_match": {"query": "science", "fields": ["title.default"]}},
        "_source": ["id", "title.default"],
        "size": 5,
    })


def test_field_values_uses_the_schema_aggregation_field(connect, es):
    result = connect("/scanr").call("scanr_field_values", {"index": "scanr-publications", "values_field": "title.default", "values_limit": 5}).data
    assert result["aggregation_field"] == "title.default.keyword"
    assert result["buckets"] == [{"key": 2024, "doc_count": 2}]
    assert sent_body(es)["aggs"]["values"]["terms"] == {"field": "title.default.keyword", "size": 5}


@pytest.mark.parametrize(("field", "mode"), [("title.default", "values"), ("year", "stats")])
def test_field_values_fixes_keyword_filters(connect, es, field, mode):
    result = connect("/scanr").call(
        "scanr_field_values",
        {
            "index": "scanr-publications",
            "values_field": field,
            "mode": mode,
            "values_filter": {"term": {"title.default": "climate"}},
        },
    ).data
    assert sent_body(es)["query"] == {"term": {"title.default.keyword": "climate"}}
    assert result["clamped"]["fixed"]["term_on_text"] == ["title.default"]


def test_field_values_contains_and_prefix_are_applied_to_buckets(connect, es):
    es.respond(json=SEARCH_RESPONSE)
    result = connect("/scanr").call(
        "scanr_field_values",
        {"index": "scanr-publications", "values_field": "title.default", "contains": "a.b"},
    )
    if result.is_error:
        raise AssertionError(f"Tool failed: {result.text}")
    assert sent_body(es)["aggs"]["values"]["terms"]["include"] == ".*a\\.b.*"


def test_field_values_supports_numeric_stats(connect, es):
    es.respond(json={"aggregations": {"stats": {"count": 2, "min": 2023, "max": 2024, "avg": 2023.5, "sum": 4047}}})
    result = connect("/scanr").call(
        "scanr_field_values",
        {"index": "scanr-publications", "values_field": "year", "mode": "stats"},
    ).data
    assert result["stats"]["avg"] == 2023.5
    assert sent_body(es)["aggs"]["stats"]["stats"]["field"] == "year"


def test_large_aggregations_are_truncated_to_the_response_budget(connect, es):
    es.respond(
        json={
            "hits": {"total": {"value": 0}, "hits": []},
            "aggregations": {"values": {"buckets": [{"key": "x" * 1000, "doc_count": 1} for _ in range(300)]}},
        }
    )
    result = connect("/scanr").call(
        "scanr_index_search",
        {"index": "scanr-publications", "search_query": {"size": 0, "query": {"match_all": {}}}},
    ).data
    assert result["truncated"] is True
    assert len(json.dumps(result, ensure_ascii=False)) <= MAX_RESPONSE_CHARS


def test_large_field_values_are_truncated_to_the_response_budget(connect, es):
    es.respond(
        json={
            "aggregations": {
                "values": {
                    "buckets": [{"key": "x" * 1000, "doc_count": 1} for _ in range(300)],
                    "sum_other_doc_count": 0,
                }
            }
        }
    )
    result = connect("/scanr").call(
        "scanr_field_values",
        {"index": "scanr-publications", "values_field": "title.default"},
    ).data
    assert result["truncated"] is True
    assert len(json.dumps(result, ensure_ascii=False)) <= MAX_RESPONSE_CHARS


def test_field_values_rejects_a_field_outside_the_schema(connect, es):
    result = connect("/scanr").call("scanr_field_values", {"index": "scanr-publications", "values_field": "internal_hash"})
    assert result.is_error
    assert "not available" in result.text


def test_elasticsearch_error_is_reported_with_a_hint(connect, es):
    es.respond(400, json={"error": {"type": "parsing_exception", "reason": "bad clause"}})
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": {"query": {"match_all": {}}}})
    assert result.is_error
    assert "parsing_exception" in result.text
    assert "Check the query structure" in result.text


def test_unknown_field_is_rejected_locally_with_a_suggestion(connect, es):
    query = {"query": {"term": {"titel.default": "x"}}}
    result = connect("/scanr").call("scanr_index_search", {"index": "scanr-publications", "search_query": query})
    assert result.is_error
    assert "title.default" in result.text
    assert not es.called


def test_unknown_index_is_rejected(connect, es):
    result = connect("/scanr").call("scanr_get_schema", {"index": "scanr_publications"})
    assert result.is_error
