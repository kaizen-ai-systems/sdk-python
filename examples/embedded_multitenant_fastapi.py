"""Embedded multi-tenant Kai, end to end: a backend handler that lets a signed-in
customer ask questions about their own organization's data only.

`ask_kai` needs only `kaizen-ai-sdk` and returns (HTTP status, JSON body), so it
fits any framework. An optional FastAPI route is sketched at the bottom.
First set a tenant policy on your PostgreSQL source once (see the README).
"""

import logging
import os
from dataclasses import asdict
from typing import Any

from kaizen import AkumaTenantTokenRequest, KaizenClient, KaizenError, KaizenRateLimitError

logger = logging.getLogger(__name__)


def ask_kai(tenant_id: str, prompt: str) -> tuple[int, dict[str, Any]]:
    # 1. tenant_id comes from your verified server-side session. Never trust a
    #    tenant id sent by the client in the body, the query string or a header.
    if not tenant_id:
        return 401, {"error": "Sign in to ask Kai."}
    if not prompt.strip():
        return 400, {"error": "Enter a question."}

    # 2. The owner key and source ID stay in server env. The browser never sees them.
    api_key, source_id = os.environ.get("KAIZEN_API_KEY"), os.environ.get("KAIZEN_SOURCE_ID")
    if not api_key or not source_id:
        return 500, {"error": "Kai is not configured."}

    try:
        # Mint a short-lived kzt_v1. token bound to this one tenant and source.
        # (For a schema_per_tenant policy, pass tenant_schema instead of tenant_value.)
        base_url = os.getenv("KAIZEN_API_BASE_URL", "https://api.kaizenaisystems.com")
        with KaizenClient(api_key=api_key, base_url=base_url) as owner:
            request = AkumaTenantTokenRequest(tenant_value=tenant_id, ttl_seconds=300)
            minted = owner.akuma.mint_tenant_token(source_id, request)

        # 3. Ask with the tenant token only. It fixes the source and the tenant,
        #    so send no source_id and no guardrails.
        with KaizenClient(api_key=minted.token, base_url=base_url) as kai:
            reply = kai.akuma.query_interactive("postgres", prompt, mode="sql-and-results")
    except KaizenError as error:
        # Log only the HTTP status and request ID. Error messages can name your
        # schema, so keep them out of logs and out of the response.
        logger.error("ask-kai: failed status=%s request_id=%s", error.status, error.request_id)
        status = 429 if isinstance(error, KaizenRateLimitError) else 502
        return status, {"error": "Kai is unavailable. Try again shortly."}

    # 4. Branch on status. Only `completed` with a verified receipt carries an answer.
    #    Fail closed: without the server's proof of tenant isolation, show nothing.
    if (
        reply.status == "completed"
        and reply.result is not None
        and reply.tenant_scope is not None
        and reply.tenant_scope.verified is True
    ):
        return 200, {
            "status": "completed",
            "sql": reply.result.sql,  # optional: omit sql if your UI does not display generated SQL
            "rows": reply.result.rows or [],
            # Meanings the server proved the SQL used. Send display fields only:
            # who confirmed a meaning, when, and its record IDs stay on the server.
            "confirmed_semantics": [
                {
                    "source_table": item.source_table,
                    "source_column": item.source_column,
                    "proof_kind": item.proof_kind,
                }
                for item in reply.confirmed_semantics or []
            ],
            # The value-free proof receipt of tenant isolation.
            "tenant_scope": asdict(reply.tenant_scope),
        }
    if reply.status == "abstained":
        # Fail closed: Kai could not prove an answer, so present none.
        # tenant_scope_unproven means it could not prove the SQL stays inside this tenant.
        unproven = reply.code == "tenant_scope_unproven"
        return 200, {"status": "abstained", "tenant_scope_unproven": unproven}
    if reply.status == "needs_clarification" and reply.clarification is not None:
        # Carries question, options, clarification_token and expires_at. To answer,
        # mint a token for the same tenant and call kai.akuma.consume_clarification(
        # clarification_token, option_id, idempotency_key). A retry resends the same key.
        return 200, {"status": "needs_clarification", "clarification": asdict(reply.clarification)}
    if reply.status == "rejected":
        # A rejected result's SQL and error text are unverified and can name
        # your schema. Never forward or log them. Log the status alone.
        logger.warning("ask-kai: rejected")
        return 200, {"status": "rejected", "error": "Kai could not answer that question."}
    # Statuses are extensible. Treat an unknown one, or a completed reply
    # without a verified receipt, as no answer.
    return 200, {"status": "unsupported", "error": "Kai could not answer that question."}


# Optional FastAPI route (pip install fastapi). `current_tenant_id` is your own
# dependency: it reads the verified server-side session and returns its organization.
#
#   from fastapi import Body, Depends, FastAPI
#   from fastapi.responses import JSONResponse
#
#   app = FastAPI()
#
#   @app.post("/api/ask-kai")
#   def ask_kai_route(prompt: str = Body(embed=True), tenant: str = Depends(current_tenant_id)):
#       status, payload = ask_kai(tenant, prompt)
#       return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})
