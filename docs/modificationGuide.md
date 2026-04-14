# Modification Guide

This guide is for developers extending or changing the KCMO E-Check Permit Chatbot. Each section lists what to change, where the code lives, and how to make the change.

---

## Changing the LLM model

- **What:** Use a different Bedrock model (e.g., Claude Opus or a newer Sonnet version).
- **Where:** `backend/.env` — `BEDROCK_MODEL_ID` variable.
- **How:** Update `BEDROCK_MODEL_ID` in `.env` and redeploy `KcmoChatbotKBStack`. The Response Generator Lambda reads this via `os.environ.get("BEDROCK_MODEL_ID")`. Always use an inference profile ID (prefix `us.`) for on-demand throughput — raw model IDs (e.g., `anthropic.claude-sonnet-4-6`) are not supported for on-demand invocation.

---

## Knowledge Base and data sources

- **What:** Change which websites are crawled or add new S3 data sources to the Knowledge Base.
- **Where:**
  - Crawler jobs: `backend/crawler-jobs.json` — per-job URL, scope type, browser mode, max depth, max pages.
  - KB data sources: `backend/lib/knowledge-base-stack.ts` — `bedrock.S3DataSource` constructs.
  - Sync routing: `backend/lambda/kb-sync-service/index.py` — `syncPrefix` to data source ID mapping.
- **How:**
  - To add or change a crawled site, edit `crawler-jobs.json` and redeploy `KcmoChatbotCrawlerStack`.
  - To add a new S3 prefix to the Knowledge Base, create a new `bedrock.S3DataSource` construct in `knowledge-base-stack.ts` (the L2 construct only allows one `inclusionPrefix` per source), add the new data source ID as a Lambda environment variable, and update `kb-sync-service/index.py` to route to it based on `syncPrefix`.
  - `knowledgeBaseId` and `dataSourceId` flow through CDK stack props — do not hardcode them in Lambda code.

---

## System prompt and agent behavior

- **What:** Edit the agent's response style, tone, or instructions (e.g., more concise, different sign-off, stricter accuracy rules).
- **Where:** `backend/lambda/response-generator/agent.py` — `SYSTEM_PROMPT` constant.
- **How:** Update `SYSTEM_PROMPT` and redeploy `KcmoChatbotKBStack`. The prompt controls tool usage frequency, response format, accuracy requirements, and bilingual behavior. After changes, run the local smoke test against a subset of golden questions to verify quality before a full deployment.

---

## Adding or changing agent tools

- **What:** Add new tools (e.g., a permit status lookup API) or modify the existing `knowledge_base_tool`.
- **Where:** `backend/lambda/response-generator/agent.py` — `@tool` decorated functions and the `Agent(tools=[...])` call.
- **How:** Define a new function with the `@tool` decorator and add it to the `Agent` constructor's `tools` list. Add any required IAM permissions in `knowledge-base-stack.ts` under the Response Generator policy statements. Add new environment variables to the Lambda's `environment` block in the stack.

---

## Changing KB retrieval settings

- **What:** Adjust the number of KB results retrieved or the minimum relevance score for filtering.
- **Where:** `backend/lambda/response-generator/agent.py` — `knowledge_base_tool` function signature defaults (`number_of_results=8`, `min_score=0.5`).
- **How:** Update the default values and redeploy. Raising `min_score` reduces noise but may miss relevant results; lowering it increases recall but may introduce less relevant content. Evaluate changes against the golden question set before deploying.

---

## Email addresses and routing

- **What:** Change the inbound inquiry address, outbound sender address, or staff review inbox.
- **Where:** `backend/.env` — `INBOUND_EMAIL_ADDRESS`, `OUTBOUND_EMAIL_ADDRESS`, `STAFF_REVIEW_EMAIL`.
- **How:** Update `.env` and redeploy `EmailIngestionStack`. Verify all new addresses in SES before redeployment. To update `STAFF_REVIEW_EMAIL` without a full redeploy, update the Lambda environment variable directly on `email-outbound-processor` via the AWS Console or CLI.

---

## KB sync schedule

- **What:** Change how often the Knowledge Base is synced (e.g., sync admin responses every 6 hours).
- **Where:** `backend/lib/knowledge-base-stack.ts` — `KbSyncMonthly` and `KbSyncDaily` EventBridge rules.
- **How:** Update the `schedule` expression (e.g., `cron(0 */6 * * ? *)` for every 6 hours) and redeploy `KcmoChatbotKBStack`.

---

## Crawler schedule and job configuration

- **What:** Change when the crawler runs, or adjust how individual sites are crawled.
- **Where:**
  - Schedule: `backend/cdk.json` — `crawlerSchedule` context variable.
  - Jobs: `backend/crawler-jobs.json` — per-job settings (URL, scope, browser mode, depth, page limits).
- **How:** Edit `crawler-jobs.json` for job-level changes (no code change required). Update `cdk.json` for schedule changes and redeploy `KcmoChatbotCrawlerStack`. The JSON is the single source of truth shared by the CDK stack (for EventBridge targets) and the manual test script.

---

## Best practices

- Run `cdk synth` before deploying to catch TypeScript compilation errors and CDK validation issues.
- Do not commit `.env` files. Use `.env.example` as the template and keep secrets local.
- After Lambda code-only changes, use `cdk deploy KcmoChatbotKBStack --hotswap` for faster iteration.
- After prompt or retrieval tuning, run the evaluation script to measure impact on the 47 golden questions before deploying to production.
- If you add a new API or change system behavior, update the relevant doc in `docs/`.
