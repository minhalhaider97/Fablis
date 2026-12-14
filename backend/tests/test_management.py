"""Original-spec management contracts; integration uses the existing isolated fixture."""

import socket
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from test_gpu import stack as stack

from app.platform.management import admin


def test_webhook_ssrf_validation_rejects_private_dns_without_sending(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(HTTPException) as error:
        admin.validate_webhook_url("https://example.com/hook")
    assert error.value.status_code == 422


def test_workspace_delete_preserves_data_and_refuses_active_compute(stack):
    client, (wid, other), sql, provision, _, seed = stack
    ids = seed(wid)
    worker = provision(wid)
    path = f"/api/v1/workspaces/{wid}"
    assert client.delete(path).status_code == 409
    sql(
        wid,
        "UPDATE jobs SET state='completed',credits_held=0 WHERE id=:id RETURNING id",
        id=ids["job"],
    )
    assert client.delete(path).status_code == 204
    assert sql(wid, "SELECT deleted_at FROM workspaces WHERE id=:id", id=wid)["deleted_at"]
    assert sql(wid, "SELECT id FROM jobs WHERE id=:id", id=ids["job"])
    assert sql(wid, "SELECT revoked_at FROM gpu_workers WHERE id=:id", id=UUID(worker["id"]))[
        "revoked_at"
    ]
    assert client.get(path).status_code == 404
    assert client.get(f"/api/v1/workspaces/{other}").status_code == 200


def test_member_removal_protects_last_owner_and_is_tenant_scoped(stack):
    client, (wid, other), sql, _, _, _ = stack
    owner = sql(wid, "SELECT created_by FROM workspaces WHERE id=:id", id=wid)["created_by"]
    assert client.delete(f"/api/v1/workspaces/{wid}/members/{owner}").status_code == 409
    invitee = uuid4()
    sql(
        wid,
        "INSERT INTO users(id,email,display_name) "
        "VALUES (:id,:email,'Member fixture') RETURNING id",
        id=invitee,
        email=f"member-{invitee}@example.com",
    )
    try:
        sql(
            wid,
            """INSERT INTO workspace_members(workspace_id,user_id,role)
            VALUES (:wid,:user,'viewer') RETURNING user_id""",
            wid=wid,
            user=invitee,
        )
        assert client.delete(f"/api/v1/workspaces/{other}/members/{invitee}").status_code == 404
        assert client.delete(f"/api/v1/workspaces/{wid}/members/{invitee}").status_code == 204
        assert (
            sql(wid, "SELECT user_id FROM workspace_members WHERE user_id=:id", id=invitee) is None
        )
    finally:
        sql(wid, "DELETE FROM users WHERE id=:id RETURNING id", id=invitee)


def test_read_all_notifications_does_not_mark_other_users_or_workspaces(stack):
    client, (wid, other), sql, _, _, _ = stack
    user = sql(wid, "SELECT created_by FROM workspaces WHERE id=:id", id=wid)["created_by"]
    another = uuid4()
    sql(
        wid,
        "INSERT INTO users(id,email,display_name) "
        "VALUES (:id,:email,'Notification fixture') RETURNING id",
        id=another,
        email=f"notification-{another}@example.com",
    )
    ids = [uuid4() for _ in range(3)]
    try:
        for identifier, tenant, recipient in (
            (ids[0], wid, user),
            (ids[1], wid, another),
            (ids[2], other, user),
        ):
            sql(
                tenant,
                """INSERT INTO notifications(id,workspace_id,user_id,type)
                VALUES (:id,:wid,:user,'fixture') RETURNING id""",
                id=identifier,
                wid=tenant,
                user=recipient,
            )
        response = client.post(f"/api/v1/me/notifications/read-all?workspace_id={wid}")
        assert response.status_code == 200, response.text
        assert response.json()["updated"] == 1
        assert sql(wid, "SELECT read_at FROM notifications WHERE id=:id", id=ids[0])["read_at"]
        assert (
            sql(wid, "SELECT read_at FROM notifications WHERE id=:id", id=ids[1])["read_at"] is None
        )
        assert (
            sql(other, "SELECT read_at FROM notifications WHERE id=:id", id=ids[2])["read_at"]
            is None
        )
    finally:
        sql(wid, "DELETE FROM users WHERE id=:id RETURNING id", id=another)


def test_webhook_updates_logs_and_test_delivery_reuse_existing_outbox(stack, monkeypatch):
    client, (wid, other), sql, _, _, _ = stack
    validated = []
    monkeypatch.setattr(admin, "validate_webhook_url", validated.append)
    base = f"/api/v1/workspaces/{wid}/webhooks"
    response = client.post(
        base, json={"url": "https://example.com/fixture", "events": ["job.completed"]}
    )
    assert response.status_code == 201, response.text
    identifier = response.json()["id"]
    path = f"{base}/{identifier}"
    assert client.patch(path, json={"events": ["unknown"]}).status_code == 422
    assert client.patch(path, json={"enabled": False}).status_code == 200
    assert client.post(path + "/test").status_code == 409
    assert (
        client.patch(path, json={"url": "https://example.com/updated", "enabled": True}).status_code
        == 200
    )
    response = client.post(path + "/test")
    assert response.status_code == 202, response.text
    delivery = UUID(response.json()["id"])
    row = sql(wid, "SELECT * FROM webhook_deliveries WHERE id=:id", id=delivery)
    assert row["status"] == "pending" and row["attempts"] == 0
    assert row["payload"] == {"event": "webhook.test", "workspace_id": str(wid), "test": True}
    assert sql(
        wid,
        """SELECT payload FROM task_outbox WHERE task_name='webhook'
        AND payload->>'delivery_id'=:id""",
        id=str(delivery),
    )["payload"]["delivery_id"] == str(delivery)
    listing = client.get(path + "/deliveries")
    assert listing.status_code == 200
    assert listing.json()["items"][0]["id"] == str(delivery)
    assert "payload" not in listing.json()["items"][0]
    assert (
        client.get(f"/api/v1/workspaces/{other}/webhooks/{identifier}/deliveries").status_code
        == 404
    )
    assert validated == [
        "https://example.com/fixture",
        "https://example.com/updated",
        "https://example.com/updated",
    ]
