import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx

from app.platform.management.admin import validate_webhook_url, webhook_secret
from app.platform.persistence.database import factory, one, query, set_tenant


async def deliver(workspace_id, delivery_id):
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace_id)
        delivery = await one(
            db,
            """SELECT d.*,e.url,e.enabled FROM webhook_deliveries d
            JOIN webhook_endpoints e ON e.id=d.endpoint_id WHERE d.id=:id FOR UPDATE""",
            id=UUID(delivery_id),
        )
        if not delivery or delivery["status"] != "pending":
            return None
        if not delivery["enabled"] or delivery["created_at"] < datetime.now(UTC) - timedelta(
            hours=24
        ):
            await query(
                db, "UPDATE webhook_deliveries SET status='failed' WHERE id=:id", id=delivery["id"]
            )
            return None
        body = json.dumps(delivery["payload"], separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(
            webhook_secret(delivery["endpoint_id"]).encode(),
            timestamp.encode() + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        status = None
        error = None
        try:
            validate_webhook_url(delivery["url"])
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                response = await client.post(
                    delivery["url"],
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-DataLift-Timestamp": timestamp,
                        "X-DataLift-Signature": signature,
                    },
                )
                status = response.status_code
                if not 200 <= status < 300:
                    error = "Destination returned HTTP " + str(status)
        except Exception:
            error = "Webhook destination could not be reached"
        attempts = delivery["attempts"] + 1
        delay = min(3600, 10 * 2 ** min(attempts, 8))
        await query(
            db,
            """UPDATE webhook_deliveries SET attempts=:attempts,
            status=CAST(:status AS delivery_status),last_status_code=:code,last_error=:error,
            next_attempt_at=:next WHERE id=:id""",
            attempts=attempts,
            status="pending" if error else "succeeded",
            code=status,
            error=error,
            next=datetime.now(UTC) + timedelta(seconds=delay) if error else None,
            id=delivery["id"],
        )
        return delay if error else None
