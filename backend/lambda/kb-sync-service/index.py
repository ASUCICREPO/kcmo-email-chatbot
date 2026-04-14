"""
KB Sync Service Lambda — triggers Bedrock StartIngestionJob.

Triggered by two EventBridge rules (schedules configurable via cdk.json):
  - Weekly (Sun 05:00 UTC): syncs kb-documents/    (crawler output)
  - Daily  (06:00 UTC):     syncs admin-responses/ (staff-approved replies)

EventBridge passes { "syncPrefix": "<prefix>" } as the event payload.
Both rules share the same data source — Bedrock filters by prefix at
ingestion time via the S3 data source inclusionPrefixes config.

The weekly sync runs ~2h after the crawler finishes and ~2h15m after
the kb-purge Lambda clears stale content from kb-documents/.
"""
import json
import os
import boto3
from botocore.exceptions import ClientError

bedrock_agent = boto3.client('bedrock-agent')


def lambda_handler(event: dict, context) -> dict:
    knowledge_base_id = os.environ.get('KNOWLEDGE_BASE_ID')
    data_source_id = os.environ.get('DATA_SOURCE_ID')

    if not knowledge_base_id:
        raise ValueError("Environment variable KNOWLEDGE_BASE_ID must be set")
    if not data_source_id:
        raise ValueError("Environment variable DATA_SOURCE_ID must be set")

    # EventBridge passes syncPrefix in the event input transformer
    sync_prefix = event.get('syncPrefix', 'kb-documents/')

    print(json.dumps({
        'step': 'start_ingestion',
        'knowledge_base_id': knowledge_base_id,
        'data_source_id': data_source_id,
        'sync_prefix': sync_prefix,
    }))

    try:
        response = bedrock_agent.start_ingestion_job(
            knowledgeBaseId=knowledge_base_id,
            dataSourceId=data_source_id,
        )
        job = response['ingestionJob']
        job_id = job['ingestionJobId']
        status = job['status']

        print(json.dumps({
            'step': 'ingestion_started',
            'job_id': job_id,
            'status': status,
            'sync_prefix': sync_prefix,
        }))

        return {
            'statusCode': 200,
            'body': json.dumps({
                'jobId': job_id,
                'status': status,
                'syncPrefix': sync_prefix,
            }),
        }

    except ClientError as e:
        error_code = e.response['Error']['Code']
        error_msg = e.response['Error']['Message']
        print(json.dumps({
            'step': 'ingestion_failed',
            'error_code': error_code,
            'error_message': error_msg,
            'sync_prefix': sync_prefix,
        }))
        raise
