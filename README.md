# KCMO E-Check Permit Email Chatbot

AI-powered email response system for the Kansas City, Missouri (KCMO) City Planning and Development Department. Automatically processes citizen permit inquiries, generates staff-reviewed draft responses using Amazon Bedrock and a municipal knowledge base, and captures approved responses for continuous learning.

## Demo

**Citizen Inquiry Flow** — Email arrives, AI draft generated, staff reviews and sends response:

<p align="center">
  <img src="./docs/media/kcmo-demo.gif" width="900" alt="Citizen Inquiry Demo"/>
</p>

**Admin CC Learning Flow** — Staff CC's outbound address, response ingested into Knowledge Base:

<p align="center">
  <img src="./docs/media/kcmo-admin-demo.gif" width="900" alt="Admin CC Demo"/>
</p>

## Table of Contents

| Index | Description |
| :---- | :---------- |
| [High-Level Architecture](#high-level-architecture) | Component interactions and data flow |
| [Deployment](./docs/deploymentGuide.md) | How to deploy the project |
| [User Guide](./docs/userGuide.md) | Staff workflow instructions |
| [Modification Guide](./docs/modificationGuide.md) | Extending or changing the system |
| [Directories](#directories) | Project directory structure |

## High-Level Architecture

Customer emails arrive via Amazon SES, are stored in S3, queued in SQS, and processed by a Lambda-hosted Strands AI agent that queries a Bedrock Knowledge Base populated by an automated ECS web crawler. The agent generates draft responses with citations, which are sent to staff for review. Staff-approved responses CC'd to the outbound address are ingested into the Knowledge Base daily, creating a continuous learning loop.

![Architecture Diagram](./docs/media/architecture.png)

**Detailed architecture:** [docs/architectureDeepDive.md](./docs/architectureDeepDive.md)

## Quick Links

- [Architecture Deep Dive](./docs/architectureDeepDive.md)
- [Deployment Guide](./docs/deploymentGuide.md)
- [User Guide](./docs/userGuide.md)
- [Modification Guide](./docs/modificationGuide.md)

## Directories

```
├── backend/
│   ├── bin/                          # CDK app entry point
│   ├── lambda/
│   │   ├── email-dispatch-service/   # Sends AI drafts to staff for review
│   │   ├── kb-purge-service/         # Deletes stale KB docs before weekly crawl
│   │   ├── kb-sync-service/          # Triggers Bedrock KB ingestion on schedule
│   │   └── response-generator/       # Strands AI agent — generates email drafts
│   │       └── tests/               # Golden questions and evaluation scripts
│   ├── lib/                          # CDK stack definitions (TypeScript)
│   ├── worker/                       # ECS web crawler (Python + Playwright)
│   └── web_crawler_construct/        # Reusable CDK L3 construct for ECS crawling
├── docs/                             # Project documentation
└── README.md
```

1. **backend/lambda** — Four Python 3.12 Lambda functions covering email dispatch, KB lifecycle management, and AI response generation via the Strands agent framework.
2. **backend/lib** — Three CDK stacks: `KcmoChatbotCrawlerStack`, `EmailIngestionStack`, `KcmoChatbotKBStack`.
3. **backend/worker** — Dockerized Python web crawler that handles HTML, PDFs, and Office documents, with Playwright for JavaScript-rendered pages.
4. **docs** — Architecture deep dive, deployment guide, user guide, and modification guide.

## Credits

This application was architected and developed by <a href="https://www.linkedin.com/in/loveneet-singh-6bb2851ba/" target="_blank">Loveneet Singh</a>, <a href="https://www.linkedin.com/in/harsh-tita/" target="_blank">Harsh Tita</a>, <a href="https://www.linkedin.com/in/ankitha-m-83aba2331/" target="_blank">Ankitha Mekala</a> and <a href="https://www.linkedin.com/in/atharva-zaveri/" target="_blank">Atharva Zaveri</a>, with solutions architect <a href="https://www.linkedin.com/in/arunarunachalam/" target="_blank">Arun Arunachalam</a>, program manager and product manager <a href="https://www.linkedin.com/in/rachelhayden/" target="_blank">Rachel Hayden</a>. Thanks to the ASU Cloud Innovation Centre Technical and Project Management teams for their guidance and support.

## Disclaimers

Customers are responsible for making their own independent assessment of the information in this document. This document:

(a) is for informational purposes only,

(b) references AWS product offerings and practices, which are subject to change without notice,

(c) does not create any commitments or assurances from AWS and its affiliates, suppliers or licensors. AWS products or services are provided "as is" without warranties, representations, or conditions of any kind, whether express or implied. The responsibilities and liabilities of AWS to its customers are controlled by AWS agreements, and this document is not part of, nor does it modify, any agreement between AWS and its customers, and

(d) is not to be considered a recommendation or viewpoint of AWS.

Additionally, you are solely responsible for testing, security and optimizing all code and assets on GitHub repo, and all such code and assets should be considered:

(a) as-is and without warranties or representations of any kind,

(b) not suitable for production environments, or on production or other critical data, and

(c) to include shortcuts in order to support rapid prototyping such as, but not limited to, relaxed authentication and authorization and a lack of strict adherence to security best practices.

All work produced is open source. More information can be found in the GitHub repo.

## License

This project is distributed under the [MIT LICENSE](LICENSE) in this repository.
