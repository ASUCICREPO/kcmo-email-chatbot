# SPDX-License-Identifier: MIT
"""
Response Generator Lambda

Trigger: SQS InboundQueue (each message is an S3 PUT event notification
         for a new raw email in the raw-emails/ prefix).

Flow:
  1. Parse the S3 notification to get bucket + key of the raw email.
  2. Fetch the RFC 2822 email from S3.
  3. Extract sender, subject, and plain-text body.
  4. Invoke the Strands Agent to draft a response using KB + S3 tools.
  5. Publish the draft to the Outbound SQS queue for staff review.
"""
import datetime
import email as email_lib
import email.utils as email_utils
import json
import logging
import os

import boto3
from botocore.exceptions import ClientError

from agent import _invoke_agent

logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3 = boto3.client('s3')
sqs = boto3.client('sqs')

BEDROCK_MODEL_ID    = os.environ['BEDROCK_MODEL_ID']
OUTBOUND_QUEUE_URL  = os.environ['OUTBOUND_QUEUE_URL']
EMAIL_BUCKET_NAME   = os.environ['EMAIL_BUCKET_NAME']
LOGS_BUCKET_NAME    = os.environ['LOGS_BUCKET_NAME']


_raw = os.environ.get('ALLOWED_SENDERS', '')
ALLOWED_SENDERS = {s.strip().lower() for s in _raw.split(',') if s.strip()}

# Maximum email body characters passed to the agent (prompt injection protection)
MAX_BODY_CHARS = 4000

# ---------------------------------------------------------------------------
# Language detection heuristic
# ---------------------------------------------------------------------------

_SPANISH_CHARS = set('áéíóúüñ¿¡')
_SPANISH_WORDS = {'hola', 'gracias', 'por favor', 'cómo', 'qué', 'cuándo', 'dónde', 'permiso', 'solicitud'}


def _detect_language(text: str) -> str:
    """Lightweight heuristic: returns 'es' if Spanish indicators found, else 'en'."""
    lower = text.lower()
    if any(c in lower for c in _SPANISH_CHARS):
        return 'es'
    if any(word in lower for word in _SPANISH_WORDS):
        return 'es'
    return 'en'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_raw_email(raw_bytes: bytes) -> dict:
    """Return sender, subject, and plain-text body from RFC 2822 bytes."""
    msg = email_lib.message_from_bytes(raw_bytes)
    sender = msg.get('From', '')
    subject = msg.get('Subject', '(no subject)')

    body = ''
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == 'text/plain':
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or 'utf-8'
                    body = payload.decode(charset, errors='replace')
                    break
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or 'utf-8'
            body = payload.decode(charset, errors='replace')

    return {
        'sender': sender,
        'subject': subject,
        'body': body.strip(),
    }


def _publish_draft(
    email_id: str,
    sender: str,
    subject: str,
    original_body: str,
    draft_response: str,
) -> None:
    """Send the draft response message to the outbound SQS queue."""
    message = {
        'email_id': email_id,
        'original_sender': sender,
        'original_subject': subject,
        'original_body': original_body,
        'draft_response': draft_response,
        'has_attachments': False,
    }
    sqs.send_message(
        QueueUrl=OUTBOUND_QUEUE_URL,
        MessageBody=json.dumps(message),
    )


def _write_interaction_log(
    email_id: str,
    sender: str,
    subject: str,
    original_body: str,
    draft_response: str,
) -> None:
    """
    Write a structured interaction log to S3 for auditing and future KB retraining.
    Key pattern: logs/{YYYY}/{MM}/{DD}/{email_id}.json
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    key = f"logs/{now.strftime('%Y/%m/%d')}/{email_id.replace('/', '_')}.json"

    record = {
        'timestamp':      now.isoformat(),
        'email_id':       email_id,
        'sender':         sender,
        'subject':        subject,
        'original_body':  original_body,
        'draft_response': draft_response,
    }
    s3.put_object(
        Bucket=LOGS_BUCKET_NAME,
        Key=key,
        Body=json.dumps(record, ensure_ascii=False),
        ContentType='application/json',
        ServerSideEncryption='AES256',
    )


# ---------------------------------------------------------------------------
# Per-record processing
# ---------------------------------------------------------------------------

def _process_s3_record(s3_record: dict) -> None:
    """Fetch, parse, generate, and publish for a single S3 object event."""
    bucket = s3_record['s3']['bucket']['name']
    key = s3_record['s3']['object']['key']

    logger.info(json.dumps({
        'event': 'processing_email',
        'bucket': bucket,
        'key': key,
    }))

    # Fetch the raw RFC 2822 email from S3
    obj = s3.get_object(Bucket=bucket, Key=key)
    raw_bytes = obj['Body'].read()

    # Parse email fields
    parsed = _parse_raw_email(raw_bytes)
    sender = parsed['sender']
    subject = parsed['subject']
    body = parsed['body']

    if not body:
        logger.warning(json.dumps({
            'event': 'empty_email_body_skipped',
            'key': key,
        }))
        return

    # Allowed senders check (skip if list is empty — allow all)
    if ALLOWED_SENDERS:
        _, addr = email_utils.parseaddr(sender)
        if addr.lower() not in ALLOWED_SENDERS:
            logger.warning(json.dumps({
                'event': 'unauthorized_sender_rejected',
                'key': key,
            }))
            return

    # Truncate body to limit prompt injection attack surface and token usage
    email_id = key
    if len(body) > MAX_BODY_CHARS:
        logger.warning(json.dumps({
            'event': 'body_truncated',
            'email_id': email_id,
            'original_length': len(body),
            'truncated_to': MAX_BODY_CHARS,
        }))
        body = body[:MAX_BODY_CHARS]

    # Generate AI draft via Strands Agent
    detected_language = _detect_language(body)
    logger.info(json.dumps({
        'event': 'AGENT_INVOKED',
        'email_id': email_id,
        'detected_language': detected_language,
        'body_length': len(body),
        'model_id': BEDROCK_MODEL_ID,
    }))

    try:
        draft = _invoke_agent(email_id=email_id, subject=subject, body=body)
    except Exception as exc:
        logger.error(json.dumps({
            'event': 'AGENT_ERROR',
            'email_id': email_id,
            'error_type': type(exc).__name__,
            'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }))
        raise

    logger.info(json.dumps({
        'event': 'AGENT_COMPLETED',
        'email_id': email_id,
        'draft_length': len(draft),
        'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }))

    _publish_draft(email_id, sender, subject, body, draft)
    _write_interaction_log(email_id, sender, subject, body, draft)

    logger.info(json.dumps({
        'event': 'draft_published',

        'email_id': email_id,
        'draft_length': len(draft),
    }))


def _process_sqs_record(record: dict) -> None:
    """
    Each SQS record body is an S3 event notification JSON.
    S3 → SQS notifications may also be SNS-wrapped; handle both.
    """
    body = json.loads(record['body'])

    # SNS-wrapped S3 notification (if SQS is subscribed via SNS topic)
    if 'Message' in body:
        body = json.loads(body['Message'])

    for s3_record in body.get('Records', []):
        if s3_record.get('eventSource') == 'aws:s3':
            _process_s3_record(s3_record)


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

def lambda_handler(event: dict, context) -> dict:
    """
    Entry point. Processes each SQS record from the inbound queue.
    Raising an exception causes SQS to retry the message (up to DLQ
    max-receive-count), so errors propagate naturally.
    """
    for record in event.get('Records', []):
        try:
            _process_sqs_record(record)
        except ClientError as exc:
            logger.error(json.dumps({
                'event': 'aws_client_error',
                'error': str(exc),
                'message_id': record.get('messageId'),
            }))
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(json.dumps({
                'event': 'unexpected_error',
                'error': str(exc),
                'message_id': record.get('messageId'),
            }))
            raise

    return {'statusCode': 200}
