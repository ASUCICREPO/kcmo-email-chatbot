# Architecture Deep Dive

![Architecture Diagram](./media/architecture.png)

## Architecture

1. **Inquiry received:** A citizen emails the KCMO e-check inbound address. Amazon SES receives the email, stores it in S3 under `raw-emails/`, and an S3 event notification queues a message in the inbound SQS queue.
2. **Processing triggered:** The Response Generator Lambda polls the inbound SQS queue (batch size 1) and retrieves the raw email from S3, extracting sender, subject, body, and attachment flags.
3. **Knowledge retrieval:** The Lambda invokes a Strands AI agent that calls `knowledge_base_tool` 2–3 times with varied search queries (by topic, code section, permit type, and address) against the Bedrock Knowledge Base.
4. **Draft generated:** Using Claude Sonnet on Amazon Bedrock, the agent synthesizes a concise draft response in the detected language of the inquiry (English or Spanish), including relevant permit names, bulletin numbers, code sections, and source URLs. The draft is published to the outbound SQS queue.
5. **Staff review:** The Email Dispatch Lambda picks up the draft and sends an email to the staff reviewer with subject `[AI DRAFT] For: {original sender}`. The email contains the original inquiry, the AI draft, and instructions.
6. **Continuous learning:**
   - 6.1. Staff review, edit if needed, and send the approved response to the citizen.
   - 6.2. Staff CC the outbound address (`outbound@yourdomain.com`) when sending.
   - 6.3. SES captures the CC'd email and stores it in S3 under `admin-responses/`.
   - 6.4. The daily KB sync ingests `admin-responses/` into the Knowledge Base so future queries benefit from real staff-approved answers.
7. **Knowledge Base construction:** An EventBridge rule triggers a pre-crawl purge Lambda at 2:45 AM UTC every Sunday, deleting stale `kb-documents/` content. At 3:00 AM UTC, 13 ECS Fargate tasks launch concurrently — one per KCMO municipal website — crawling HTML, PDFs, and Office documents. A weekly KB sync ingests the fresh documents into the Knowledge Base.

## AWS Cloud Services

- **Amazon SES (Simple Email Service):** Receives inbound citizen inquiries and CC'd staff replies; routes both to S3 via receipt rules. Sends `[AI DRAFT]` review emails to staff using cross-account IAM role assumption (testing) or same-account SES (production).
- **Amazon SQS:** Decouples email receipt from processing. Inbound and outbound queues use 300 s visibility timeout and 4-day retention. Dead-letter queues capture failed messages after 3 retries with 14-day retention.
- **AWS Lambda:** Four serverless functions in Python 3.12:
  - **Response Generator** (512 MB, 5 min): Processes inbound emails, invokes Strands agent, queries Knowledge Base, generates drafts.
  - **Email Dispatch** (256 MB, 5 min): Sends `[AI DRAFT]` emails to staff via SES.
  - **KB Sync Service** (256 MB, 5 min): Triggers Bedrock `StartIngestionJob` for `kb-documents/` (monthly) and `admin-responses/` (daily) using separate data source IDs.
  - **KB Purge Service** (256 MB, 5 min): Deletes all content under `kb-documents/` before the weekly crawl.
- **Amazon ECS Fargate:** Runs the Dockerized Python web crawler on a weekly EventBridge schedule. 13 concurrent tasks with per-job configuration (URL, scope type, browser mode, max depth, max pages) stored in `crawler-jobs.json`.
- **Amazon Bedrock:**
  - **Model:** Claude Sonnet (`us.anthropic.claude-sonnet-4-6`) via inference profile for on-demand throughput.
  - **Knowledge Base:** Semantic search over KCMO municipal documents using Titan Embed Text V2 (1024-dimensional embeddings).
  - **Strands Agent Framework:** Lightweight `@tool` decorator-based tool-calling loop. Single tool (`knowledge_base_tool`) queries the KB and returns ranked results with scores and source URLs.
- **Amazon S3 Vectors:** Fully managed vector store backend for the Bedrock Knowledge Base. Zero operational overhead — no capacity planning, automatic indexing and retrieval.
- **Amazon S3:** Four buckets — email storage (`raw-emails/`), crawler/chatbot bucket (`kb-documents/`, `admin-responses/`), vector store (managed by S3 Vectors), and supplemental data (multimodal artifacts from Bedrock Data Automation: images, tables, charts).
- **Amazon EventBridge:** Schedules four automated tasks — pre-crawl purge (Sun 2:45 AM UTC), weekly crawler (Sun 3:00 AM UTC, 13 targets across 3 rules), weekly KB docs sync (Sun 5:00 AM UTC), daily admin-responses sync (6:00 AM UTC).
- **AWS CDK:** TypeScript infrastructure as code across three stacks: `KcmoChatbotCrawlerStack`, `EmailIngestionStack`, `KcmoChatbotKBStack`. Stack outputs are passed as CDK props — no hardcoded IDs.

## Processing Features

- **Human-in-the-Loop:** Every AI draft is reviewed by staff before reaching the citizen, ensuring accuracy for permit and building code information.
- **Multi-Query KB Retrieval:** The Strands agent calls `knowledge_base_tool` 2–3 times with varied queries before synthesizing a response, improving recall across different phrasings.
- **Bilingual Support:** The agent detects the inquiry language and responds in English or Spanish, using the same system prompt with language-specific sign-off rules.
- **Continuous Learning:** Staff-approved responses CC'd to the outbound address are ingested into the Knowledge Base daily, building a library of real-world permit answers over time.
- **Source Citations:** Responses include relevant bulletin numbers (e.g., IB100, IB115), code sections (e.g., 88-358-02-B), and source URLs from KB retrieval.
- **Relevance Filtering:** KB results below a minimum score threshold (default: 0.5) are discarded before synthesis, reducing hallucination risk.
- **Automated Web Crawl:** 13 ECS Fargate tasks crawl KCMO municipal sites weekly with per-job settings for scope, browser rendering, depth, and page limits defined in `crawler-jobs.json`.
- **Strands Agent Framework:** Lightweight tool-calling with `@tool` decorator; minimal dependencies (boto3, pydantic). Handles the invocation loop, result formatting, and error handling.

## Configuration

All configurable values are managed via environment variables in `backend/.env`. See the [Deployment Guide](./deploymentGuide.md) for the full list of variables and their descriptions.
