from functools import lru_cache

import boto3
from botocore.config import Config

from app.core.settings import get_settings


@lru_cache
def client(public=False):
    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_public_endpoint if public else settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def initialize():
    s3 = client()
    try:
        s3.head_bucket(Bucket=get_settings().s3_bucket)
    except s3.exceptions.ClientError as error:
        if error.response["Error"]["Code"] not in {"404", "NoSuchBucket"}:
            raise
        s3.create_bucket(Bucket=get_settings().s3_bucket)
    # Uploads from the same-origin web application go directly to MinIO.
    try:
        s3.put_bucket_cors(
            Bucket=get_settings().s3_bucket,
            CORSConfiguration={
                "CORSRules": [
                    {
                        "AllowedOrigins": list(get_settings().app_origins),
                        "AllowedMethods": ["PUT", "GET", "HEAD"],
                        "AllowedHeaders": ["*"],
                        "ExposeHeaders": ["ETag"],
                        "MaxAgeSeconds": 3600,
                    }
                ]
            },
        )
    except s3.exceptions.ClientError as error:
        # MinIO uses the server's MINIO_API_CORS_ALLOW_ORIGIN configuration.
        if error.response["Error"]["Code"] != "NotImplemented":
            raise


def put(key, data, mime="image/png"):
    client().put_object(Bucket=get_settings().s3_bucket, Key=key, Body=data, ContentType=mime)


def get(key):
    return client().get_object(Bucket=get_settings().s3_bucket, Key=key)["Body"].read()


def url(key, method="get_object", mime=None):
    params = {"Bucket": get_settings().s3_bucket, "Key": key}
    if mime:
        params["ContentType"] = mime
    return client(True).generate_presigned_url(
        method, Params=params, ExpiresIn=1800 if method == "put_object" else 900
    )
