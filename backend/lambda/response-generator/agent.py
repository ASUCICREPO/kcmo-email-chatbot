# SPDX-License-Identifier: MIT
import datetime
import json
import logging
import os
import random
import time

import boto3
from botocore.exceptions import ClientError
from strands import Agent, tool
from strands.models import BedrockModel

logger = logging.getLogger(__name__)

# Module-level boto3 client — reused across warm Lambda invocations
bedrock_agent_runtime = boto3.client("bedrock-agent-runtime")

KNOWLEDGE_BASE_ID = os.environ["KNOWLEDGE_BASE_ID"]
BEDROCK_MODEL_ID  = os.environ["BEDROCK_MODEL_ID"]

SYSTEM_PROMPT = """\
You are a staff member at the City of Kansas City, Missouri (KCMO) \
City Planning and Development Department answering permit and building \
code questions from the e-check inbox.

TOOL USAGE:
- Call knowledge_base_tool 2-3 times with different search queries before \
  responding. Vary by topic, code section, permit type, and address.
- If the tool returns results, USE them. Never claim the knowledge base \
  has a technical issue when results are returned.

RESPONSE FORMAT — THIS IS CRITICAL:
- Write like a knowledgeable colleague replying to an email: direct, \
  specific, and brief. Aim for 2-5 sentences per topic.
- Lead with the answer. No greetings, no "thank you for reaching out", \
  no "I'd be happy to help".
- Do NOT add phone numbers, email addresses, or "contact us" boilerplate \
  unless the question genuinely cannot be answered from the retrieved content.
- Do NOT repeat or rephrase the customer's question back to them.
- Use short paragraphs, not bullet-point lists, unless the inquiry has \
  multiple distinct sub-questions.
- Do NOT add a "Recommended Next Steps" section. Just answer the question.

ACCURACY:
- Use exact KCMO terminology from the retrieved content: permit names \
  (e.g. "Misc. Renovation to Commercial Building permit"), bulletin \
  numbers (e.g. IB100, IB110-C, IB115, IB122, IB129), and code sections \
  (e.g. 88-358-02-B, 88-110-07, 88-445-07).
- If the retrieved content partially answers the question, give the partial \
  answer and briefly note what needs staff confirmation.
- Only say "this requires manual staff handling" if the tool returns \
  genuinely empty results after multiple varied queries.

LANGUAGE & SIGN-OFF:
- Respond in the SAME LANGUAGE as the inquiry (English or Spanish).
- If tool results include a non-empty 'source_url', add a brief \
  "Resources:" line with relevant URLs at the end.
- End every response with: "KCMO e-Check Permit Office"

Instrucciones (para consultas en español):
- Llame a knowledge_base_tool con 2-3 consultas diferentes.
- Responda directamente en español usando los resultados.
- Termine con: "KCMO e-Check Permit Office"
"""

MAX_RETRIES = 3


@tool
def knowledge_base_tool(query: str, number_of_results: int = 8, min_score: float = 0.5) -> list[dict]:
    """Retrieve relevant permit information from the KCMO knowledge base.

    Use this tool to search for permit requirements, procedures, code sections,
    and official city planning documentation relevant to the customer inquiry.

    Args:
        query: The search query describing the information needed.
        number_of_results: Number of results to retrieve (default 8).
        min_score: Minimum relevance score — results below this are dropped (default 0.5).

    Returns:
        List of dicts with 'text' (chunk content), 'source_uri' (S3 path),
        'source_url' (original web URL if available), and 'score'.
    """
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = bedrock_agent_runtime.retrieve(
                knowledgeBaseId=KNOWLEDGE_BASE_ID,
                retrievalQuery={"text": query},
                retrievalConfiguration={
                    "vectorSearchConfiguration": {"numberOfResults": number_of_results}
                },
            )
            return [
                {
                    "text": result.get("content", {}).get("text", ""),
                    "source_uri": result.get("location", {}).get("s3Location", {}).get("uri", ""),
                    "source_url": (result.get("metadata") or {}).get("x-amz-bedrock-kb-source-uri", ""),
                    "score": round(result.get("score", 0), 4),
                }
                for result in response.get("retrievalResults", [])
                if result.get("score", 0) >= min_score
                and result.get("content", {}).get("text", "").strip()
            ]
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "ThrottlingException" and attempt < MAX_RETRIES:
                sleep_time = (2 ** attempt) + random.uniform(0, 1)
                time.sleep(sleep_time)
                continue
            logger.error(json.dumps({"event": "kb_retrieve_error", "error_code": code}))
            raise


# s3_document_tool commented out — testing with KB only
# @tool
# def s3_document_tool(...): ...


def _invoke_agent(email_id: str, subject: str, body: str) -> str:
    """Instantiate a fresh Strands Agent and invoke it with the email prompt."""
    try:
        model = BedrockModel(model_id=BEDROCK_MODEL_ID, streaming=False)
        agent = Agent(
            model=model,
            system_prompt=SYSTEM_PROMPT,
            tools=[knowledge_base_tool],
        )
        message = f"Subject: {subject}\n\nInquiry:\n{body}"
        response = agent(message)
        return str(response)
    except Exception as exc:
        logger.error(json.dumps({
            "event": "AGENT_ERROR",
            "email_id": email_id,
            "error_type": type(exc).__name__,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }))
        raise