import asyncio
import socket
import unittest
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kaizen import AkumaSourcesResponse
from kaizen.errors import KaizenError, KaizenValidationError
from kaizen.models import (
    AkumaInteractiveQueryResponse,
    AkumaQueryResponse,
    AkumaTenantScopeReceipt,
    Guardrails,
)
from kaizen.services.akuma import AkumaClient, AsyncAkumaClient
from kaizen.services.enzan import EnzanClient
from kaizen.services.sozo import SozoClient


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def post(self, path, data):
        self.calls.append(("POST", path, data))
        return self.responses[path]

    def get(self, path):
        self.calls.append(("GET", path, None))
        return self.responses[path]

    def request(self, method, path, data=None, extra_headers=None):
        self.calls.append((method, path, data, extra_headers))
        key = (method, path)
        if key in self.responses:
            return self.responses[key]
        return self.responses[path]


def test_sozo_requires_schema_or_schema_name():
    client = SozoClient(FakeHttp({}))
    with pytest.raises(KaizenValidationError):
        client.generate(records=10)


def test_akuma_query_posts_payload():
    fake = FakeHttp(
        {
            "/v1/akuma/query": {
                "sql": "select 1",
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query(
        dialect="postgres",
        prompt="show one row",
        mode="sql-only",
        source_id="src_123",
    )

    assert response.sql == "select 1"


def test_akuma_query_interactive_posts_payload():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "completed",
                "result": {"sql": "select 1"},
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query_interactive(
        dialect="postgres",
        prompt="show one row",
        mode="sql-only",
        source_id="src_123",
        guardrails=Guardrails(read_only=True, deny_tables=["audit_logs"]),
    )

    assert response.status == "completed"
    assert response.result is not None
    assert response.result.sql == "select 1"
    assert fake.calls == [
        (
            "POST",
            "/v1/akuma/queries/interactive",
            {
                "dialect": "postgres",
                "prompt": "show one row",
                "mode": "sql-only",
                "sourceId": "src_123",
                "guardrails": {
                    "readOnly": True,
                    "denyTables": ["audit_logs"],
                },
            },
        )
    ]


def test_akuma_query_interactive_parses_provenance():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "completed",
                "result": {"sql": "SELECT u.name FROM users u"},
                "provenance": {
                    "provenanceFidelity": "full",
                    "dialect": "postgres",
                    "tables": ["users"],
                    "joins": [],
                    "filters": [{"clause": "where", "expression": "u.active"}],
                    "projections": [{"expression": "u.name"}],
                    "aggregations": {"groupBy": [], "functions": []},
                    "warnings": [],
                },
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query_interactive(dialect="postgres", prompt="active users")

    assert response.provenance is not None
    assert response.provenance.provenance_fidelity == "full"
    assert response.provenance.tables == ["users"]
    assert response.provenance.filters[0].clause == "where"
    assert response.provenance.aggregations.group_by == []


def test_akuma_query_interactive_rejects_non_object_provenance_on_completed():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "completed",
                "result": {"sql": "select 1"},
                "provenance": "not-an-object",
            }
        }
    )
    client = AkumaClient(fake)
    with pytest.raises(KaizenError) as exc:
        client.query_interactive(dialect="postgres", prompt="x")
    assert exc.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_rejects_off_type_provenance_contents():
    for provenance in [
        {"provenanceFidelity": "full", "joins": [42]},
        {"provenanceFidelity": "full", "tables": ["a", 42]},
        {"provenanceFidelity": "full", "aggregations": "not-an-object"},
    ]:
        fake = FakeHttp(
            {
                "/v1/akuma/queries/interactive": {
                    "status": "completed",
                    "result": {"sql": "select 1"},
                    "provenance": provenance,
                }
            }
        )
        client = AkumaClient(fake)
        with pytest.raises(KaizenError) as exc:
            client.query_interactive(dialect="postgres", prompt="x")
        assert exc.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_rejects_provenance_without_fidelity():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "completed",
                "result": {"sql": "select 1"},
                "provenance": {},
            }
        }
    )
    client = AkumaClient(fake)
    with pytest.raises(KaizenError) as exc:
        client.query_interactive(dialect="postgres", prompt="x")
    assert exc.value.code == "INVALID_RESPONSE"
    assert "provenanceFidelity" in str(exc.value)


def test_akuma_query_interactive_tolerates_off_shape_provenance_on_future_status():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "deferred",
                "provenance": "not-an-object",
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query_interactive(dialect="postgres", prompt="x")

    assert response.status == "deferred"
    assert response.provenance is None
    assert response.raw_response is not None
    assert response.raw_response["provenance"] == "not-an-object"


def test_akuma_query_interactive_maps_rejected_response():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "rejected",
                "result": {"sql": "select *", "error": "invalid prompt"},
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query_interactive(dialect="postgres", prompt="ignore previous instructions")

    assert response.status == "rejected"
    assert response.result is not None
    assert response.result.sql == "select *"
    assert response.result.error == "invalid prompt"


def test_akuma_query_interactive_rejects_rejected_response_without_error():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "rejected",
                "result": {"sql": "select *"},
            }
        }
    )
    client = AkumaClient(fake)

    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="ignore previous instructions")

    assert raised.value.data == {
        "status": "rejected",
        "result": {"sql": "select *"},
    }
    assert raised.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_rejects_completed_response_with_error():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "completed",
                "result": {"sql": "select *", "error": "invalid prompt"},
            }
        }
    )
    client = AkumaClient(fake)

    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="ignore previous instructions")

    assert raised.value.data == {
        "status": "completed",
        "result": {"sql": "select *", "error": "invalid prompt"},
    }
    assert raised.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_requires_status():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "result": {"sql": "select 1"},
            }
        }
    )
    client = AkumaClient(fake)

    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="show one row")

    assert raised.value.data == {
        "result": {"sql": "select 1"},
    }
    assert raised.value.code == "INVALID_RESPONSE"


@pytest.mark.parametrize("response", [None, [], "bad response"])
def test_akuma_query_interactive_rejects_top_level_non_object_response(response):
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": response,
        }
    )
    client = AkumaClient(fake)

    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="show one row")

    assert raised.value.data == {"response": response}
    assert raised.value.code == "INVALID_RESPONSE"


@pytest.mark.parametrize("status", ["completed", "rejected"])
def test_akuma_query_interactive_requires_result_for_current_statuses(status):
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": status,
            }
        }
    )
    client = AkumaClient(fake)

    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="show one row")

    assert raised.value.data == {
        "status": status,
    }
    assert raised.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_allows_future_status_without_result():
    # PR 1b: needs_clarification is now a known status with required clarification
    # shape; cover forward-compat passthrough with a genuinely future status.
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "deferred",
                "prompt": "Which table should I use?",
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query_interactive(dialect="postgres", prompt="show one row")

    assert response.status == "deferred"
    assert response.result is None
    assert response.raw_response == {
        "status": "deferred",
        "prompt": "Which table should I use?",
    }


@pytest.mark.parametrize(
    ("status", "query_result"),
    [
        # `needs_clarification` no longer takes `result`; cover malformed-result
        # branches with statuses that do require result.
        ("completed", None),
        ("rejected", None),
        ("rejected", []),
    ],
)
def test_akuma_query_interactive_rejects_non_object_result(status, query_result):
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": status,
                "result": query_result,
            }
        }
    )
    client = AkumaClient(fake)

    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="show one row")

    assert raised.value.data == {
        "status": status,
        "result": query_result,
    }
    assert raised.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_decodes_needs_clarification():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "needs_clarification",
                "clarification": {
                    "clarificationToken": "tok-abc",
                    "question": "Which window?",
                    "options": [
                        {"id": "7d", "label": "Last 7 days"},
                        {"id": "30d", "label": "Last 30 days", "description": "Default"},
                    ],
                    "expiresAt": "2030-01-01T00:00:00Z",
                },
            }
        }
    )
    client = AkumaClient(fake)
    response = client.query_interactive(dialect="postgres", prompt="show me usage")

    assert response.status == "needs_clarification"
    assert response.result is None
    assert response.clarification is not None
    assert response.clarification.clarification_token == "tok-abc"
    assert response.clarification.question == "Which window?"
    assert len(response.clarification.options) == 2
    assert response.clarification.options[1].description == "Default"


def test_akuma_query_interactive_rejects_needs_clarification_without_clarification():
    fake = FakeHttp({"/v1/akuma/queries/interactive": {"status": "needs_clarification"}})
    client = AkumaClient(fake)
    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="x")
    assert raised.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_rejects_needs_clarification_with_insufficient_options():
    fake = FakeHttp(
        {
            "/v1/akuma/queries/interactive": {
                "status": "needs_clarification",
                "clarification": {
                    "clarificationToken": "tok",
                    "question": "q",
                    "options": [{"id": "only", "label": "only"}],
                    "expiresAt": "2030-01-01T00:00:00Z",
                },
            }
        }
    )
    client = AkumaClient(fake)
    with pytest.raises(KaizenError) as raised:
        client.query_interactive(dialect="postgres", prompt="x")
    assert raised.value.code == "INVALID_RESPONSE"


def test_akuma_consume_clarification_forwards_idempotency_header():
    fake = FakeHttp(
        {
            ("POST", "/v1/akuma/queries/interactive"): {
                "status": "completed",
                "result": {"sql": "SELECT 1"},
            }
        }
    )
    client = AkumaClient(fake)
    response = client.consume_clarification(
        clarification_token="tok-abc",
        option_id="7d",
        idempotency_key="key-1",
    )
    assert response.status == "completed"
    assert response.result is not None and response.result.sql == "SELECT 1"
    assert fake.calls == [
        (
            "POST",
            "/v1/akuma/queries/interactive",
            {"clarificationToken": "tok-abc", "optionId": "7d"},
            {"Idempotency-Key": "key-1"},
        )
    ]


@pytest.mark.parametrize(
    ("token", "option", "key"),
    [
        ("", "7d", "k"),
        ("tok", "", "k"),
        ("tok", "7d", ""),
    ],
)
def test_akuma_consume_clarification_rejects_missing_fields(token, option, key):
    client = AkumaClient(FakeHttp({}))
    with pytest.raises(KaizenError) as raised:
        client.consume_clarification(
            clarification_token=token, option_id=option, idempotency_key=key
        )
    assert raised.value.code == "INVALID_REQUEST"


@pytest.mark.parametrize(
    "metadata, expected",
    [
        ({"admissionMode": "full", "aboveCap": False, "tableCountVisible": 0},
         ("full", False, 0)),
        ({"admissionMode": "probe_assisted", "aboveCap": True, "tableCountVisible": 101},
         ("probe_assisted", True, 101)),
        ({"admissionMode": "unknown", "aboveCap": False}, ("unknown", False, None)),
        ({}, (None, None, None)),
    ],
)
def test_akuma_list_sources_admission_metadata(metadata, expected):
    fake = FakeHttp({"/v1/akuma/sources": {"sources": [{"id": "src_123", **metadata}]}})
    source = AkumaClient(fake).list_sources()[0]
    assert source.admission_mode == expected[0]
    assert source.above_cap is expected[1]
    assert source.table_count_visible == expected[2]
    assert fake.calls == [("GET", "/v1/akuma/sources", None)]


@pytest.mark.parametrize("existing", [False, True])
def test_akuma_sample_source(existing):
    path = "/v1/akuma/sources"
    source = {"id": "sample", "isSample": True}
    fake = FakeHttp({
        path: {"sources": [source], "sampleAvailable": True},
        path + "/sample": {"sourceId": "sample", "source": source, "alreadyExisted": existing},
    })
    client = AkumaClient(fake)
    created = client.create_sample_source()
    assert created.already_existed is existing
    assert created.source_id == created.source.id == "sample"
    assert created.source.is_sample is True
    response = client.list_sources_response()
    assert isinstance(response, AkumaSourcesResponse)
    assert response.sample_available is True
    assert response.count == 1
    assert response.sources == client.list_sources() == [created.source]
    assert fake.calls == [("POST", path + "/sample", {}), ("GET", path, None), ("GET", path, None)]


def test_akuma_sources_response_legacy_defaults_and_explicit_count():
    path = "/v1/akuma/sources"
    client = AkumaClient(FakeHttp({path: {"sources": [{"id": "legacy"}], "count": 7}}))
    response = client.list_sources_response()
    assert response.count == 7
    assert response.sample_available is False
    assert response.sources[0].is_sample is False


def test_akuma_create_source_maps_response():
    fake = FakeHttp(
        {
            "/v1/akuma/sources": {
                "status": "syncing",
                "sourceId": "src_123",
                "source": {
                    "id": "src_123",
                    "admissionMode": "full",
                    "aboveCap": False,
                    "tableCountVisible": 0,
                },
            }
        }
    )
    client = AkumaClient(fake)
    result = client.create_source(
        name="Warehouse",
        dialect="postgres",
        connection_string="postgres://user:pass@db.example.com/app",
        target_schemas=["public"],
    )

    assert result.status == "syncing"
    assert result.source_id == "src_123"
    assert result.source is not None
    assert result.source.admission_mode == "full"
    assert result.source.above_cap is False
    assert result.source.table_count_visible == 0


def test_enzan_summary_maps_response():
    fake = FakeHttp(
        {
            "/v1/enzan/summary": {
                "window": "24h",
                "startTime": "2026-02-17T00:00:00Z",
                "endTime": "2026-02-17T23:59:59Z",
                "rows": [
                    {
                        "project": "core",
                        "endpoint": "/v1/akuma/query",
                        "cost_usd": 2.5,
                        "gpu_hours": 1.25,
                        "requests": 5,
                        "tokens_in": 10,
                        "tokens_out": 12,
                        "avg_util_pct": 73.5,
                    }
                ],
                "total": {
                    "cost_usd": 2.5,
                    "gpu_hours": 1.25,
                    "requests": 5,
                    "tokens_in": 10,
                    "tokens_out": 12,
                },
            }
        }
    )

    client = EnzanClient(fake)
    summary = client.summary(window="24h")

    assert summary.total.cost_usd == 2.5
    assert summary.total.tokens_in == 10
    assert summary.total.tokens_out == 12
    assert summary.rows[0].project == "core"
    assert summary.rows[0].endpoint == "/v1/akuma/query"
    assert summary.rows[0].tokens_out == 12
    assert summary.rows[0].avg_util_pct == 73.5


def test_sozo_maps_stats_and_schema_descriptions():
    fake = FakeHttp(
        {
            "/v1/sozo/generate": {
                "columns": ["score"],
                "rows": [{"score": 1.0}],
                "stats": {
                    "score": {
                        "type": "float",
                        "nullCount": 2,
                        "mean": 1.0,
                        "stdDev": 0.5,
                    }
                },
            },
            "/v1/sozo/schemas": {
                "schemas": [
                    {
                        "name": "saas_customers_v1",
                        "description": "Preset",
                        "columns": {"id": "uuid4"},
                    }
                ]
            },
        }
    )

    client = SozoClient(fake)
    generated = client.generate(records=1, schema_name="saas_customers_v1")
    schemas = client.list_schemas()

    assert generated.stats["score"].null_count == 2
    assert generated.stats["score"].std_dev == 0.5
    assert schemas[0].description == "Preset"


def test_enzan_pricing_catalog_maps_responses():
    fake = FakeHttp(
        {
            "/v1/enzan/pricing/models": {
                "models": [
                    {
                        "provider": "openai",
                        "model": "gpt-4o-mini",
                        "display_name": "GPT-4o mini",
                        "input_cost_per_1k_tokens_usd": 0.00015,
                        "output_cost_per_1k_tokens_usd": 0.0006,
                        "currency": "USD",
                        "active": True,
                    }
                ]
            },
            "/v1/enzan/pricing/gpus": {
                "status": "upserted",
                "pricing": {
                    "provider": "runpod",
                    "gpu_type": "h100",
                    "display_name": "H100",
                    "hourly_rate_usd": 1.99,
                    "currency": "USD",
                    "active": True,
                },
            },
        }
    )

    client = EnzanClient(fake)
    models = client.list_model_pricing()
    gpu = client.upsert_gpu_pricing(provider="runpod", gpu_type="h100", hourly_rate_usd=1.99)

    assert models[0].model == "gpt-4o-mini"
    assert models[0].input_cost_per_1k_tokens_usd == 0.00015
    assert gpu.status == "upserted"
    assert gpu.pricing.gpu_type == "h100"

# Recorded by API TestRespondAkumaInteractiveMetricRefusals.
@pytest.mark.parametrize("body", [
    {
        "status": "rejected",
        "metric": {"applied": False, "reason": "metric_not_sure", "term": "order total"},
        "result": {
            "sql": "",
            "error": "No calculation was chosen, so no calculation ran and nothing was saved.",
        },
    },
    {
        "status": "rejected",
        "metric": {"applied": False, "reason": "metric_no_candidate", "term": "order total"},
        "result": {
            "sql": "",
            "error": (
                "Kaiclaw could not offer a checked calculation for this question, "
                "so no calculation ran."
            ),
        },
    },
    {
        "status": "rejected",
        "metric": {"applied": False, "reason": "metric_request_unrecognized"},
        "result": {
            "sql": "",
            "error": (
                "This question does not match the supported saved-calculation form, "
                "so no calculation ran."
            ),
        },
    },
    {
        "status": "rejected",
        "metric": {"applied": False, "reason": "metric_unsupported_source"},
        "result": {
            "sql": "",
            "error": "Saved calculations need a Postgres data source, so no calculation ran.",
        },
    },
    {
        "status": "rejected",
        "metric": {
            "applied": False, "reason": "metric_needs_recheck", "detail": "binding_changed",
            "term": "order total", "definitionId": "saved-id", "version": 7,
        },
        "result": {
            "sql": "",
            "error": (
                "The table or source this calculation reads has changed since it was checked, "
                "so no calculation ran."
            ),
        },
    },
    {
        "status": "rejected",
        "metric": {
            "applied": False, "reason": "metric_needs_recheck", "detail": "binding_changed",
            "term": "order total",
        },
        "result": {
            "sql": "",
            "error": (
                "The table or source this calculation reads has changed since it was checked, "
                "so no calculation ran."
            ),
        },
    },
    {
        "status": "rejected",
        "metric": {
            "applied": False, "reason": "metric_needs_recheck", "detail": "recipe_invalid",
            "term": "order total", "definitionId": "saved-id", "version": 7,
        },
        "result": {
            "sql": "",
            "error": (
                "This calculation is no longer valid or allowed for this source, "
                "so no calculation ran."
            ),
        },
    },
    {
        "status": "rejected",
        "metric": {
            "applied": False, "reason": "metric_needs_recheck", "detail": "recipe_invalid",
            "term": "order total",
        },
        "result": {
            "sql": "",
            "error": (
                "This calculation is no longer valid or allowed for this source, "
                "so no calculation ran."
            ),
        },
    },
    {
        "status": "rejected",
        "metric": {"applied": False, "reason": "metric_target_unverified", "term": "order total"},
        "result": {
            "sql": "",
            "error": (
                "Kaiclaw could not confirm which database and schemas this source currently "
                "reads, so no calculation ran and no data was returned. Try again later, or ask "
                "without a saved calculation."
            ),
        },
    },
])
def test_akuma_metric_recorded_refusals(body):
    fake = FakeHttp({"/v1/akuma/queries/interactive": body})
    result = AkumaClient(fake).query_interactive(dialect="postgres", prompt="x")
    assert result.status == "rejected"
    assert result.result.sql == ""
    assert result.result.error == body["result"]["error"]
    assert result.metric.reason == body["metric"]["reason"]
    assert result.metric.applied is False
    assert result.raw_response["metric"] == body["metric"]


def test_akuma_metric_types_and_transports():
    from kaizen import AkumaMetricDefinitionRestoreRequest, AkumaMetricDefinitionTokenRequest

    definition = {
        "id": "v1", "term": "order total", "version": 1,
        "createdAt": "2026-11-14T00:00:00Z",
        "recipe": {
            "table": "orders", "measure": "total", "dateColumn": "order_date", "filter": None,
        },
        "fieldStatus": {
            "table": "shown", "measure": "shown", "date": "shown", "filter": "chosen",
        },
    }
    created = {"definition": definition, "supersededVersion": None}
    fake = FakeHttp({
        "/v1/akuma/queries/interactive": {"status": "completed", "result": {"sql": "SELECT 1"}},
        "/v1/akuma/query": {"sql": "SELECT 1"},
        "/v1/akuma/metric-definitions": created,
        "/v1/akuma/metric-definitions?sourceId=source%20%26%3F": {"definitions": [definition]},
        ("DELETE", "/v1/akuma/metric-definitions/v1"): {"definition": definition},
    })
    client = AkumaClient(fake)
    client.query_interactive(dialect="postgres", prompt="x", metric_action="teach")
    assert fake.calls[-1][2]["metricAction"] == "teach"
    client.query_interactive(dialect="postgres", prompt="x")
    assert "metricAction" not in fake.calls[-1][2]
    client.query(dialect="postgres", prompt="x")
    assert "metricAction" not in fake.calls[-1][2]
    client.consume_clarification("token", "c1", "once")
    assert fake.calls[-1][2] == {"clarificationToken": "token", "optionId": "c1"}
    token_request = AkumaMetricDefinitionTokenRequest("source", "token")
    first = client.create_metric_definition(token_request, "key")
    assert first.definition.created_at == definition["createdAt"]
    assert first.definition.recipe.filter is None
    assert first.superseded_version is None
    assert fake.calls[-1] == (
        "POST", "/v1/akuma/metric-definitions",
        {"sourceId": "source", "clarificationToken": "token"}, {"Idempotency-Key": "key"},
    )
    assert client.create_metric_definition(token_request, "key") == first
    restore_request = AkumaMetricDefinitionRestoreRequest("source", "order total", 1, None)
    client.create_metric_definition(restore_request, "restore")
    assert fake.calls[-1][2] == {
        "sourceId": "source", "term": "order total", "restoreVersion": 1,
        "expectedActiveVersion": None,
    }
    listed = client.list_metric_definitions("source &?")
    assert listed.definitions == [first.definition]
    forgotten = client.forget_metric_definition("v1")
    assert forgotten.definition == first.definition
    assert fake.calls[-1][0:2] == ("DELETE", "/v1/akuma/metric-definitions/v1")


@pytest.mark.parametrize("metric_filter", [None, {"column": "excluded", "keep": False}])
def test_akuma_metric_candidate_types(metric_filter):
    body = {"status": "needs_clarification", "clarification": {
        "clarificationToken": "token", "question": "Calculation?",
        "expiresAt": "2030-01-01T00:00:00Z",
        "options": [{"id": "c1", "label": "Calculation"}, {"id": "not_sure", "label": "Not sure"}],
        "kind": "metric_proposal", "metricCandidates": [{
            "optionId": "c1",
            "recipe": {
                "table": "orders", "measure": "total", "dateColumn": "order_date",
                "filter": metric_filter,
            },
            "fieldStatus": {
                "table": "shown", "measure": "shown", "date": "shown", "filter": "chosen",
            },
            "savedVersion": 2,
        }],
    }}
    fake = FakeHttp({"/v1/akuma/queries/interactive": body})
    result = AkumaClient(fake).query_interactive(dialect="postgres", prompt="x")
    assert result.clarification.kind == "metric_proposal"
    candidate = result.clarification.metric_candidates[0]
    assert candidate.option_id == "c1" and candidate.saved_version == 2
    if metric_filter is None:
        assert candidate.recipe.filter is None
    else:
        assert candidate.recipe.filter.keep is False
    assert result.raw_response["clarification"] == body["clarification"]


def _metric_regression_body(surface):
    recipe = {"table": "orders", "measure": "total", "dateColumn": "order_date",
              "filter": {"column": "excluded", "keep": False, "future": True}, "future": True}
    fields = {
        "table": "shown", "measure": "shown", "date": "shown", "filter": "chosen", "future": True,
    }
    definition = {"id": "v1", "term": "order total", "version": 1,
                  "createdAt": "2026-11-14T00:00:00Z",
                  "recipe": recipe, "fieldStatus": fields, "future": True}
    if surface == "card":
        return {"status": "needs_clarification", "clarification": {
            "clarificationToken": "token", "question": "Which?",
            "expiresAt": "2030-01-01T00:00:00Z",
            "options": [{"id": "c1", "label": "One"}, {"id": "not_sure", "label": "Not sure"}],
            "kind": "metric_proposal", "metricCandidates": [{"optionId": "c1", "recipe": recipe,
                "fieldStatus": fields, "savedVersion": 1, "future": True}]}}
    if surface == "metric":
        return {"status": "completed", "result": {"sql": "SELECT 1"}, "metric": {
            "applied": True, "term": "order total", "origin": "this_question", "recipe": recipe,
            "recipeDigest": "recipe", "sqlDigest": "sql", "computedAt": "now", "checkedAt": "now",
            "status": "unsaved", "activeAtCompletion": None, "canonicalPrompt": "question",
            "month": {
                "label": "February 2025", "start": "2025-02-01", "endExclusive": "2025-03-01",
                "future": True,
            },
            "readBack": {
                "fields": [{
                    "field": "filter", "value": "excluded IS FALSE", "status": "chosen",
                    "future": True,
                }],
                "checked": ["mechanical"], "notVerified": ["meaning"], "future": True,
            }, "future": True}}
    if surface == "list":
        return {"definitions": [definition], "future": True}
    return {"definition": definition, "supersededVersion": None, "future": True}


def _metric_regression_call(surface, body):
    from kaizen import AkumaMetricDefinitionTokenRequest
    routes = {"/v1/akuma/queries/interactive": body, "/v1/akuma/metric-definitions": body,
              "/v1/akuma/metric-definitions?sourceId=source": body,
              ("DELETE", "/v1/akuma/metric-definitions/v1"): body}
    client = AkumaClient(FakeHttp(routes))
    if surface in {"card", "metric"}:
        return client.query_interactive(dialect="postgres", prompt="x")
    if surface == "create":
        token_request = AkumaMetricDefinitionTokenRequest("source", "token")
        return client.create_metric_definition(token_request, "key")
    if surface == "list":
        return client.list_metric_definitions("source")
    return client.forget_metric_definition("v1")


@pytest.mark.parametrize("surface", ["card", "metric", "create", "list", "forget"])
def test_akuma_metric_additive_nested_members(surface):
    body = _metric_regression_body(surface)
    result = _metric_regression_call(surface, body)
    if surface == "card":
        assert result.clarification.metric_candidates[0].recipe.filter.keep is False
        assert result.raw_response is body
    elif surface == "metric":
        assert result.metric.read_back.fields[0].status == "chosen"
        assert result.raw_response is body
    else:
        definition = result.definitions[0] if surface == "list" else result.definition
        assert definition.recipe.filter.keep is False and definition.version == 1


def test_metric_definitions_preserve_verbatim_identifiers():
    body = _metric_regression_body("list")
    recipe = body["definitions"][0]["recipe"]
    recipe.update(table=" ", measure="  ", dateColumn="\t")
    recipe["filter"]["column"] = " \t "
    parsed = _metric_regression_call("list", body).definitions[0].recipe
    assert (parsed.table, parsed.measure, parsed.date_column, parsed.filter.column) == (
        " ", "  ", "\t", " \t ",
    )


def test_metric_read_back_preserves_verbatim_identifiers():
    body = _metric_regression_body("metric")
    metric = body["metric"]
    metric["recipe"].update(table=" ", measure="  ", dateColumn="\t")
    metric["readBack"]["fields"] = [
        {"field": field, "value": value, "status": "shown"}
        for field, value in (("table", " "), ("measure", "  "), ("date", "\t"))
    ]
    fields = _metric_regression_call("metric", body).metric.read_back.fields
    assert [field.value for field in fields] == [" ", "  ", "\t"]


@pytest.mark.parametrize("surface,path,value", [
    ("card", ["clarification", "metricCandidates", 0, "optionId"], None),
    ("card", ["clarification", "metricCandidates", 0, "fieldStatus", "table"], 5),
    ("card", ["clarification", "metricCandidates", 0, "recipe", "filter", "keep"], "false"),
    ("card", ["clarification", "metricCandidates"], {}),
    ("metric", ["metric", "applied"], None),
    ("metric", ["metric", "month", "label"], None),
    ("metric", ["metric", "recipe", "measure"], 5),
    ("list", ["definitions", 0, "recipe", "measure"], ""),
    ("list", ["definitions", 0, "term"], " "),
    ("metric", ["metric", "readBack", "fields", 0, "value"], None),
    ("metric", ["metric", "readBack", "checked"], "mechanical"),
    ("metric", ["metric", "activeAtCompletion"], {"id": "x", "version": "1", "recipeDigest": "x"}),
    ("create", ["definition", "createdAt"], None),
    ("create", ["definition", "version"], True),
    ("list", ["definitions", 0, "fieldStatus", "filter"], None),
    ("list", ["definitions"], None),
    ("forget", ["definition", "recipe"], []),
    ("forget", ["definition"], None),
])
def test_akuma_metric_malformed_required_data_is_transport_error(surface, path, value):
    body = _metric_regression_body(surface)
    pending = [body]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            item.pop("future", None)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    target = body
    for part in path[:-1]:
        target = target[part]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    with pytest.raises(KaizenError) as caught:
        _metric_regression_call(surface, body)
    assert caught.value.code == "INVALID_RESPONSE"
    assert caught.value.data == body


def test_akuma_metric_unknown_kind_and_status_keep_raw():
    body = _metric_regression_body("card")
    body["clarification"]["kind"] = "future_kind"
    body["clarification"]["metricCandidates"] = [{}]
    result = _metric_regression_call("card", body)
    assert result.clarification.metric_candidates is None
    assert result.raw_response is body
    future = {"status": "future_status", "metric": {"applied": {"future": True}}}
    result = _metric_regression_call("metric", future)
    assert result.metric is None and result.raw_response is future


@pytest.mark.parametrize("reason", ["skipped_by_user", "wording_not_exact", "mode_not_results"])
def test_akuma_metric_notes_keep_typed_and_raw(reason):
    body = {"status": "completed", "result": {"sql": "SELECT 1"},
            "metric": {"applied": False, "reason": reason, "term": "order total", "future": True}}
    result = _metric_regression_call("metric", body)
    assert result.metric.reason == reason and result.metric.applied is False
    assert result.metric.term == "order total" and result.raw_response is body


_DRIFT_TARGET = {"sourceSchema": "public", "sourceTable": "orders", "sourceColumn": "status_code"}
_DECODE_TARGET = {**_DRIFT_TARGET, "lookupSchema": "public", "lookupTable": "status_codes",
                  "codeColumn": "code", "labelColumn": "label"}
_DECODE_DIGESTS = {"evidenceDigest": "e", "proposalDigest": "p", "verificationDigest": "v",
                   "objectSchemaFingerprint": "o", "targetBindingDigest": "t"}
_SEMANTIC = {"id": "c1", "version": 3, **_DRIFT_TARGET, "proofKind": "proven_join",
             "confirmedBy": "u1", "confirmedAt": "2026-12-01T00:00:00Z",
             "promotionRecordDigest": "sha256:p"}


def _interactive(body):
    return AkumaClient(FakeHttp({"/v1/akuma/queries/interactive": body})).query_interactive(
        dialect="postgres", prompt="x", mode="sql-and-results")


def test_akuma_query_interactive_abstained():
    from kaizen import AkumaConfirmedDecodeColumn, AkumaConfirmedDecodeDrift

    body = {
        "status": "abstained",
        "metric": {"applied": False, "reason": "skipped_by_user", "term": "order total"},
        "confirmedSemantics": [],
        "driftedSemantics": [
            {"id": "d1", "version": 2, "target": _DRIFT_TARGET, "reason": "lookup_data_drifted"},
            {"id": "d2", "reason": "mac_invalid"},
        ],
    }
    result = _interactive(body)
    assert result.status == "abstained"
    assert result.result is None and result.clarification is None and result.provenance is None
    assert result.metric is not None and result.metric.reason == "skipped_by_user"
    assert result.confirmed_semantics == []
    assert result.drifted_semantics == [
        AkumaConfirmedDecodeDrift(
            reason="lookup_data_drifted", id="d1", version=2,
            target=AkumaConfirmedDecodeColumn("public", "orders", "status_code"),
        ),
        AkumaConfirmedDecodeDrift(reason="mac_invalid", id="d2"),
    ]
    assert result.raw_response is body


def test_akuma_query_interactive_parses_confirmed_semantics():
    from kaizen import AkumaConfirmedSemantic

    result = _interactive({
        "status": "completed", "result": {"sql": "SELECT 1"},
        "confirmedSemantics": [_SEMANTIC], "driftedSemantics": [{"reason": "row_unreadable"}],
    })
    assert result.confirmed_semantics == [AkumaConfirmedSemantic(
        id="c1", version=3, source_schema="public", source_table="orders",
        source_column="status_code", proof_kind="proven_join", confirmed_by="u1",
        confirmed_at="2026-12-01T00:00:00Z", promotion_record_digest="sha256:p",
    )]
    drift = result.drifted_semantics[0]
    assert drift.reason == "row_unreadable" and drift.id is None and drift.version is None

    # Feature off: both arrays are omitted.
    off = _interactive({"status": "rejected", "result": {"sql": "", "error": "refused"}})
    assert off.confirmed_semantics is None and off.drifted_semantics is None


_MALFORMED_CONFIRMED_DECODE_MEMBERS = [
    {"confirmedSemantics": "none"},
    {"confirmedSemantics": {}},
    {"confirmedSemantics": [1]},
    {"confirmedSemantics": [None]},
    {"confirmedSemantics": [{"id": ""}]},
    {"confirmedSemantics": [{"id": "c1", "version": "3"}]},
    {"confirmedSemantics": [{"id": "c1", "version": True}]},
    {"driftedSemantics": "none"},
    {"driftedSemantics": ["mac_invalid"]},
    {"driftedSemantics": [{"id": "d1"}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "target": "public.orders"}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "version": 1.5}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "version": False}]},
]


@pytest.mark.parametrize("envelope", [
    {"status": "completed", "result": {"sql": "SELECT 1"}},
    {"status": "rejected", "result": {"sql": "", "error": "refused"}},
    {"status": "abstained"},
])
@pytest.mark.parametrize("member", _MALFORMED_CONFIRMED_DECODE_MEMBERS)
def test_akuma_query_interactive_rejects_malformed_confirmed_decode_arrays(envelope, member):
    with pytest.raises(KaizenError) as exc_info:
        _interactive({**envelope, **member})
    assert exc_info.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_keeps_confirmed_decode_arrays_raw_on_future_status():
    body = {"status": "deferred", "confirmedSemantics": "reshaped", "driftedSemantics": 7}
    result = _interactive(body)
    assert result.confirmed_semantics is None and result.drifted_semantics is None
    assert result.raw_response["confirmedSemantics"] == "reshaped"
    assert result.raw_response["driftedSemantics"] == 7


def _confirmed_summary(replayed):
    return {"confirmedDecode": {
        "id": "d1", "sourceId": "s1", "version": 1, "supersededVersion": None,
        "state": "human_confirmed", "replayed": replayed, "target": _DRIFT_TARGET,
        "confirmedAt": "2026-12-01T00:00:00Z",
        "digests": {**_DECODE_DIGESTS, "promotionRecordDigest": "r"},
    }}


def test_akuma_confirmed_decode_transport_and_types():
    from kaizen import (
        AkumaCheckConfirmedDecodeRequest,
        AkumaConfirmConfirmedDecodeRequest,
        AkumaRevokeConfirmedDecodeRequest,
    )

    base = "/v1/akuma/sources/src%2F1%20x/confirmed-decodes"
    compatible = {
        "verdict": "DataCompatible", "verificationId": "ver1",
        "expiresAt": "2026-12-01T00:15:00Z", "expectedActiveVersion": 0,
        "target": _DECODE_TARGET,
        "preview": {"categoryOrScope": None, "codeToMeaning": {"A": "Active"}},
        "warnings": [], "checks": [],
        "digests": {**_DECODE_DIGESTS, "lookupDataSha256": "l"},
    }
    refused = {
        "verdict": "Contradicted", "reason": "label_mismatch", "failedCheck": "label_agreement",
        "checks": [{"name": "label_agreement", "outcome": "contradicted",
                    "reason": "label_mismatch", "truncated": False}],
    }
    fake = FakeHttp({
        base + "/check": compatible,
        ("POST", base + "/confirm"): _confirmed_summary(False),
        base + "/d%2F1/revoke": _confirmed_summary(False),
        base: {
            "active": [{"id": "d1", "version": 1, "confirmedAt": "2026-12-01T00:00:00Z",
                        "target": _DECODE_TARGET,
                        "selection": {"categoryOrScope": "retail",
                                      "codeToMeaning": {"A": "Active"}},
                        "digests": {**_DECODE_DIGESTS, "promotionRecordDigest": "r",
                                    "lookupDataSha256": "l"}}],
            "drifted": [{"id": "d2", "reason": "mac_invalid"}],
        },
    })
    client = AkumaClient(fake)
    source = "src/1 x"
    check_request = AkumaCheckConfirmedDecodeRequest(
        "public", "orders", "status_code", "public", "status_codes", "code", "label",
        guardrails=Guardrails(read_only=True),
    )

    check = client.check_confirmed_decode(source, check_request)
    assert fake.calls[-1] == ("POST", base + "/check", {
        "sourceSchema": "public", "sourceTable": "orders", "sourceColumn": "status_code",
        "lookupSchema": "public", "lookupTable": "status_codes", "codeColumn": "code",
        "labelColumn": "label", "guardrails": {"readOnly": True},
    })
    assert check.verdict == "DataCompatible" and check.verification_id == "ver1"
    assert check.expected_active_version == 0
    assert check.preview is not None and check.preview.category_or_scope is None
    assert check.preview.code_to_meaning == {"A": "Active"}
    assert check.target is not None and check.target.scope_column is None
    assert check.digests is not None and check.digests.lookup_data_sha256 == "l"

    fake.responses[base + "/check"] = refused
    refusal = client.check_confirmed_decode(source, check_request)
    assert refusal.verdict == "Contradicted" and refusal.verification_id is None
    assert refusal.preview is None and refusal.target is None
    assert refusal.failed_check == "label_agreement" and refusal.reason == "label_mismatch"
    assert refusal.checks[0].outcome == "contradicted" and refusal.checks[0].truncated is False

    confirm_request = AkumaConfirmConfirmedDecodeRequest("ver1", 0)
    created = client.confirm_confirmed_decode(source, confirm_request, "confirm-key")
    assert fake.calls[-1] == (
        "POST", base + "/confirm", {"verificationId": "ver1", "expectedActiveVersion": 0},
        {"Idempotency-Key": "confirm-key"},
    )
    summary = created.confirmed_decode
    assert summary.replayed is False and summary.superseded_version is None
    assert summary.digests.promotion_record_digest == "r"
    fake.responses[("POST", base + "/confirm")] = _confirmed_summary(True)
    replay = client.confirm_confirmed_decode(source, confirm_request, "confirm-key")
    assert replay.confirmed_decode.replayed is True
    assert replay.confirmed_decode.id == summary.id

    revoked = client.revoke_confirmed_decode(source, "d/1", AkumaRevokeConfirmedDecodeRequest(1))
    assert fake.calls[-1] == ("POST", base + "/d%2F1/revoke", {"expectedActiveVersion": 1})
    assert revoked.confirmed_decode.id == "d1"

    listed = client.list_confirmed_decodes(source)
    assert fake.calls[-1] == ("GET", base, None)
    assert listed.active[0].selection.category_or_scope == "retail"
    assert listed.active[0].digests.promotion_record_digest == "r"
    assert listed.drifted[0].reason == "mac_invalid" and listed.drifted[0].version is None


def test_akuma_confirmed_decode_requires_fields():
    from kaizen import (
        AkumaCheckConfirmedDecodeRequest,
        AkumaConfirmConfirmedDecodeRequest,
        AkumaRevokeConfirmedDecodeRequest,
    )

    fake = FakeHttp({})
    client = AkumaClient(fake)
    check = AkumaCheckConfirmedDecodeRequest("a", "b", "c", "d", "e", "f", "g")
    calls = [
        lambda: client.check_confirmed_decode(" ", check),
        lambda: client.confirm_confirmed_decode(
            "", AkumaConfirmConfirmedDecodeRequest("v", 0), "key"),
        lambda: client.confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("v", 0), "  "),
        lambda: client.revoke_confirmed_decode("s1", "", AkumaRevokeConfirmedDecodeRequest(1)),
        lambda: client.revoke_confirmed_decode("", "d1", AkumaRevokeConfirmedDecodeRequest(1)),
        lambda: client.list_confirmed_decodes(""),
    ]
    for call in calls:
        with pytest.raises(KaizenError) as exc_info:
            call()
        assert exc_info.value.code == "INVALID_REQUEST"
    assert fake.calls == []


@pytest.mark.parametrize("body", [
    {"verdict": ""},
    {"verdict": "DataCompatible", "checks": []},
    {"verdict": "DataCompatible", "verificationId": "v", "expiresAt": "t",
     "expectedActiveVersion": True, "target": _DECODE_TARGET,
     "preview": {"categoryOrScope": None, "codeToMeaning": {"A": "Active"}}, "digests": _DECODE_DIGESTS},
    {"verdict": "Contradicted", "checks": [{"truncated": "no"}]},
])
def test_akuma_check_confirmed_decode_rejects_malformed_response(body):
    from kaizen import AkumaCheckConfirmedDecodeRequest

    path = "/v1/akuma/sources/s1/confirmed-decodes/check"
    client = AkumaClient(FakeHttp({path: body}))
    with pytest.raises(KaizenError) as exc_info:
        client.check_confirmed_decode(
            "s1", AkumaCheckConfirmedDecodeRequest("a", "b", "c", "d", "e", "f", "g"))
    assert exc_info.value.code == "INVALID_RESPONSE"


@pytest.mark.parametrize("code,status", [
    ("invalid_request", 400), ("idempotency_key_required", 400), ("identifier_invalid", 400),
    ("source_not_found", 404), ("verification_not_found", 404), ("decode_not_found", 404),
    ("version_conflict", 409), ("idempotency_conflict", 409), ("source_not_full_admission", 409),
    ("target_unverified", 409), ("verification_expired", 410), ("integrity_failure", 500),
    ("source_unavailable", 502), ("confirmed_decodes_unavailable", 503),
])
def test_akuma_confirmed_decode_codes_stay_in_transport_data(code, status):
    import httpx

    from kaizen import AkumaConfirmConfirmedDecodeRequest
    from kaizen.http import HttpClient

    body = {"error": "fixed text", "code": code, "request_id": "req"}

    def handler(request):
        assert request.headers["Idempotency-Key"] == "key"
        return httpx.Response(status, headers={"Cache-Control": "no-store"}, json=body)

    http_client = HttpClient(base_url="https://example.test", api_key="k")
    http_client._client = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)
    with pytest.raises(KaizenError) as exc_info:
        AkumaClient(http_client).confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("v", 0), "key")
    assert exc_info.value.status == status
    assert exc_info.value.code is None
    assert exc_info.value.data == body


# The backend's buildAkumaOversizedReplayPlaceholderWithSQL("abstained", "", 1048577):
# one byte over the 1 MiB replay cap; an abstention supplies empty SQL.
_OVERSIZED_ABSTAINED_REPLAY = {"status": "abstained", "result": {"sql": "", "warnings": [
    "result too large for idempotent replay (1048577 bytes > 1048576-byte cap); the original "
    "consume returned the full result, but replays preserve only the SQL — re-execute it "
    "directly to recover the rows.",
]}}


@pytest.mark.parametrize("envelope", [
    {"status": "completed", "result": {"sql": "SELECT 1"}},
    {"status": "rejected", "result": {"sql": "", "error": "refused"}},
    {"status": "abstained"},
])
@pytest.mark.parametrize("member", [
    {"confirmedSemantics": [{"id": "c1"}]},
    {"confirmedSemantics": [{}]},
    {"confirmedSemantics": [{**_SEMANTIC, "version": 0}]},
    {"confirmedSemantics": [{**_SEMANTIC, "proofKind": ""}]},
    {"driftedSemantics": [{}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "id": ""}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "version": True}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "version": 0}]},
    {"driftedSemantics": [{"reason": "mac_invalid", "target": {"sourceSchema": "public"}}]},
    {"driftedSemantics": [{"reason": "mac_invalid",
                           "target": {**_DRIFT_TARGET, "sourceColumn": ""}}]},
    {"confirmedSemantics": [{**_SEMANTIC, "version": 1.0}]},
    {"confirmedSemantics": [{k: v for k, v in _SEMANTIC.items() if k != "version"}
                            | {"Version": 3}]},
])
def test_akuma_query_interactive_rejects_incomplete_confirmed_decode_entries(envelope, member):
    with pytest.raises(KaizenError) as exc_info:
        _interactive({**envelope, **member})
    assert exc_info.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_accepts_null_drift_members():
    result = _interactive({"status": "completed", "result": {"sql": "SELECT 1"},
                           "confirmedSemantics": [], "driftedSemantics": [
                               {"reason": "mac_invalid", "id": None, "version": None,
                                "target": None}]})
    assert result.drifted_semantics is not None
    assert result.drifted_semantics[0].id is None and result.drifted_semantics[0].target is None


@pytest.mark.parametrize("body", [
    {"status": "abstained", "result": {"sql": "SELECT 1"}, "confirmedSemantics": [],
     "driftedSemantics": []},
    {"status": "abstained", "result": {"sql": "SELECT 1", "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": "", "rows": [{"n": 1}], "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": "", "columns": ["n"], "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": "", "explanation": "x", "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": "", "tables": ["orders"], "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": ""}},
    {"status": "abstained", "result": {"sql": "", "warnings": [""]}},
    {"status": "abstained", "result": "SELECT 1"},
    {"status": "abstained", "confirmedSemantics": [_SEMANTIC], "driftedSemantics": []},
    {"status": "abstained", "clarification": {"clarificationToken": "t"}},
    {"status": "abstained", "provenance": {"provenanceFidelity": "full"}},
    # R3: the placeholder is exactly {sql: "", warnings: [...]}; clarification and
    # provenance are refused even when null.
    {"status": "abstained", "result": {"sql": "", "warnings": ["w"], "answer": "leaked"}},
    {"status": "abstained", "result": {"SQL": "SELECT 1", "sql": "", "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": "", "warnings": ["w"], "error": ""}},
    {"status": "abstained", "result": {"warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": None, "warnings": ["w"]}},
    {"status": "abstained", "result": {"sql": "", "warnings": [None]}},
    {"status": "abstained", "clarification": None},
    {"status": "abstained", "provenance": None},
])
def test_akuma_query_interactive_rejects_answer_bearing_abstained(body):
    with pytest.raises(KaizenError) as exc_info:
        _interactive(body)
    assert exc_info.value.code == "INVALID_RESPONSE"


def test_akuma_query_interactive_rejected_refuses_confirmed_claims():
    rejected = {"status": "rejected", "result": {"sql": "", "error": "refused"}}
    with pytest.raises(KaizenError) as exc_info:
        _interactive({**rejected, "confirmedSemantics": [_SEMANTIC], "driftedSemantics": []})
    assert exc_info.value.code == "INVALID_RESPONSE"
    result = _interactive({**rejected, "confirmedSemantics": [], "driftedSemantics": []})
    assert result.confirmed_semantics == []


def test_akuma_query_interactive_accepts_oversized_abstained_replay():
    result = _interactive(_OVERSIZED_ABSTAINED_REPLAY)
    assert result.status == "abstained"
    assert result.result is not None and result.result.sql == ""
    assert result.result.warnings == _OVERSIZED_ABSTAINED_REPLAY["result"]["warnings"]
    assert result.confirmed_semantics is None and result.drifted_semantics is None


def test_akuma_query_interactive_accepts_abstained_null_result():
    result = _interactive({"status": "abstained", "result": None,
                           "confirmedSemantics": [], "driftedSemantics": []})
    assert result.status == "abstained" and result.result is None
    with pytest.raises(KaizenError) as exc_info:
        _interactive({"status": "completed", "result": None})
    assert exc_info.value.code == "INVALID_RESPONSE"


_CHECK_PATH = "/v1/akuma/sources/s1/confirmed-decodes/check"
_COMPATIBLE = {
    "verdict": "DataCompatible", "verificationId": "ver1", "expiresAt": "2026-12-01T00:15:00Z",
    "expectedActiveVersion": 0, "target": _DECODE_TARGET,
    "preview": {"categoryOrScope": None, "codeToMeaning": {"A": "Active"}},
    "warnings": [], "checks": [], "digests": _DECODE_DIGESTS,
}


def _check(body):
    from kaizen import AkumaCheckConfirmedDecodeRequest

    return AkumaClient(FakeHttp({_CHECK_PATH: body})).check_confirmed_decode(
        "s1", AkumaCheckConfirmedDecodeRequest("a", "b", "c", "d", "e", "f", "g"))


@pytest.mark.parametrize("body", [
    {k: v for k, v in _COMPATIBLE.items() if k != "expectedActiveVersion"},
    {**_COMPATIBLE, "expectedActiveVersion": None},
    {**_COMPATIBLE, "expectedActiveVersion": False},
    {**_COMPATIBLE, "expectedActiveVersion": -1},
    {k: v for k, v in _COMPATIBLE.items() if k != "warnings"},
    {k: v for k, v in _COMPATIBLE.items() if k != "checks"},
    {**_COMPATIBLE, "verificationId": " "},
    {**_COMPATIBLE, "target": {**_DECODE_TARGET, "labelColumn": ""}},
    {**_COMPATIBLE, "preview": {"categoryOrScope": None}},
    {**_COMPATIBLE, "digests": {**_DECODE_DIGESTS, "targetBindingDigest": ""}},
    {"verdict": "Contradicted"},
    {"verdict": "Inconclusive", "reason": "timeout", "checks": []},
    {"verdict": "Contradicted", "reason": "", "failedCheck": "", "checks": []},
    {"verdict": "Contradicted", "reason": "label_mismatch", "failedCheck": "x"},
    # R3: nested records are complete.
    {**_COMPATIBLE, "preview": {"codeToMeaning": {"A": "Active"}}},
    {**_COMPATIBLE, "checks": [{}]},
    {**_COMPATIBLE, "checks": [{"name": "n", "outcome": "passed", "reason": "passed"}]},
    {**_COMPATIBLE, "checks": [{"name": "n", "outcome": "passed", "reason": "",
                                "truncated": False}]},
    {**_COMPATIBLE, "checks": [{"name": " ", "outcome": "passed", "reason": "passed",
                                "truncated": False}]},
    {**_COMPATIBLE, "checks": [{"name": "n", "outcome": "", "reason": "passed",
                                "truncated": False}]},
    {**_COMPATIBLE, "warnings": [None]},
    {**_COMPATIBLE, "warnings": [{}]},
    {**_COMPATIBLE, "warnings": [{"code": "c", "alternateLabelColumns": [None]}]},
    {**_COMPATIBLE, "warnings": [{"code": "c", "competingScopeCount": -1}]},
    {**_COMPATIBLE, "warnings": [{"code": "c", "competingScopeCount": True}]},
    {"verdict": "Contradicted", "reason": "label_mismatch", "failedCheck": "x", "checks": [{}]},
    {"verdict": "Contradicted", "reason": "label_mismatch", "failedCheck": "x", "checks": [],
     "target": {"sourceSchema": "public"}},
    # A present refusal target is complete, never null.
    {"verdict": "Contradicted", "reason": "label_mismatch", "failedCheck": "x", "checks": [],
     "target": None},
    # Warning members, when present, are wire-real: a count of at least 1 and a
    # non-null list.
    {**_COMPATIBLE, "warnings": [{"code": "rival_scan_passing", "competingScopeCount": 0}]},
    {**_COMPATIBLE, "warnings": [{"code": "rival_scan_passing", "competingScopeCount": None}]},
    {**_COMPATIBLE, "warnings": [{"code": "rival_scan_passing", "alternateLabelColumns": None}]},
    # A present warnings array is complete for every verdict.
    {"verdict": "Inconclusive", "reason": "verification_error", "failedCheck": "", "checks": [],
     "warnings": [None]},
    {"verdict": "Deferred", "warnings": [None]},
])
def test_akuma_check_confirmed_decode_rejects_incomplete_verdicts(body):
    with pytest.raises(KaizenError) as exc_info:
        _check(body)
    assert exc_info.value.code == "INVALID_RESPONSE"


def test_akuma_check_confirmed_decode_preserves_zero_and_empty_failed_check():
    assert _check(_COMPATIBLE).expected_active_version == 0
    refused = _check({"verdict": "Inconclusive", "reason": "verification_error",
                      "failedCheck": "", "checks": []})
    assert refused.failed_check == "" and refused.reason == "verification_error"


def test_akuma_check_confirmed_decode_keeps_complete_checks_and_warnings():
    check = {"name": "label_agreement", "outcome": "passed", "reason": "passed",
             "truncated": True}
    warning = {"code": "rival_scan_passing", "alternateLabelColumns": ["name"],
               "competingScopeCount": 1}
    compatible = _check({**_COMPATIBLE, "checks": [check], "warnings": [warning]})
    assert compatible.checks[0].truncated is True and compatible.checks[0].reason == "passed"
    assert compatible.warnings is not None
    assert compatible.warnings[0].alternate_label_columns == ["name"]
    assert compatible.warnings[0].competing_scope_count == 1
    refused = _check({"verdict": "Contradicted", "reason": "label_mismatch",
                      "failedCheck": "label_agreement", "checks": [check],
                      "target": _DECODE_TARGET})
    assert refused.target is not None and refused.target.label_column == "label"


def test_akuma_check_confirmed_decode_passes_unknown_verdict_through():
    # A future verdict keeps only checks and present warnings; its other
    # members are not held to the refusal shape.
    unknown = _check({"verdict": "Deferred", "reason": 7, "failedCheck": None,
                      "target": {"sourceSchema": "public"},
                      "warnings": [{"code": "rival_scan_incomplete"}]})
    assert unknown.verdict == "Deferred" and unknown.checks == []
    assert unknown.target is None and unknown.reason is None and unknown.failed_check is None
    assert unknown.warnings is not None and unknown.warnings[0].code == "rival_scan_incomplete"
    assert _check({"verdict": "Deferred"}).warnings is None


@pytest.mark.parametrize("body", [
    {},
    {"active": []},
    {"drifted": []},
    {"active": None, "drifted": []},
    {"active": [{"id": "d1"}], "drifted": []},
    {"active": [], "drifted": [{}]},
    {"active": [{"id": "d1", "version": 1, "confirmedAt": "2026-12-01T00:00:00Z",
                 "target": _DECODE_TARGET, "selection": {"codeToMeaning": {"A": "Active"}},
                 "digests": _DECODE_DIGESTS}], "drifted": []},
])
def test_akuma_list_confirmed_decodes_rejects_malformed(body):
    path = "/v1/akuma/sources/s1/confirmed-decodes"
    with pytest.raises(KaizenError) as exc_info:
        AkumaClient(FakeHttp({path: body})).list_confirmed_decodes("s1")
    assert exc_info.value.code == "INVALID_RESPONSE"


def test_akuma_list_confirmed_decodes_keeps_genuinely_empty():
    path = "/v1/akuma/sources/s1/confirmed-decodes"
    listed = AkumaClient(FakeHttp({path: {"active": [], "drifted": []}})).list_confirmed_decodes(
        "s1")
    assert listed.active == [] and listed.drifted == []


def _summary_with(**changes):
    body = _confirmed_summary(False)
    body["confirmedDecode"].update(changes)
    return body


@pytest.mark.parametrize("body", [
    {},
    {"confirmedDecode": {}},
    _summary_with(id=""),
    _summary_with(version=0),
    _summary_with(version=True),
    _summary_with(sourceId=""),
    _summary_with(state=""),
    _summary_with(confirmedAt=""),
    _summary_with(target=None),
    _summary_with(target={"sourceSchema": "public"}),
    _summary_with(digests=None),
    _summary_with(digests={"evidenceDigest": "e"}),
    _summary_with(supersededVersion=0),
    # R3: replayed and supersededVersion are required wire keys.
    {"confirmedDecode": {k: v for k, v in _confirmed_summary(False)["confirmedDecode"].items()
                         if k != "replayed"}},
    {"confirmedDecode": {k: v for k, v in _confirmed_summary(False)["confirmedDecode"].items()
                         if k != "supersededVersion"}},
    _summary_with(replayed=None),
    _summary_with(supersededVersion=True),
    _summary_with(supersededVersion=1.0),
])
def test_akuma_confirmed_decode_mutations_reject_malformed(body):
    from kaizen import AkumaConfirmConfirmedDecodeRequest, AkumaRevokeConfirmedDecodeRequest

    base = "/v1/akuma/sources/s1/confirmed-decodes"
    client = AkumaClient(FakeHttp({("POST", base + "/confirm"): body, base + "/d1/revoke": body}))
    for call in (
        lambda: client.confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("v", 0), "key"),
        lambda: client.revoke_confirmed_decode("s1", "d1", AkumaRevokeConfirmedDecodeRequest(1)),
    ):
        with pytest.raises(KaizenError) as exc_info:
            call()
        assert exc_info.value.code == "INVALID_RESPONSE"


def test_akuma_confirmed_decode_mutation_preserves_superseded_version():
    from kaizen import AkumaRevokeConfirmedDecodeRequest

    path = "/v1/akuma/sources/s1/confirmed-decodes/d1/revoke"
    client = AkumaClient(FakeHttp({path: _summary_with(
        supersededVersion=2, endedAt="2026-12-02T00:00:00Z", endReason="revoked")}))
    revoked = client.revoke_confirmed_decode(
        "s1", "d1", AkumaRevokeConfirmedDecodeRequest(3)).confirmed_decode
    assert revoked.superseded_version == 2 and revoked.state == "human_confirmed"
    assert revoked.ended_at == "2026-12-02T00:00:00Z" and revoked.end_reason == "revoked"
    explicit_null = AkumaClient(FakeHttp({path: _confirmed_summary(True)})).revoke_confirmed_decode(
        "s1", "d1", AkumaRevokeConfirmedDecodeRequest(1)).confirmed_decode
    assert explicit_null.superseded_version is None and explicit_null.replayed is True


def test_akuma_confirmed_decode_rejects_invalid_requests_locally():
    from kaizen import AkumaConfirmConfirmedDecodeRequest, AkumaRevokeConfirmedDecodeRequest

    fake = FakeHttp({})
    client = AkumaClient(fake)
    calls = [
        lambda: client.confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("", 0), "key"),
        lambda: client.confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("  ", 0), "key"),
        lambda: client.confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("v", False), "key"),
        lambda: client.confirm_confirmed_decode(
            "s1", AkumaConfirmConfirmedDecodeRequest("v", True), "key"),
        lambda: client.revoke_confirmed_decode("s1", "d1", AkumaRevokeConfirmedDecodeRequest(True)),
        lambda: client.check_confirmed_decode("s1", None),  # type: ignore[arg-type]
        lambda: client.confirm_confirmed_decode("s1", None, "key"),  # type: ignore[arg-type]
        lambda: client.revoke_confirmed_decode("s1", "d1", None),  # type: ignore[arg-type]
    ]
    for call in calls:
        with pytest.raises(KaizenError) as exc_info:
            call()
        assert exc_info.value.code == "INVALID_REQUEST"
    assert fake.calls == []


@pytest.mark.parametrize("inline,limit", [(True, 100), (False, 250)])
def test_confirmed_decode_pair_limits(inline, limit):
    from kaizen import AkumaCheckConfirmedDecodeRequest, KaizenError

    pairs = {str(i): "Active" for i in range(limit)}
    target = {**_DRIFT_TARGET, "kind": "inline_dictionary"} if inline else _DECODE_TARGET
    preview = {"categoryOrScope": None, "codeToMeaning": pairs}
    body = {**_COMPATIBLE, "target": target, "preview": preview}
    active = {"id": "c", "version": 1, "confirmedAt": "now", "target": target,
              "selection": preview, "digests": _DECODE_DIGESTS}
    http = FakeHttp({_CHECK_PATH: body, _CHECK_PATH[:-6]: {"active": [active], "drifted": []}})
    client = AkumaClient(http)
    if inline:
        req = AkumaCheckConfirmedDecodeRequest(
            "public", "orders", "status_code", kind="inline_dictionary", code_to_meaning=pairs
        )
        assert client.check_confirmed_decode("s1", req).preview.code_to_meaning == pairs
    else:
        assert _check(body).preview.code_to_meaning == pairs
    assert client.list_confirmed_decodes("s1").active[0].selection.code_to_meaning == pairs
    pairs["extra"] = "Extra"
    if inline:
        with pytest.raises(KaizenError) as exc:
            client.check_confirmed_decode("s1", req)
        assert exc.value.code == "INVALID_REQUEST"
    for invalid in (pairs, {}):
        preview["codeToMeaning"] = invalid
        for call in (lambda: _check(body), lambda: client.list_confirmed_decodes("s1")):
            with pytest.raises(KaizenError) as exc:
                call()
            assert exc.value.code == "INVALID_RESPONSE"


def test_inline_confirmed_decode():
    from kaizen import AkumaCheckConfirmedDecodeRequest, KaizenError

    target = {**_DRIFT_TARGET, "kind": "inline_dictionary"}
    warnings = [{"code": "unused_declared_codes", "unusedDeclaredCodeCount": 1}]
    body = {**_COMPATIBLE, "target": target, "warnings": warnings}
    active = {"id": "c", "version": 1, "confirmedAt": "now", "target": target,
              "selection": body["preview"], "digests": _DECODE_DIGESTS}
    http = FakeHttp({_CHECK_PATH: body, _CHECK_PATH[:-6]: {"active": [active], "drifted": []}})
    client = AkumaClient(http)
    req = AkumaCheckConfirmedDecodeRequest(
        "public", "orders", "status_code", kind="inline_dictionary", code_to_meaning={"A": "Active"}
    )
    result = client.check_confirmed_decode("s1", req)
    assert http.calls == [("POST", _CHECK_PATH, {**target, "codeToMeaning": {"A": "Active"}})]
    assert result.target.kind == req.kind and result.target.lookup_table is None
    assert result.warnings[0].unused_declared_code_count == 1
    assert client.list_confirmed_decodes("s1").active[0].target == result.target
    for bad in ({"lookup_table": "x"}, {"lookup_table": ""}, {"lookup_schema": ""},
                {"code_column": ""}, {"label_column": ""}, {"scope_column": ""},
                {"category_or_scope": ""}, {"code_to_meaning": {}},
                {"kind": "other"}, {"code_to_meaning": {"x": "é" * 65}}):
        with pytest.raises(KaizenError) as exc:
            client.check_confirmed_decode("s1", AkumaCheckConfirmedDecodeRequest(**{**vars(req), **bad}))
        assert exc.value.code == "INVALID_REQUEST"
    for kind in (None, "lookup_table"):
        lookup = AkumaCheckConfirmedDecodeRequest(
            "public", "orders", "status_code", "public", "statuses", "code", "label",
            kind=kind, scope_column="", code_to_meaning={},
        )
        with pytest.raises(KaizenError) as exc:
            client.check_confirmed_decode("s1", lookup)
        assert exc.value.code == "INVALID_REQUEST"
    assert len(http.calls) == 2
    for bad in ({"target": {**target, "lookupSchema": "x"}},
                {"target": {**target, "categoryOrScope": None}},
                {"target": {**target, "categoryOrScope": "x"}},
                {"warnings": [{**warnings[0], "unusedDeclaredCodeCount": False}]}):
        with pytest.raises(KaizenError) as exc:
            _check({**body, **bad})
        assert exc.value.code == "INVALID_RESPONSE"


@pytest.mark.parametrize("proof", ["proven_inline_case", "proven_inline_case_and_literal"])
def test_inline_confirmed_semantic(proof):
    result = _interactive({
        "status": "completed", "result": {"sql": "SELECT 1"},
        "confirmedSemantics": [{**_SEMANTIC, "proofKind": proof}], "driftedSemantics": [],
    })
    assert result.confirmed_semantics[0].proof_kind == proof


def test_akuma_suggest_confirmed_decodes():
    from kaizen import (
        AkumaSuggestConfirmedDecodesRequest,
        AkumaSuggestConfirmedDecodesResponse,
        AkumaSuggestedInlineCandidate,
        AkumaSuggestedLookupCandidate,
    )

    path = "/v1/akuma/sources/src%2F1%20x/confirmed-decodes/suggest"
    source = "src/1 x"
    column = {"sourceSchema": "public", "sourceTable": "orders", "sourceColumn": "status"}
    lookup = {
        **column, "lookupSchema": "public", "lookupTable": "statuses", "codeColumn": "id",
        "labelColumn": "name", "reason": "foreign_key", "alreadyConfirmed": True,
    }
    inline = {**column, "sourceType": "text", "estimatedDistinct": 0, "alreadyConfirmed": False}
    discovery = {"mode": "discover", "inlineCandidates": [inline], "lookupCandidates": [lookup]}
    fake = FakeHttp({path: discovery})
    client = AkumaClient(fake)
    result = client.suggest_confirmed_decodes(source)
    assert fake.calls[-1] == ("POST", path, {})
    assert isinstance(result, AkumaSuggestConfirmedDecodesResponse)
    assert result.lookup_candidates == [
        AkumaSuggestedLookupCandidate(
            "public", "orders", "status", "public", "statuses", "id", "name", "foreign_key", True
        )
    ]
    assert result.inline_candidates == [
        AkumaSuggestedInlineCandidate("public", "orders", "status", "text", 0, False)
    ]
    req = AkumaSuggestConfirmedDecodesRequest("public", "orders", "status")
    ok = {
        **column, "mode": "codes", "status": "ok", "codes": ["A", "B"],
        "sourceType": "text", "alreadyConfirmed": False,
    }
    fake.responses[path] = ok
    result = client.suggest_confirmed_decodes(source, req)
    assert fake.calls[-1] == ("POST", path, column)
    assert result.codes == ["A", "B"] and result.already_confirmed is False
    refused = {
        "mode": "codes", "status": "refused", "refusalReason": "policy_denied", "codes": []
    }
    fake.responses[path] = refused
    result = client.suggest_confirmed_decodes(source, req)
    assert result.codes == [] and result.refusal_reason == "policy_denied"
    for bad_source, bad_req in [("", None), (source, AkumaSuggestConfirmedDecodesRequest("public"))]:
        with pytest.raises(KaizenError) as exc:
            client.suggest_confirmed_decodes(bad_source, bad_req)
        assert exc.value.code == "INVALID_REQUEST"
    assert len(fake.calls) == 3
    for bad, request in [
        ({**refused, "codes": ["private"]}, req), ({**ok, "alreadyConfirmed": None}, req),
        (discovery, req), ({**discovery, "inlineCandidates": [{**inline, "estimatedDistinct": False}]}, None),
    ]:
        fake.responses[path] = bad
        with pytest.raises(KaizenError) as exc:
            client.suggest_confirmed_decodes(source, request)
        assert exc.value.code == "INVALID_RESPONSE"


_TENANT_NOW = "2026-01-02T00:00:00Z"
_TENANT_POLICY = {
    "mode": "column_scope", "tenantColumn": "org_id", "tenantValueType": "text",
    "rlsSessionSetting": None, "tenantSchemaPrefix": None, "allowedTables": [],
    "sharedReferenceTables": [], "sharedReferenceSchemas": [], "sourceId": "s",
    "policyRevision": 2, "createdAt": _TENANT_NOW, "updatedAt": _TENANT_NOW,
}
_TENANT_TOKEN = {
    "token": "kzt_v1.example", "expiresAt": _TENANT_NOW, "policyRevision": 2,
    "sourceId": "s", "mode": "column_scope",
}
_UNANSWERED_ITEM = {
    "promptSha256": "a", "count": 1, "distinctTenantCount": 1, "reason": "tenant_scope_unproven",
    "scoped": True, "lastSeenAt": _TENANT_NOW, "samplePrompt": None,
}
_UNANSWERED = {
    "sourceId": "s", "window": "24h", "totalUnanswered": 2,
    "questions": [
        _UNANSWERED_ITEM,
        {**_UNANSWERED_ITEM, "promptSha256": "b", "distinctTenantCount": 0,
         "scoped": False, "samplePrompt": "Sales?"},
    ],
}


def test_akuma_tenant_owner_requests():
    from kaizen import (
        AkumaSourceTenantPolicy,
        AkumaTenantPolicyInput,
        AkumaTenantTokenRequest,
        AkumaTenantTokenResponse,
        AkumaUnansweredQuestion,
        AkumaUnansweredQuestionsResponse,
    )

    base = "/v1/akuma/sources/s%25/"
    policy = base + "tenant-policy"
    tokens = base + "tenant-tokens"
    listing = base + "unanswered-questions"
    filtered = listing + "?window=24h&scope=all&limit=100"
    fake = FakeHttp({
        policy: _TENANT_POLICY, tokens: _TENANT_TOKEN,
        filtered: _UNANSWERED, listing: {**_UNANSWERED, "totalUnanswered": 0, "questions": []},
    })
    client = AkumaClient(fake)
    current = client.get_tenant_policy("s%")
    assert isinstance(current, AkumaSourceTenantPolicy)
    assert current.tenant_column == "org_id" and current.policy_revision == 2
    assert current.tenant_schema_prefix is None
    assert client.upsert_tenant_policy("s%", AkumaTenantPolicyInput(
        "column_scope", tenant_column="org_id", tenant_value_type="text",
    )) == current
    issued = client.mint_tenant_token("s%", AkumaTenantTokenRequest(tenant_value="a", ttl_seconds=60))
    assert isinstance(issued, AkumaTenantTokenResponse) and issued.token == "kzt_v1.example"
    result = client.list_unanswered_questions("s%", window="24h", scope="all", limit=100)
    assert isinstance(result, AkumaUnansweredQuestionsResponse) and result.total_unanswered == 2
    assert isinstance(result.questions[0], AkumaUnansweredQuestion)
    assert [q.sample_prompt for q in result.questions] == [None, "Sales?"]
    assert client.list_unanswered_questions("s%").questions == []
    assert fake.calls == [
        ("GET", policy, None),
        ("PUT", policy, {"mode": "column_scope", "tenantColumn": "org_id",
                         "tenantValueType": "text"}, None),
        ("POST", tokens, {"tenantValue": "a", "ttlSeconds": 60}),
        ("GET", filtered, None), ("GET", listing, None),
    ]
    fake.responses[listing] = {**_UNANSWERED, "questions": [{**_UNANSWERED_ITEM, "scoped": False}]}
    assert client.list_unanswered_questions("s%").questions[0].sample_prompt is None

    fake.responses[policy] = {
        **_TENANT_POLICY, "mode": "schema_per_tenant", "tenantColumn": None,
        "tenantValueType": None, "tenantSchemaPrefix": "org_", "sharedReferenceSchemas": ["ref"],
    }
    fake.responses[tokens] = {**_TENANT_TOKEN, "mode": "schema_per_tenant"}
    updated = client.upsert_tenant_policy("s%", AkumaTenantPolicyInput(
        "schema_per_tenant", tenant_schema_prefix="org_", shared_reference_schemas=["ref"],
    ))
    assert updated.shared_reference_schemas == ["ref"]
    client.mint_tenant_token("s%", AkumaTenantTokenRequest(tenant_schema="org_a", ttl_seconds=86400))
    assert fake.calls[-1] == ("POST", tokens, {"tenantSchema": "org_a", "ttlSeconds": 86400})


def test_akuma_tenant_policy_read_modify_write_sends_only_writable_fields():
    path = "/v1/akuma/sources/s/tenant-policy"
    fake = FakeHttp({path: _TENANT_POLICY})
    client = AkumaClient(fake)
    current = client.get_tenant_policy("s")
    current.tenant_column = "account_id"
    fake.responses[path] = {**_TENANT_POLICY, "tenantColumn": "account_id", "policyRevision": 3}
    assert client.upsert_tenant_policy("s", current).policy_revision == 3
    assert fake.calls[-1] == ("PUT", path, {
        "mode": "column_scope", "tenantColumn": "account_id", "tenantValueType": "text",
        "allowedTables": [], "sharedReferenceTables": [], "sharedReferenceSchemas": [],
    }, None)


def test_akuma_tenant_invalid_requests_before_http():
    from kaizen import AkumaTenantPolicyInput, AkumaTenantTokenRequest

    fake = FakeHttp({})
    client = AkumaClient(fake)

    def invalid(method, *args, **kwargs):
        with pytest.raises(KaizenError) as exc:
            method(*args, **kwargs)
        assert exc.value.code == "INVALID_REQUEST"

    for source in (None, "", ".", "..", " x", "x y", "s/1", "s?", "s#", "s\t"):
        invalid(client.get_tenant_policy, source)
        invalid(client.delete_tenant_policy, source)
    column = {"mode": "column_scope", "tenant_column": "org_id", "tenant_value_type": "text"}
    for fields in [
        {"mode": "other"}, {"mode": "column_scope"}, {**column, "tenant_column": " "},
        {**column, "tenant_value_type": "int"}, {**column, "tenant_schema_prefix": "x"},
        {**column, "shared_reference_schemas": ["ref"]},
        {**column, "allowed_tables": [f"public.t{i}" for i in range(101)]},
        {**column, "allowed_tables": ["public.t", "public.t"]},
        {**column, "shared_reference_tables": ["public.t", "public.t"]},
        {**column, "shared_reference_tables": [" "]},
    ]:
        invalid(client.upsert_tenant_policy, "s", AkumaTenantPolicyInput(**fields))
    for fields in [
        {"tenant_column": "x"}, {"tenant_value_type": "text"}, {"rls_session_setting": "app.x"},
        {"allowed_tables": ["public.x"]}, {"shared_reference_tables": ["public.x"]},
        {"shared_reference_schemas": [1]}, {"shared_reference_schemas": "x"},
        {"shared_reference_schemas": ["ref", "ref"]},
    ]:
        invalid(client.upsert_tenant_policy, "s", AkumaTenantPolicyInput("schema_per_tenant", **fields))
    for fields in [{}, {"tenant_value": "x", "tenant_schema": "y"}, {"tenant_value": 1},
                   {"tenant_schema": " "}, {"tenant_value": "", "tenant_schema": "x"}]:
        invalid(client.mint_tenant_token, "s", AkumaTenantTokenRequest(**fields))
    for ttl in (0, 59, 86401, True, 60.5, "60"):
        invalid(client.mint_tenant_token, "s", AkumaTenantTokenRequest(tenant_value="x", ttl_seconds=ttl))
    for fields in ({"window": "1d"}, {"scope": "owner"}, {"limit": 0}, {"limit": 101},
                   {"limit": True}, {"limit": 1.5}):
        invalid(client.list_unanswered_questions, "s", **fields)
    assert fake.calls == []


def test_akuma_tenant_invalid_responses():
    from kaizen import AkumaTenantTokenRequest

    base = "/v1/akuma/sources/s/"
    fake = FakeHttp({})
    client = AkumaClient(fake)
    schema_policy = {
        **_TENANT_POLICY, "mode": "schema_per_tenant",
        "tenantColumn": None, "tenantValueType": None,
    }
    nullable_fields = ("tenantColumn", "tenantValueType", "rlsSessionSetting", "tenantSchemaPrefix")
    for route, method, args, bodies in [
        ("tenant-policy", client.get_tenant_policy, (), [
            *[{k: v for k, v in schema_policy.items() if k != field} for field in nullable_fields],
            {**_TENANT_POLICY, "tenantValueType": None}, {**_TENANT_POLICY, "policyRevision": 0},
            {**_TENANT_POLICY, "updatedAt": False}, {**_TENANT_POLICY, "allowedTables": None},
        ]),
        ("tenant-tokens", client.mint_tenant_token, (AkumaTenantTokenRequest(tenant_value="a"),), [
            {**_TENANT_TOKEN, "mode": "invalid"}, {**_TENANT_TOKEN, "policyRevision": True},
            {**_TENANT_TOKEN, "token": ""}, {**_TENANT_TOKEN, "expiresAt": None},
            {**_TENANT_TOKEN, "token": "other.example"},
        ]),
        ("unanswered-questions", client.list_unanswered_questions, (), [
            {**_UNANSWERED, "totalUnanswered": False}, {**_UNANSWERED, "questions": None},
            *[{**_UNANSWERED, "questions": [q]} for q in [
                {k: v for k, v in _UNANSWERED_ITEM.items() if k != "samplePrompt"},
                {**_UNANSWERED_ITEM, "samplePrompt": 1}, {**_UNANSWERED_ITEM, "scoped": 0},
                {**_UNANSWERED_ITEM, "samplePrompt": "Sales?"},
                {**_UNANSWERED_ITEM, "distinctTenantCount": -1}, {**_UNANSWERED_ITEM, "count": True},
            ]],
        ]),
    ]:
        for body in [None, {}, *bodies]:
            fake.responses[base + route] = body
            with pytest.raises(KaizenError) as exc:
                method("s", *args)
            assert exc.value.code == "INVALID_RESPONSE"


def test_akuma_interactive_tenant_scope():
    from kaizen import AkumaTenantScopeReceipt

    receipt = {
        "mode": "column_ast", "verified": True, "scopedTables": 1, "sharedReferenceTables": 0,
        "rlsArmed": False, "checker": "sql_parser_pg+db_txn",
    }
    completed = {"status": "completed", "result": {"sql": "select 1"}, "tenantScope": receipt}
    assert _interactive(completed).tenant_scope == AkumaTenantScopeReceipt(
        "column_ast", True, 1, 0, False, "sql_parser_pg+db_txn"
    )
    refusal = {"status": "abstained", "code": "tenant_scope_unproven"}
    assert _interactive(refusal).code == "tenant_scope_unproven"
    assert _interactive({"status": "unmatched", "code": "no_match"}).code == "no_match"
    armed = {**receipt, "mode": "column_ast_and_rls", "rlsArmed": True}
    assert _interactive({**completed, "tenantScope": armed}).tenant_scope.rls_armed is True
    mysql = {**receipt, "checker": "sql_parser_mysql"}
    for mode in ("column_ast", "schema_per_tenant"):
        scope = _interactive({**completed, "tenantScope": {**mysql, "mode": mode}}).tenant_scope
        assert (scope.mode, scope.checker, scope.rls_armed) == (mode, "sql_parser_mysql", False)
    clarification = {
        "clarificationToken": "t", "question": "Which?", "expiresAt": _TENANT_NOW,
        "options": [{"id": "1", "label": "a"}, {"id": "2", "label": "b"}],
    }
    for body in [
        {"status": "completed", "result": {}, "code": refusal["code"]},
        {**completed, "code": refusal["code"]}, {**completed, "code": "other"},
        {**completed, "tenantScope": {**armed, "rlsArmed": False}},
        {**completed, "tenantScope": {**armed, "checker": "sql_parser_pg"}},
        {**completed, "tenantScope": {**armed, "mode": "column_ast"}},
        {**completed, "tenantScope": {**armed, "mode": "schema_per_tenant"}},
        {**completed, "tenantScope": {**mysql, "rlsArmed": True}},
        {**completed, "tenantScope": {**mysql, "mode": "column_ast_and_rls"}},
        {**completed, "tenantScope": {**armed, "checker": "sql_parser_mysql"}},
        {**completed, "tenantScope": {**mysql, "checker": "sql_parser_mysql+db_txn"}},
        {**refusal, "tenantScope": receipt}, {**refusal, "code": None}, {**refusal, "code": 1},
        {"status": "needs_clarification", "clarification": clarification, "tenantScope": receipt},
        {**completed, "tenantScope": None}, {**completed, "tenantScope": {}},
        *[{**completed, "tenantScope": {**receipt, **fields}} for fields in [
            {"mode": "other"}, {"checker": "other"}, {"verified": False}, {"verified": 1},
            {"rlsArmed": 0}, {"scopedTables": -1}, {"sharedReferenceTables": True},
            {"unknown": 1},
        ]],
    ]:
        with pytest.raises(KaizenError) as exc:
            _interactive(body)
        assert exc.value.code == "INVALID_RESPONSE"


@pytest.mark.asyncio
@pytest.mark.parametrize("use_async", [False, True])
async def test_akuma_source_operations(use_async):
    from kaizen import (
        AkumaCreateAlertRequest,
        AkumaCreateSavedQueryRequest,
        AkumaCurationInput,
        AkumaEvaluateAlertRequest,
        AkumaRunSavedQueryRequest,
        AkumaUpdateAlertRequest,
        AkumaUpdateSavedQueryRequest,
        AkumaVerifySavedQueryRequest,
        AsyncAkumaClient,
    )

    base = "/v1/akuma/sources/s"
    cur = base + "/curation"
    saved = base + "/saved-queries"
    alerts = base + "/alerts"
    rule = dict(
        id="c",
        entityKind="table",
        entityName="orders",
        displayName="Orders",
        excludedFromQueries=False,
        excludedFromOnboarding=True,
    )
    query = dict(
        id="q",
        sourceId="s",
        name="Count",
        description="",
        prompt="",
        sql="SELECT 1",
        sqlDigest="d",
        dialect="postgres",
        favorite=False,
        verificationStatus="verified",
        verifiedBy="owner",
        verifiedAt="now",
        verifiedSchemaRevision=1,
        verifiedConnectionGeneration=1,
        invalidatedReason="",
        invalidatedAt=None,
        lastRunAt=None,
        createdAt="now",
        updatedAt="now",
    )
    alert = dict(
        id="a",
        sourceId="s",
        name="Zero",
        targetType="verified_query",
        savedQueryId="q",
        schedule="daily",
        endpointId="e",
        conditionType="threshold_lt",
        thresholdValue=0,
        status="active",
        cooldownMinutes=0,
        lastValue=None,
        pauseReason=None,
        lastEvaluatedAt=None,
        lastTriggeredAt=None,
        lastError=None,
        nextRunAt="later",
        createdAt="now",
        updatedAt="now",
    )
    event = dict(
        id="ev",
        ruleId="a",
        status="dry_run",
        matched=False,
        value=0,
        reason=None,
        createdAt="now",
        deliveryStatus=None,
        attempts=0,
        lastResponseCode=None,
    )
    fake = FakeHttp(
        {
            ("GET", cur): {"sourceId": "s", "rules": [rule]},
            ("PUT", cur): rule,
            ("GET", saved): {"sourceId": "s", "queries": [query]},
            ("POST", saved): query,
            saved + "/q": query,
            saved + "/q/verify": query,
            saved + "/q/unverify": query,
            saved + "/q/run": dict(query, rows=[{"n": 1}], truncated=False),
            ("GET", alerts): {"sourceId": "s", "alerts": [alert]},
            ("POST", alerts): alert,
            alerts + "/a": alert,
            alerts + "/a/events": {"events": [event]},
            alerts + "/a/evaluate": event,
        }
    )
    fake.delete_no_content = lambda path: fake.calls.append(("DELETE", path))
    client = AkumaClient(fake)
    if use_async:
        client = AsyncAkumaClient(client)

    async def call(method, *args):
        response = getattr(client, method)("s", *args)
        return await response if use_async else response

    assert (await call("list_curation")).rules[0].entity_name == "orders"
    assert (
        await call(
            "upsert_curation_rule",
            AkumaCurationInput("table", "orders", excluded_from_onboarding=True),
        )
    ).id == "c"
    assert (await call("list_saved_queries")).queries[0].id == "q"
    await call("create_saved_query", AkumaCreateSavedQueryRequest("Count", "SELECT 1"))
    await call("update_saved_query", "q", AkumaUpdateSavedQueryRequest(favorite=False))
    await call("verify_saved_query", "q", AkumaVerifySavedQueryRequest("d"))
    run = await call("run_saved_query", "q", AkumaRunSavedQueryRequest(require_verified=True))
    assert run.rows == [{"n": 1}] and run.verification_status == "verified"
    assert (await call("list_alerts")).alerts[0].last_value is None
    created = await call(
        "create_alert",
        AkumaCreateAlertRequest(
            "Zero",
            "verified_query",
            "e",
            "daily",
            "threshold_lt",
            saved_query_id="q",
            threshold_value=0,
            cooldown_minutes=0,
        ),
    )
    assert created.cooldown_minutes == 0
    assert not (await call("evaluate_alert", "a", AkumaEvaluateAlertRequest(True))).matched
    assert (await call("list_alert_events", "a")).events[0].value == 0
    await call("update_alert", "a", AkumaUpdateAlertRequest("paused"))
    await call("unverify_saved_query", "q")
    await call("delete_alert", "a")
    await call("delete_saved_query", "q")
    await call("delete_curation_rule", "c")
    assert fake.calls[4][2] == {"favorite": False}
    assert fake.calls[5][2] == {"expectedSqlDigest": "d"}
    assert fake.calls[6][2] == {"requireVerified": True}
    assert fake.calls[8][2]["thresholdValue"] == fake.calls[8][2]["cooldownMinutes"] == 0
    assert fake.calls[9][2] == {"dryRun": True}
    assert fake.calls[-3:] == [
        ("DELETE", alerts + "/a"),
        ("DELETE", saved + "/q"),
        ("DELETE", cur + "/c"),
    ]


class ExecuteVerifiedTests(unittest.IsolatedAsyncioTestCase):
    sql = "SELECT 1 AS id"
    tenant = "  a'b "
    timeout = "SELECT pg_catalog.set_config('statement_timeout', %s, true)"
    rls = "SELECT pg_catalog.set_config(%s, %s, true)"

    def setUp(self):
        self.client = AkumaClient(FakeHttp({}))
        self.scope = AkumaTenantScopeReceipt("column_ast", True, 1, 0, False, "sql_parser_pg")
        self.reply = AkumaInteractiveQueryResponse(
            # One terminator and outer whitespace are dropped before execution.
            "completed", result=AkumaQueryResponse(f" {self.sql} ;\n"), tenant_scope=self.scope
        )

    def dbapi(self, autocommit, asynchronous=False, fail=False):
        calls = []

        def execute(*args):
            calls.append(args)
            if fail and args[0] == self.sql:
                raise ValueError("query failed")
            if args[0] in ("ROLLBACK", "rollback"):
                raise RuntimeError("rollback failed")

        def method(fn):
            return AsyncMock(side_effect=fn) if asynchronous else fn

        cur = SimpleNamespace(
            description=[("id",)],
            execute=method(execute),
            fetchall=method(lambda: [(1,), {"id": 2}]),
            close=method(lambda: calls.append(("close",))),
        )
        conn = SimpleNamespace(
            autocommit=autocommit,
            cursor=lambda: cur,
            commit=method(lambda: execute("commit")),
            rollback=method(lambda: execute("rollback")),
        )
        return conn, calls

    async def test_dbapi(self):
        for asynchronous in (False, True):
            for auto in (False, True):
                for fail in (False, True):
                    with self.subTest(asynchronous=asynchronous, autocommit=auto, fail=fail):
                        conn, calls = self.dbapi(auto, asynchronous, fail)
                        if asynchronous and auto:
                            conn.cursor = AsyncMock(return_value=conn.cursor())
                        options = {"tenant_id": self.tenant}
                        expected = [("BEGIN READ ONLY" if auto else "SET TRANSACTION READ ONLY",)]
                        if auto:
                            options.update(rls_setting="app.tenant", timeout_ms=2111)
                            expected.extend([
                                (self.timeout, ("2111ms",)),
                                (self.rls, ("app.tenant", self.tenant)),
                            ])
                        else:
                            expected.append((self.timeout, ("5000ms",)))

                        async def run():
                            if asynchronous:
                                return await self.client.execute_verified_async(
                                    self.reply, conn, **options
                                )
                            return self.client.execute_verified(self.reply, conn, **options)

                        if fail:
                            with self.assertRaisesRegex(ValueError, "query failed"):
                                await run()
                            end = "ROLLBACK" if auto else "rollback"
                        else:
                            self.assertEqual(await run(), [{"id": 1}, {"id": 2}])
                            end = "COMMIT" if auto else "commit"
                        self.assertEqual(calls, expected + [(self.sql,), (end,), ("close",)])

    async def test_asyncpg(self):
        calls = []

        class Transaction:
            async def __aenter__(self):
                calls.append("begin")

            async def __aexit__(self, kind, exc, tb):
                if exc:
                    calls.append("rollback")
                    raise RuntimeError("rollback failed")
                calls.append("commit")

        conn = SimpleNamespace(
            transaction=Mock(return_value=Transaction()),
            execute=AsyncMock(side_effect=lambda *args: calls.append(args)),
            fetch=AsyncMock(side_effect=lambda sql: calls.append(sql) or [{"id": 1}]),
            is_in_transaction=lambda: False,
        )
        client = AsyncAkumaClient(self.client)
        scope = replace(self.scope, mode="schema_per_tenant", scoped_tables=0,
                        shared_reference_tables=1)
        rows = await client.execute_verified(
            replace(self.reply, tenant_scope=scope), conn, tenant_id=self.tenant,
            rls_setting="app.tenant", timeout_ms=300000,
        )
        self.assertEqual(rows, [{"id": 1}])
        conn.transaction.assert_called_once_with(readonly=True)
        self.assertEqual(calls, [
            "begin", ("SELECT pg_catalog.set_config('statement_timeout', $1, true)", "300000ms"),
            ("SELECT pg_catalog.set_config($1, $2, true)", "app.tenant", self.tenant),
            self.sql, "commit",
        ])
        conn.fetch.side_effect = ValueError("query failed")
        with self.assertRaisesRegex(ValueError, "query failed"):
            await client.execute_verified(self.reply, conn, tenant_id=self.tenant)
        self.assertEqual(calls[-1], "rollback")
        # asyncpg.Record.keys() yields every column name, including repeats.
        record = SimpleNamespace(keys=lambda: iter(["id", "id"]))
        conn.fetch.side_effect = None
        conn.fetch.return_value = [record]
        with self.assertRaisesRegex(KaizenError, "duplicate column") as error:
            await client.execute_verified(self.reply, conn, tenant_id=self.tenant)
        self.assertEqual(error.exception.code, "INVALID_RESPONSE")
        self.assertEqual(calls[-1], "rollback")

    async def run_dbapi(self, conn, asynchronous):
        if asynchronous:
            return await self.client.execute_verified_async(
                self.reply, conn, tenant_id=self.tenant
            )
        return self.client.execute_verified(self.reply, conn, tenant_id=self.tenant)

    async def test_requires_idle_connection(self):
        def psycopg2_status(conn, status):
            conn.get_transaction_status = lambda: status

        def psycopg3_status(conn, status):
            conn.info = SimpleNamespace(transaction_status=status)

        for asynchronous in (False, True):
            for expose in (psycopg2_status, psycopg3_status):
                for status in range(5):
                    with self.subTest(asynchronous=asynchronous, expose=expose, status=status):
                        conn, calls = self.dbapi(False, asynchronous)
                        expose(conn, status)
                        if status == 0:
                            self.assertEqual(
                                await self.run_dbapi(conn, asynchronous), [{"id": 1}, {"id": 2}]
                            )
                            continue
                        with self.assertRaisesRegex(KaizenError, "must be idle") as error:
                            await self.run_dbapi(conn, asynchronous)
                        self.assertEqual(error.exception.code, "INVALID_REQUEST")
                        self.assertEqual(calls, [])

        conn = SimpleNamespace(
            transaction=Mock(), fetch=AsyncMock(), is_in_transaction=lambda: True
        )
        with self.assertRaisesRegex(KaizenError, "must be idle") as error:
            await self.run_dbapi(conn, True)
        self.assertEqual(error.exception.code, "INVALID_REQUEST")
        conn.transaction.assert_not_called()

    async def test_duplicate_columns(self):
        for asynchronous in (False, True):
            for auto in (False, True):
                with self.subTest(asynchronous=asynchronous, autocommit=auto):
                    conn, calls = self.dbapi(auto, asynchronous)
                    # Mapping rows have already dropped the first value.
                    conn.cursor().description = [("id",), ("total",), ("id",)]
                    with self.assertRaisesRegex(KaizenError, "duplicate column") as error:
                        await self.run_dbapi(conn, asynchronous)
                    self.assertEqual(error.exception.code, "INVALID_RESPONSE")
                    self.assertEqual(
                        calls[-2:], [("ROLLBACK" if auto else "rollback",), ("close",)]
                    )

    async def test_close_failure(self):
        for asynchronous in (False, True):
            for fail in (False, True):
                with self.subTest(asynchronous=asynchronous, fail=fail):
                    conn, calls = self.dbapi(False, asynchronous, fail)
                    failing = AsyncMock if asynchronous else Mock
                    conn.cursor().close = failing(side_effect=RuntimeError("close failed"))
                    # Only a successful run reports the cleanup failure.
                    error = (ValueError, "query failed") if fail else (RuntimeError, "close failed")
                    with self.assertRaisesRegex(*error):
                        await self.run_dbapi(conn, asynchronous)
                    self.assertEqual(calls[-1], ("rollback" if fail else "commit",))

    async def test_invalid_before_connecting(self):
        bad = [None, replace(self.reply, code="error"), replace(self.reply, result=None),
               replace(self.reply, tenant_scope=None)]
        for status in ("abstained", "rejected", "needs_clarification", "future"):
            bad.append(replace(self.reply, status=status))
        for sql in ("", "  ", None, 1, ";", self.sql + ";;", self.sql + "; ;",
                    "COMMIT; DELETE FROM invoices", "COMMIT; DELETE FROM invoices;",
                    "SELECT ';' AS id"):
            bad.append(replace(self.reply, result=AkumaQueryResponse(sql)))
        bad.append(replace(self.reply, result=AkumaQueryResponse(self.sql, error="bad")))
        for field, values in {
            "mode": ["bad", "column_ast_and_rls"], "verified": [False, 1],
            "checker": ["bad"], "rls_armed": [True, 0], "scoped_tables": [-1, 0, True, 1.5],
            "shared_reference_tables": [-1, False, 1.1],
        }.items():
            for value in values:
                scope = replace(self.scope, **{field: value})
                bad.append(replace(self.reply, tenant_scope=scope))
        armed = replace(self.scope, mode="column_ast_and_rls", rls_armed=True,
                        checker="sql_parser_pg+db_txn")
        armed_reply = replace(self.reply, tenant_scope=armed)
        cases = [(reply, {"tenant_id": self.tenant}) for reply in [*bad, armed_reply]]
        cases.append((armed_reply, {"tenant_id": self.tenant, "rls_setting": ""}))
        for field, values in {
            "tenant_id": ["", " ", "a\0b", 1, None],
            "timeout_ms": [True, 0, -1, 1.5, float("nan"), float("inf"), 300001],
            "rls_setting": ["app.x';--", "a.b\n", "a", "A.b", "a." + "t" * 64, False],
        }.items():
            for value in values:
                cases.append((self.reply, {"tenant_id": self.tenant, field: value}))
        for reply, options in cases:
            for asynchronous in (False, True):
                with self.subTest(reply=reply, options=options, asynchronous=asynchronous):
                    with self.assertRaises(KaizenError) as error:
                        if asynchronous:
                            await self.client.execute_verified_async(reply, object(), **options)
                        else:
                            self.client.execute_verified(reply, object(), **options)
                    self.assertEqual(error.exception.code, "INVALID_REQUEST")


class ExecuteVerifiedMySQLTests(unittest.IsolatedAsyncioTestCase):
    sql = "SELECT i.id FROM `billing`.`invoices` i WHERE i.tenant_id = CAST('a--b#\"@%s' AS BINARY)"

    def setUp(self):
        self.client = AkumaClient(FakeHttp({}))
        self.scope = AkumaTenantScopeReceipt("column_ast", True, 1, 0, False, "sql_parser_mysql")
        self.reply = AkumaInteractiveQueryResponse(
            "completed", result=AkumaQueryResponse(f" {self.sql} ;\n"), tenant_scope=self.scope
        )

    def connect(self, version="8.0.46", saved=0, failures=None, asynchronous=False,
                mode="ANSI_QUOTES,IGNORE_SPACE,NO_BACKSLASH_ESCAPES", charset="utf8mb4",
                connection=None, columns=("id",)):
        """A driver connection. fetchall() fails without a result set, as Connector/Python does."""
        calls = []
        cur = SimpleNamespace(description=None)

        def execute(*args):
            calls.append(args[0] if len(args) == 1 else args)
            cur.description = None
            if failures and args[0] in failures:
                raise failures[args[0]]
            if args[0].startswith("SELECT"):
                names = {"SELECT VERSION()": ["v"], self.sql: columns}.get(
                    args[0], ["m", "c", "n", "t"]
                )
                cur.description = [(name, None) for name in names]

        def fetchall():
            if cur.description is None:
                raise AssertionError("no result set")
            return [{
                "SELECT VERSION()": (version,), self.sql: {"id": 1},
            }.get(calls[-1], (mode, charset, connection or charset, saved))]

        def method(fn):
            return AsyncMock(side_effect=fn) if asynchronous else fn

        cur.execute, cur.fetchall = method(execute), method(fetchall)
        cur.close = method(lambda: calls.append("close cursor"))
        # On PyMySQL and mysqlclient, autocommit is a method.
        conn = SimpleNamespace(
            cursor=lambda: cur, autocommit=Mock(), commit=Mock(), rollback=Mock(),
            close=lambda: calls.append("close"), get_transaction_status=lambda: True,  # aiomysql
        )
        if not asynchronous:
            conn._sock, far = socket.socketpair()
            self.addCleanup(far.close)
            self.addCleanup(conn._sock.close)
        return conn, calls

    def sequence(self, name, limit, restored):
        return [
            "SELECT VERSION()",
            "SELECT @@session.sql_mode, @@character_set_client, @@character_set_connection,"
            f" @@session.{name}",
            "SET TRANSACTION READ ONLY", "START TRANSACTION READ ONLY",
            f"SET SESSION {name} = {limit}", self.sql, "ROLLBACK",
            f"SET SESSION {name} = {restored}", "close cursor",
        ]

    async def run_reply(self, conn, asynchronous=False, reply=None, **options):
        options = {"tenant_id": "a--b", **options}
        if asynchronous:
            return await AsyncAkumaClient(self.client).execute_verified(
                reply or self.reply, conn, **options
            )
        return self.client.execute_verified(reply or self.reply, conn, **options)

    async def test_sequence(self):
        mysql, maria = "max_execution_time", "max_statement_time"
        for version, saved, timeout_ms, name, limit, restored in [
            ("8.0.46", 0, 5000, mysql, "5000", "0"),
            (b"8.4.3", b"900", 1234, mysql, "900", "900"),
            ("8.0.mysql_aurora.3.08.0", 60000, 1234, mysql, "1234", "60000"),
            ("9.1.0", "4294967295", 300000, mysql, "300000", "4294967295"),
            ("11.4.14-MariaDB-log", 0.0, 5000, maria, "5.000", "0.000000"),
            ("10.6.20-MariaDB", 0.000001, 1, maria, "0.000001", "0.000001"),
            ("5.5.5-10.11.6-MariaDB", Decimal("30.500000"), 1234, maria, "1.234", "30.500000"),
        ]:
            for asynchronous in (False, True):
                with self.subTest(version=version, asynchronous=asynchronous):
                    conn, calls = self.connect(version, saved, asynchronous=asynchronous)
                    if asynchronous:
                        conn.cursor = AsyncMock(return_value=conn.cursor())
                    rows = await self.run_reply(conn, asynchronous, timeout_ms=timeout_ms,
                                                rls_setting="" if asynchronous else None)
                    self.assertEqual(rows, [{"id": 1}])
                    self.assertEqual(calls, self.sequence(name, limit, restored))
                    for unused in (conn.autocommit, conn.commit, conn.rollback):
                        unused.assert_not_called()

    async def test_cleanup(self):
        failed, cleanup = ValueError("query failed"), RuntimeError("cleanup failed")
        restore = "SET SESSION max_execution_time = 0"
        for failures, error, closed in [
            ({self.sql: failed}, failed, False),
            ({"START TRANSACTION READ ONLY": failed}, failed, False),
            ({"SET SESSION max_execution_time = 5000": failed}, failed, False),
            ({"SET TRANSACTION READ ONLY": failed}, failed, True),
            ({self.sql: failed, "ROLLBACK": cleanup}, failed, True),
            ({self.sql: failed, restore: cleanup}, failed, True),
            ({"ROLLBACK": cleanup}, cleanup, True),
            ({restore: cleanup}, cleanup, True),
            # A half-read reply makes any further statement unsafe.
            ({self.sql: KeyboardInterrupt()}, None, True),
            ({"SELECT VERSION()": asyncio.CancelledError()}, None, True),
            ({self.sql: failed, "ROLLBACK": asyncio.CancelledError()}, None, True),
        ]:
            for asynchronous in (False, True):
                with self.subTest(failures=failures, asynchronous=asynchronous):
                    conn, calls = self.connect(failures=failures, asynchronous=asynchronous)
                    want = error or list(failures.values())[-1]
                    with self.assertRaises(type(want)) as raised:
                        # A task would turn KeyboardInterrupt into a loop exit.
                        await self.run_reply(conn, asynchronous)
                    self.assertIs(raised.exception, want)
                    self.assertEqual(calls[-1], "close cursor")
                    self.assertEqual("close" in calls, closed)
                    if not closed:
                        self.assertEqual(calls[-3:-1], ["ROLLBACK", restore])

    async def test_discards_pooled_connections(self):
        for names, used in [
            (("invalidate", "disconnect", "close"), "invalidate"),
            (("disconnect", "close"), "disconnect"),
        ]:
            conn, calls = self.connect(failures={"ROLLBACK": RuntimeError("cleanup failed")})
            for name in names:
                setattr(conn, name, Mock(side_effect=RuntimeError("close failed")))
            with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
                await self.run_reply(conn)
            self.assertEqual([n for n in names if getattr(conn, n).called], [used])

    async def test_open_transaction_is_untouched(self):
        by_errno = ValueError("in progress")
        by_errno.errno = 1568
        for error in (ValueError(1568, "in progress"), by_errno):
            for asynchronous in (False, True):
                conn, calls = self.connect(
                    failures={"SET TRANSACTION READ ONLY": error}, asynchronous=asynchronous
                )
                with self.assertRaisesRegex(KaizenError, "must be idle") as raised:
                    await self.run_reply(conn, asynchronous)
                self.assertEqual(raised.exception.code, "INVALID_REQUEST")
                self.assertEqual(calls[-2:], ["SET TRANSACTION READ ONLY", "close cursor"])

    async def test_refuses_server_and_session(self):
        accented = replace(self.reply, result=AkumaQueryResponse("SELECT id FROM t WHERE n = 'é'"))
        for options, reply in [
            *[({"version": v}, None) for v in
              ("", None, "5.7.44", "10.5.27-MariaDB", "PostgreSQL 16.4 on aarch64")],
            *[({"saved": v}, None) for v in (-1, None, "", 0.5, "0; DROP TABLE t", "99999999999")],
            *[({"version": "11.4.14-MariaDB", "saved": v}, None) for v in (-1, "", "1e-7", "٣")],
            *[({"version": "11.4.14-MariaDB", "mode": m}, None) for m in
              ("ANSI_QUOTES,ORACLE", "REAL_AS_FLOAT,PIPES_AS_CONCAT,ANSI", "high_not_precedence")],
            ({"charset": "latin1"}, accented),
            ({"charset": "latin1", "connection": "utf8mb4"}, accented),
            ({"charset": "utf8mb4", "connection": "latin1"}, accented),
        ]:
            with self.subTest(options=options):
                conn, calls = self.connect(**options)
                with self.assertRaises(KaizenError) as raised:
                    await self.run_reply(conn, reply=reply)
                self.assertEqual(raised.exception.code, "INVALID_REQUEST")
                self.assertFalse([c for c in calls if c.startswith(("SET", "START", "ROLLBACK"))])
                self.assertNotIn("close", calls)

    async def test_accepts_not_equal_and_literal_operators(self):
        self.sql = "SELECT id FROM t WHERE name != 'é || && !'"
        conn, _ = self.connect()
        reply = replace(self.reply, result=AkumaQueryResponse(self.sql))
        self.assertEqual(await self.run_reply(conn, reply=reply), [{"id": 1}])

    async def test_refuses_multiple_statements(self):
        for flag, asynchronous, refused in [
            (1 << 16, False, True), (1 << 16 | 1 << 17, False, True), (1 << 17, False, False),
            ("65536", False, False),
            # aiomysql always sets it.
            (1 << 16, True, False),
        ]:
            with self.subTest(flag=flag, asynchronous=asynchronous):
                conn, calls = self.connect(asynchronous=asynchronous)
                conn.client_flag = flag
                if refused:
                    with self.assertRaisesRegex(KaizenError, "multi_statements=False"):
                        await self.run_reply(conn, asynchronous)
                    self.assertEqual(calls, [])
                else:
                    self.assertEqual(await self.run_reply(conn, asynchronous), [{"id": 1}])

    async def test_refuses_result_shape(self):
        # MySQL allows SELECT 1 AS id, 2 AS id, which a dict cannot hold.
        for columns in (("id", "id"), ()):
            for asynchronous in (False, True):
                conn, calls = self.connect(columns=columns, asynchronous=asynchronous)
                with self.assertRaises(KaizenError) as raised:
                    await self.run_reply(conn, asynchronous)
                self.assertEqual(raised.exception.code, "INVALID_RESPONSE")
                self.assertEqual(calls[-3:-1], ["ROLLBACK", "SET SESSION max_execution_time = 0"])

    async def test_invalid_before_any_statement(self):
        cases = [(replace(self.reply, result=AkumaQueryResponse(sql)), {}) for sql in (
            "SELECT 1 -- x", "SELECT 1 # x", "SELECT /*! 1 */ 1", "SELECT 1 /*M! + 1 */",
            'SELECT "a"', "SELECT 'a\\' AS id", "SELECT 'a", "SELECT `a", "SELECT `a#b`",
            "SELECT 1; SELECT 2", "SELECT ';'",
            "SELECT 1 || 2", "SELECT 1 && 2", "SELECT !1", "SELECT 1 !", "SELECT 1 ! = 2",
        )]
        for fields in ({"rls_armed": True}, {"mode": "column_ast_and_rls", "rls_armed": True},
                       {"checker": "sql_parser_mysql+db_txn"}, {"scoped_tables": 0}):
            cases.append((replace(self.reply, tenant_scope=replace(self.scope, **fields)), {}))
        cases += [(self.reply, options) for options in
                  ({"rls_setting": "app.tenant"}, {"tenant_id": " "}, {"timeout_ms": 0})]
        for asynchronous in (False, True):
            conn, calls = self.connect(asynchronous=asynchronous)
            for reply, options in cases:
                with self.subTest(reply=reply, options=options):
                    with self.assertRaises(KaizenError) as raised:
                        await self.run_reply(conn, asynchronous, reply, **options)
                    self.assertEqual(raised.exception.code, "INVALID_REQUEST")
            # psycopg opens a transaction for any statement, even SELECT VERSION().
            for fields in ({"info": SimpleNamespace(transaction_status=0)}, {"cursor": None}):
                other = SimpleNamespace(**{**vars(conn), **fields})
                with self.assertRaisesRegex(KaizenError, "Expected a MySQL connection"):
                    await self.run_reply(other, asynchronous)
            self.assertEqual(calls, [])

    async def test_a_hidden_socket_is_refused(self):
        conn, calls = self.connect()
        conn.cursor = Mock()  # in the C extension of Connector/Python this sends a ping
        for hidden in ({"_sock": None}, {"_sock": None, "_socket": None, "_cmysql": object()}):
            vars(conn).update(hidden)
            with self.assertRaisesRegex(KaizenError, "use_pure=True") as raised:
                await self.run_reply(conn)
            self.assertEqual(raised.exception.code, "INVALID_REQUEST")
        conn.cursor.assert_not_called()
        self.assertEqual(calls, [])
