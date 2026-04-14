# SPDX-License-Identifier: MIT
"""
Pre-crawl purge Lambda — deletes all objects under kb-documents/ in the
crawler S3 bucket so each weekly crawl starts from a clean slate.

Triggered by EventBridge 15 minutes before the crawler schedule.
Scoped to kb-documents/ only — admin-responses/ is untouched.
"""

import json
import os
import time
from typing import Optional

import boto3

s3 = boto3.client("s3")

BUCKET_NAME: str = os.environ.get("BUCKET_NAME", "")
PREFIX: str = os.environ.get("PREFIX", "kb-documents/")


def lambda_handler(event: dict, context: Optional[object] = None) -> dict:
    if not BUCKET_NAME:
        raise RuntimeError("Environment variable BUCKET_NAME must be set")

    print(json.dumps({
        "step": "purge_start",
        "bucket": BUCKET_NAME,
        "prefix": PREFIX,
    }))

    deleted_count = 0
    continuation_token: Optional[str] = None

    while True:
        list_kwargs: dict = {
            "Bucket": BUCKET_NAME,
            "Prefix": PREFIX,
            "MaxKeys": 1000,
        }
        if continuation_token:
            list_kwargs["ContinuationToken"] = continuation_token

        resp = s3.list_objects_v2(**list_kwargs)
        objects = resp.get("Contents", [])

        if objects:
            delete_keys = [{"Key": obj["Key"]} for obj in objects]
            s3.delete_objects(
                Bucket=BUCKET_NAME,
                Delete={"Objects": delete_keys, "Quiet": True},
            )
            deleted_count += len(delete_keys)
            print(json.dumps({
                "step": "batch_deleted",
                "batch_size": len(delete_keys),
                "total_deleted": deleted_count,
            }))

        if not resp.get("IsTruncated"):
            break
        continuation_token = resp.get("NextContinuationToken")

    print(json.dumps({
        "step": "purge_complete",
        "total_deleted": deleted_count,
        "bucket": BUCKET_NAME,
        "prefix": PREFIX,
    }))

    return {
        "statusCode": 200,
        "body": json.dumps({
            "message": f"Purged {deleted_count} objects from s3://{BUCKET_NAME}/{PREFIX}",
            "deleted_count": deleted_count,
        }),
    }
