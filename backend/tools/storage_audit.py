"""Read-only tenant object audit. Candidates are not proof of safe deletion."""

import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.settings import get_settings
from app.platform.persistence import storage
from app.platform.persistence.database import factory, partitions, set_tenant


def unreferenced(objects, references, prefix, now, grace_hours=48):
    for item in objects:
        if (
            item["Key"].startswith(prefix)
            and item["Key"] not in references
            and item["LastModified"] < now - timedelta(hours=grace_hours)
        ):
            yield {
                "key": item["Key"],
                "bytes": item["Size"],
                "last_modified": item["LastModified"].isoformat(),
            }


async def audit(workspace_id):
    workspace_id = UUID(workspace_id)
    prefix = str(workspace_id) + "/"
    refs = set()
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace_id)
        # Preserve every historical asset/label/export; deletion is a separate policy decision.
        for table, columns in (
            ("assets", ["storage_key", "thumb_key"]),
            ("images", ["storage_key", "thumb_key", "mask_key"]),
            ("labels", ["mask_key"]),
            ("exports", ["storage_key"]),
            ("image_embeddings", ["shard_key"]),
            ("gpu_tasks", ["output_key"]),
        ):
            async for rows in partitions(db, f"SELECT {','.join(columns)} FROM {table}"):
                refs.update(value for row in rows for value in row.values() if value)
        for table, column in (
            ("gpu_tasks", "request"),
            ("images", "params"),
            ("artifact_cache", "output_ref"),
        ):
            async for rows in partitions(db, f"SELECT {column} FROM {table}"):
                for row in rows:
                    for key, value in (row[column] or {}).items():
                        if key.endswith("_key") and isinstance(value, str):
                            refs.add(value)
    # Staging paths are deterministic and can precede output_key persistence.
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace_id)
        async for rows in partitions(db, "SELECT id,lease_id FROM gpu_tasks"):
            for row in rows:
                if row["lease_id"]:
                    refs.add(f"{prefix}gpu/{row['id']}/{row['lease_id']}.png")
    client, settings = storage.client(), get_settings()
    now = datetime.now(UTC)
    count, size = 0, 0
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=settings.s3_bucket, Prefix=prefix
    ):
        for candidate in unreferenced(page.get("Contents", []), refs, prefix, now):
            print(json.dumps(candidate))
            count += 1
            size += candidate["bytes"]
    print(
        json.dumps(
            {
                "workspace_id": str(workspace_id),
                "candidate_count": count,
                "candidate_bytes": size,
                "deleted": 0,
                "grace_hours": 48,
                "notice": "Read-only candidates; quiesce writers and inspect ownership "
                "before cleanup",
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True)
    asyncio.run(audit(parser.parse_args().workspace_id))
