"""Local Compose backup and isolated restore. Never overwrites a database or bucket."""

import argparse
import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def docker(*args, **kwargs):
    return subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", *args],
        cwd=ROOT,
        check=True,
        stderr=subprocess.PIPE,
        **kwargs,
    )


def safe_database(name, restoring=False):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name):
        raise ValueError("Use a simple PostgreSQL database name")
    if name in {"postgres", "template0", "template1"}:
        raise ValueError("System databases are not backup targets")
    if restoring and not name.startswith("fablis_restore_"):
        raise ValueError("Restore only into a NEW fablis_restore_* scratch database")
    return name


def directory(value):
    path = Path(value).resolve()
    allowed = (ROOT / ".local" / "backups").resolve()
    if not path.is_relative_to(allowed):
        raise ValueError("Backup artifacts must stay inside workspace .local/backups")
    return path


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def object_client(endpoint):
    import sys

    sys.path.insert(0, str(ROOT / "backend"))
    import boto3
    from botocore.config import Config

    from app.core.settings import get_settings

    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def backup(args):
    folder = directory(args.directory)
    folder.mkdir(parents=True, exist_ok=False)
    database = safe_database(args.database)
    archive = folder / "database.dump"
    with archive.open("wb") as target:
        docker("pg_dump", "-U", "fablis", "-Fc", "-d", database, stdout=target)
    manifest = {
        "schema_version": 1,
        "database": database,
        "created_at": datetime.now(UTC).isoformat(),
        "database_sha256": digest(archive),
        "objects": [],
        "consistency": "Quiesce writers and cleanup before backup; no cross-service transaction",
        "includes_objects": args.include_objects,
    }
    if args.include_objects:
        client = object_client(args.s3_endpoint)
        (folder / "objects").mkdir()
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=args.bucket):
            for item in page.get("Contents", []):
                filename = hashlib.sha256(item["Key"].encode()).hexdigest()
                path = folder / "objects" / filename
                client.download_file(args.bucket, item["Key"], str(path))
                manifest["objects"].append(
                    {"key": item["Key"], "file": filename, "sha256": digest(path)}
                )
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {
        "directory": str(folder),
        "database_sha256": manifest["database_sha256"],
        "objects": len(manifest["objects"]),
        "includes_objects": args.include_objects,
    }


def restore(args):
    folder = directory(args.directory)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    database = safe_database(args.database, restoring=True)
    archive = folder / "database.dump"
    if digest(archive) != manifest["database_sha256"]:
        raise ValueError("Database dump checksum mismatch")
    for item in manifest["objects"]:
        if not re.fullmatch(r"[a-f0-9]{64}", item["file"]):
            raise ValueError("Unsafe backup object filename")
        if digest(folder / "objects" / item["file"]) != item["sha256"]:
            raise ValueError("Object checksum mismatch")
    client = None
    if manifest["includes_objects"]:
        if not args.bucket.startswith("fablis-restore-"):
            raise ValueError("Restore objects only into a NEW fablis-restore-* bucket")
        client = object_client(args.s3_endpoint)
        # A create-only restore never writes into an existing bucket.
        buckets = client.list_buckets()["Buckets"]
        if any(b["Name"] == args.bucket for b in buckets):
            raise ValueError("Restore bucket already exists")
    docker("createdb", "-U", "fablis", database)
    with archive.open("rb") as source:
        docker(
            "pg_restore",
            "-U",
            "fablis",
            "--exit-on-error",
            "--no-owner",
            "-d",
            database,
            stdin=source,
        )
    if client:
        client.create_bucket(Bucket=args.bucket)
        for item in manifest["objects"]:
            client.upload_file(str(folder / "objects" / item["file"]), args.bucket, item["key"])
            response = client.get_object(Bucket=args.bucket, Key=item["key"])
            try:
                actual = hashlib.file_digest(response["Body"], "sha256").hexdigest()
            finally:
                response["Body"].close()
            if actual != item["sha256"]:
                raise ValueError("Restored object checksum mismatch")
    return {
        "database": database,
        "objects": len(manifest["objects"]),
        "objects_restored": bool(client),
        "notice": "Run application/schema and referenced-object checks before recovery use",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "restore"])
    parser.add_argument("--database", required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--include-objects", action="store_true")
    parser.add_argument("--bucket", default="fablis")
    parser.add_argument("--s3-endpoint", default="http://localhost:9000")
    options = parser.parse_args()
    print(json.dumps(backup(options) if options.action == "backup" else restore(options)))
