# User Guide

**Ensure the application is deployed.** See the [Deployment Guide](./deploymentGuide.md).

## Introduction

The KCMO E-Check Permit Email Chatbot assists City Planning and Development Department staff by automatically drafting responses to citizen permit and building code inquiries. Staff receive AI-generated drafts by email, review and edit them, then forward approved responses to customers. Approved replies CC'd to the outbound address are captured automatically to continuously improve the AI's accuracy over time.

## Step-by-Step Usage

1. **Citizen sends an inquiry**

   A citizen emails the KCMO inbound address (e.g., `inbound@yourdomain.com`) with a question about permits, building codes, or e-check procedures.

2. **AI draft arrives in your inbox**

   Within 30–60 seconds, you receive an email at your staff review address with subject:
   ```
   [AI DRAFT] For: Citizen Name <citizen@example.com>
   ```
   The email contains:
   - The original citizen inquiry (subject and body)
   - The AI-generated draft response with permit names, code sections, bulletin references, and source URLs
   - A note to CC the outbound address when sending your approved reply

3. **Review the draft**

   Read the AI-generated response and verify:
   - Permit names and bulletin numbers are correct (e.g., IB100, IB115, IB122)
   - Code sections cited match the inquiry (e.g., 88-358-02-B)
   - The answer directly addresses the citizen's question
   - The response is appropriately concise and professional

4. **Edit if needed**

   Copy the draft response text and edit as required. Common edits include adding site-specific guidance, correcting edge cases, or simplifying language for the citizen.

5. **Send to the citizen and capture for learning**

   Compose your reply to the citizen and **CC `outbound@yourdomain.com`** when sending. CCing this address automatically captures your approved response for Knowledge Base ingestion — no other action required.

6. **Skip or handle manually**

   If the draft is not usable, compose your own response from scratch. CC the outbound address only if you want your manual response ingested into the Knowledge Base for future use.

## Improving the Knowledge Base

When staff CC `outbound@yourdomain.com` on approved replies, the system automatically:
- Captures the CC'd email via SES receipt rules
- Stores it in S3 under `admin-responses/`
- Ingests it into the Bedrock Knowledge Base every day at 6:00 AM UTC

Over time this builds a library of real staff-approved answers that the AI uses when generating future drafts, improving accuracy on common and edge-case permit questions.

## Manually Triggering a Knowledge Base Sync

To sync the Knowledge Base outside the scheduled windows:

1. AWS Console → Lambda → `kcmo-kb-sync-service` → Test tab
2. For KB documents (crawled content):
   ```json
   { "syncPrefix": "test-kb-docs/" }
   ```
3. For admin-approved responses:
   ```json
   { "syncPrefix": "admin-responses/" }
   ```
4. Click **Test** and monitor the ingestion job in Bedrock Console → Knowledge Bases.
