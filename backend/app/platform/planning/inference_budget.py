"""Local reservation/accounting; never infer a zero price from missing usage."""

import asyncio
import hashlib
import json
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

import httpx
from uuid6 import uuid7

active_budget = ContextVar("fablis_inference_budget", default=None)
inference_context = ContextVar("fablis_inference_context", default=None)


async def cached_call(context, fingerprint):
    from app.platform.persistence.database import factory, one, set_tenant

    async with factory()() as db, db.begin():
        await set_tenant(db, context["workspace_id"])
        row = await one(
            db,
            """SELECT id,evidence FROM inference_records
            WHERE job_id=:jid AND evidence->>'request_key'=:key
            AND evidence->>'request_fingerprint'=:fingerprint AND evidence->>'status'='ok'
            AND evidence ? 'response' AND created_at>now()-interval '24 hours'
            ORDER BY created_at DESC LIMIT 1""",
            jid=UUID(context["job_id"]),
            key=context["request_key"],
            fingerprint=fingerprint,
        )
        return row


async def persist_call(record, context, max_calls=None, max_tokens=None, max_cost=None):
    from app.platform.persistence.database import factory, one, query, set_tenant

    async with factory()() as db, db.begin():
        await set_tenant(db, context["workspace_id"])
        if max_calls is not None:
            await query(
                db,
                "SELECT pg_advisory_xact_lock(hashtext(:key))",
                key="inference:" + context["job_id"],
            )
            rows = await query(
                db,
                """SELECT evidence FROM inference_records WHERE job_id=:job
                AND evidence->>'request_key'=:key""",
                job=UUID(context["job_id"]),
                key=context["request_key"],
            )
            previous = [row[0] for row in rows]
            if max_cost is not None:
                all_records = await query(
                    db,
                    "SELECT evidence FROM inference_records WHERE job_id=:job",
                    job=UUID(context["job_id"]),
                )
                costs = [row[0] for row in all_records]
                if any(r.get("cost") is None and r.get("reserved_cost") is None for r in costs):
                    raise ValueError(
                        "Historical inference cost is unknown; cannot enforce dollar cap"
                    )
                spent = sum(Decimal(r.get("cost") or r["reserved_cost"]) for r in costs)
                if spent + Decimal(record["reserved_cost"]) > max_cost:
                    raise ValueError("Durable inference cost cap is exhausted")
            if (
                len(previous) >= max_calls
                or sum(
                    r.get("budget_tokens", r.get("actual_tokens", r["reserved_tokens"]))
                    for r in previous
                )
                + record["reserved_tokens"]
                > max_tokens
            ):
                raise ValueError("Durable inference call/token budget is exhausted")
            if any(
                r.get("request_fingerprint") == record["request_fingerprint"]
                and r["status"] in {"started", "unknown_completion"}
                for r in previous
            ):
                raise ValueError(
                    "Identical inference has unknown completion; explicit recovery required"
                )
        if not await one(db, "SELECT id FROM jobs WHERE id=:id", id=UUID(context["job_id"])):
            raise ValueError("Inference job is not in this workspace")
        await query(
            db,
            """INSERT INTO inference_records(id,workspace_id,job_id,purpose,evidence)
            VALUES (:id,:wid,:jid,:purpose,CAST(:evidence AS jsonb))
            ON CONFLICT(id) DO UPDATE SET evidence=EXCLUDED.evidence""",
            id=UUID(record["id"]),
            wid=UUID(context["workspace_id"]),
            jid=UUID(context["job_id"]),
            evidence=json.dumps(record),
            purpose=context.get("purpose", "planning"),
        )


@contextmanager
def verification_scope(job, plan):
    """All image checks for one approved plan share a durable call/token budget."""
    token = inference_context.set(
        {
            "workspace_id": str(job["workspace_id"]),
            "job_id": str(job["id"]),
            "request_key": "verification:" + str(plan["id"]),
            "purpose": "verification",
            "max_cost": plan["task_spec"].get("constraints", {}).get("max_inference_cost_usd"),
        }
    )
    try:
        yield
    finally:
        inference_context.reset(token)


async def verification_post(client, url, **kwargs):
    from app.core.settings import get_settings

    if not get_settings().external_inference_enabled:
        raise ValueError(
            "External visual inference is disabled; explicit visual review is required"
        )
    settings = get_settings()
    context = inference_context.get() or {}
    budget = InferenceBudget(
        settings.verifier_max_calls,
        settings.verifier_max_tokens,
        max_cost=Decimal(str(context["max_cost"])) if context.get("max_cost") else None,
        input_rate=settings.planner_input_usd_per_million,
        output_rate=settings.planner_output_usd_per_million,
    )
    record = await asyncio.to_thread(budget.reserve, kwargs.get("json", {}))
    if record["status"] == "cache_hit":
        return httpx.Response(
            200,
            json=record["cache_response"],
            request=httpx.Request("POST", url),
            extensions={"fablis_inference_record": record},
        )
    try:
        response = await client.post(url, **kwargs)
    except httpx.HTTPError:
        await asyncio.to_thread(budget.finish, record)
        raise
    await asyncio.to_thread(budget.finish, record, response)
    response.extensions["fablis_inference_record"] = record
    return response


async def invalidate_response(response):
    """Keep actual billing evidence, but never replay a schema-invalid response."""
    record = getattr(response, "extensions", {}).get("fablis_inference_record")
    context = inference_context.get()
    if not record:
        return
    if record.get("status") == "cache_hit":
        identifier = record.get("source_record_id")
        record["cache_invalid"] = True
    else:
        identifier = record.get("id")
        record["status"] = "invalid_response"
    if not context or not identifier:
        return
    from app.platform.persistence.database import factory, query, set_tenant

    async with factory()() as db, db.begin():
        await set_tenant(db, context["workspace_id"])
        await query(
            db,
            """UPDATE inference_records SET evidence=jsonb_set(evidence,'{status}',
            '"invalid_response"'::jsonb) WHERE id=:id AND job_id=:job""",
            id=UUID(identifier),
            job=UUID(context["job_id"]),
        )


@dataclass
class InferenceBudget:
    max_calls: int
    max_tokens: int
    calls: int = 0
    tokens: int = 0
    records: list = field(default_factory=list)
    max_cost: Decimal | None = None
    input_rate: Decimal | None = None
    output_rate: Decimal | None = None

    @property
    def external_calls(self):
        return sum(
            r.get("provider") != "ollama" for r in self.records if r.get("status") != "cache_hit"
        )

    def summaries(self):
        return [
            {
                key: value
                for key, value in record.items()
                if key not in {"response", "cache_response", "started"}
            }
            for record in self.records
        ]

    def reserve(self, body):
        context = inference_context.get()
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        cached = asyncio.run(cached_call(context, fingerprint)) if context else None
        if cached:
            record = {
                "status": "cache_hit",
                "source_record_id": str(cached["id"]),
                "cache_response": cached["evidence"]["response"],
                "cost": None,
            }
            self.records.append(record)
            return record
        images, text = 0, []
        for message in body.get("messages", []):
            content = message.get("content", "")
            if isinstance(content, str):
                text.append(content)
            else:
                for part in content:
                    if part.get("type") == "image_url":
                        images += 1
                    elif part.get("type") == "text":
                        text.append(part.get("text", ""))
        text.append(json.dumps(body.get("response_format", {})))
        estimate = math.ceil(len(" ".join(text).encode()) / 3) + images * 2048
        estimate += body.get("max_completion_tokens", 0)
        reserved_cost = None
        priced = self.input_rate is not None and self.output_rate is not None
        if self.max_cost is not None and not priced:
            raise ValueError("A dollar cap requires configured provider input/output prices")
        if priced:
            # Reserve a conservative text-byte bound plus image/message overhead.
            upper_input = (
                len(" ".join(text).encode()) + images * 2048 + len(body.get("messages", [])) * 32
            )
            reserved_cost = (
                Decimal(upper_input) * Decimal(self.input_rate)
                + Decimal(body.get("max_completion_tokens", 0)) * Decimal(self.output_rate)
            ) / Decimal(1000000)
            spent = sum(
                Decimal(r.get("cost") or r.get("reserved_cost") or "0") for r in self.records
            )
            if self.max_cost is not None and spent + reserved_cost > self.max_cost:
                raise ValueError("Configured inference dollar cap is exhausted")
        if self.calls >= self.max_calls or self.tokens + estimate > self.max_tokens:
            raise ValueError("Configured inference call/token budget is exhausted")
        self.calls += 1
        self.tokens += estimate
        record = {
            "call": self.calls,
            "model": body.get("model"),
            "reserved_tokens": estimate,
            "status": "started",
            "price_basis": "unknown",
            "cost": None,
            "started": time.monotonic(),
            "reserved_cost": str(reserved_cost) if reserved_cost is not None else None,
        }
        if priced:
            record["price_basis"] = "operator_configured_rates"
        record["request_fingerprint"] = hashlib.sha256(
            json.dumps(body, sort_keys=True).encode()
        ).hexdigest()
        context = inference_context.get()
        if context:
            record.update(id=str(uuid7()), request_key=context["request_key"])
            asyncio.run(
                persist_call(record, context, self.max_calls, self.max_tokens, self.max_cost)
            )
        self.records.append(record)
        return record

    def finish(self, record, response=None):
        record["latency_ms"] = int((time.monotonic() - record.pop("started")) * 1000)
        if response is None:
            record["status"] = "unknown_completion"
            if inference_context.get():
                asyncio.run(persist_call(record, inference_context.get()))
            return
        record["http_status"] = response.status_code
        record["status"] = "ok" if response.status_code == 200 else "error"
        if response.status_code == 413:
            # An explicit size rejection did not execute the requested completion.
            # Release its token allowance, retaining the request, call count and unknown billing.
            self.tokens -= record["reserved_tokens"]
            record["budget_tokens"] = 0
            record["reservation_release_reason"] = "request_too_large"
        try:
            payload = response.json()
            if response.status_code == 200:
                record["response"] = payload
            usage = payload.get("usage", {})
            total = usage.get("total_tokens")
            if type(total) is int and total >= 0:
                self.tokens += total - record.get("budget_tokens", record["reserved_tokens"])
                record["actual_tokens"] = total
                if "budget_tokens" in record:
                    record["budget_tokens"] = total
            record["prompt_tokens"] = usage.get("prompt_tokens")
            record["completion_tokens"] = usage.get("completion_tokens")
            if (
                self.input_rate is not None
                and self.output_rate is not None
                and all(type(usage.get(k)) is int for k in ("prompt_tokens", "completion_tokens"))
            ):
                record["cost"] = str(
                    (
                        Decimal(usage["prompt_tokens"]) * Decimal(self.input_rate)
                        + Decimal(usage["completion_tokens"]) * Decimal(self.output_rate)
                    )
                    / Decimal(1000000)
                )
        except (ValueError, AttributeError):
            pass
        if inference_context.get():
            asyncio.run(persist_call(record, inference_context.get()))
