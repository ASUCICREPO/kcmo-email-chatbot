# Deployment Guide

This guide provides step-by-step instructions for deploying the KCMO Email Chatbot.

---

## Table of Contents

- [Requirements](#requirements)
- [Pre-Deployment](#pre-deployment)
  - [AWS Account Setup](#aws-account-setup)
  - [CLI Tools Installation](#cli-tools-installation)
  - [Environment Configuration](#environment-configuration)
  - [Bedrock Model Access](#bedrock-model-access)
  - [SES Email Identity Setup](#ses-email-identity-setup)
- [Deployment](#deployment)
  - [Option A: Automated Deployment (CodeBuild)](#option-a-automated-deployment-codebuild)
  - [Option B: Manual Deployment (Local CDK)](#option-b-manual-deployment-local-cdk)
- [Post-Deployment Verification](#post-deployment-verification)
- [Troubleshooting](#troubleshooting)
- [Cleanup](#cleanup)

---

## Requirements

### Accounts
- [ ] **AWS Account** — [Create an AWS Account](https://aws.amazon.com/)
- [ ] AWS account must be in a region that supports SES inbound email (us-east-1, us-west-2, or eu-west-1)

### CLI Tools
- [ ] **AWS CLI** (v2.x) — [Install AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
- [ ] **Node.js** (v22.x or later) — [Install Node.js](https://nodejs.org/)
- [ ] **npm** (v10.x or later) — Included with Node.js
- [ ] **Git** — [Install Git](https://git-scm.com/downloads)

### Access Permissions
- [ ] AWS IAM user/role with permissions for:
  - CloudFormation (stack create/update/delete)
  - IAM (role and policy creation)
  - Lambda (function creation)
  - S3 (bucket creation and management)
  - SQS (queue creation)
  - SES (receipt rules, sending)
  - ECS / Fargate (cluster, task definitions)
  - ECR (Docker image push)
  - EventBridge (rule creation)
  - Bedrock (knowledge base, model invocation)
  - CloudWatch Logs (log group creation)
  - EC2 (VPC lookup, security groups)

### Infrastructure Prerequisites
- [ ] **VPC** with at least one public subnet (for ECS Fargate crawler tasks)
  - Public subnets must have **MapPublicIpOnLaunch** enabled. Without this, ECS Fargate tasks will not receive a public IP and will fail to reach the AWS credential metadata endpoint. Verify with:
    ```bash
    aws ec2 describe-subnets --filters "Name=vpc-id,Values=vpc-xxxxxxxxx" \
      --query "Subnets[*].[SubnetId,MapPublicIpOnLaunch,Tags[?Key=='Name'].Value|[0]]" --output table
    ```
    If `MapPublicIpOnLaunch` is `False`, enable it:
    ```bash
    aws ec2 modify-subnet-attribute --subnet-id subnet-xxxxxxxxx --map-public-ip-on-launch
    ```
- [ ] **SES verified domain or email identities** for inbound/outbound email addresses

---

## Pre-Deployment

### AWS Account Setup

1. **Configure AWS CLI**
   ```bash
   aws configure
   ```
   Enter your:
   - AWS Access Key ID
   - AWS Secret Access Key
   - Default region: `us-east-1`
   - Default output format: `json`

2. **Verify your identity**
   ```bash
   aws sts get-caller-identity
   ```

3. **Bootstrap CDK** (first-time CDK users only)
   ```bash
   cdk bootstrap aws://ACCOUNT_ID/us-east-1
   ```
   Replace `ACCOUNT_ID` with your 12-digit AWS account ID.

### CLI Tools Installation

1. **Clone the repository**
   ```bash
   git clone <repo-url>
   cd <repo-name>
   ```

2. **Install CDK dependencies**
   ```bash
   cd backend
   npm install
   ```

3. **Install AWS CDK globally** (if not already installed)
   ```bash
   npm install -g aws-cdk
   ```

4. **Verify CDK version**
   ```bash
   cdk --version
   ```

### Environment Configuration

1. **Create the environment file**
   ```bash
   cd backend
   cp .env.example .env
   ```

2. **Configure required environment variables**

   > **Note**: If using **Option A (Automated Deployment via `deploy.sh`)**, you can skip this step. The script will prompt you for the required email addresses interactively and pass them to CodeBuild automatically. The `.env` file is only required for **Option B (Local CDK Deploy)**.

   Edit `backend/.env` and set the following values:

   **Required for local CDK deploy — deployment will fail without these:**

   | Variable | Description | Example |
   |----------|-------------|---------|
   | `INBOUND_EMAIL_ADDRESS` | Email address for citizen inquiries (must be SES verified) | `inquiries@yourdomain.com` |
   | `OUTBOUND_EMAIL_ADDRESS` | Email address for outbound replies (must be SES verified) | `noreply@yourdomain.com` |
   | `STAFF_REVIEW_EMAIL` | Email address where staff reviews draft responses | `staff-review@yourdomain.com` |

   **Optional — have sensible defaults:**

   | Variable | Default | Description |
   |----------|---------|-------------|
   | `KNOWLEDGE_BASE_NAME` | `kcmo-knowledge-base` | Bedrock Knowledge Base name |
   | `BEDROCK_MODEL_ID` | `us.anthropic.claude-sonnet-4-6` | Bedrock model for answer synthesis |
   | `RESPONSE_GENERATOR_TIMEOUT_SEC` | `300` | Response generator Lambda timeout |
   | `RESPONSE_GENERATOR_MEMORY_MB` | `512` | Response generator Lambda memory |
   | `QUEUE_VISIBILITY_TIMEOUT_SEC` | `300` | SQS visibility timeout |
   | `LOG_RETENTION_DAYS` | `90` | CloudWatch log retention |

   > **Important**: Never commit `backend/.env` to version control. It is already in `.gitignore`.

3. **Identify your VPC ID**
   ```bash
   aws ec2 describe-vpcs --query 'Vpcs[*].[VpcId,Tags[?Key==`Name`].Value|[0],IsDefault]' --output table
   ```
   Pick a VPC with public subnets. The default VPC works for most deployments.

### Bedrock Model Access

The response generator Lambda uses Amazon Bedrock for answer synthesis. You must enable model access before deploying:

1. Open the [Bedrock console](https://console.aws.amazon.com/bedrock/)
2. Go to **Model access** in the left sidebar
3. Enable access for:
   - **Anthropic Claude Sonnet 4.6** (or whichever model you set in `BEDROCK_MODEL_ID`)
   - **Amazon Titan Embed Text V2** (used for KB embeddings)
4. Wait for access status to show "Access granted"

### SES Email Identity Setup

SES must be configured for both sending and receiving email:

1. **Verify your domain or email addresses** in the [SES console](https://console.aws.amazon.com/ses/)
2. If your account is in the **SES sandbox**, you can only send to verified addresses. [Request production access](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html) for unrestricted sending.
3. Ensure SES is configured in the same region as your deployment.

---

## Deployment

### Option A: Automated Deployment (CodeBuild)

This method uses `deploy.sh` to create a CodeBuild project that deploys all 3 CDK stacks. We recommend running this from **AWS CloudShell**, which comes with AWS CLI and credentials pre-configured.

1. **Open AWS CloudShell**

   In the AWS Console, click the CloudShell icon in the top navigation bar (or search for "CloudShell"). Make sure you are in the correct deployment region.

2. **Clone the repository**
   ```bash
   git clone <repo-url>
   cd <repo-name>
   ```
   If the repository is private, use a GitHub personal access token:
   ```bash
   git clone https://<username>:<token>@github.com/<org>/<repo>.git
   ```

3. **Make the script executable**
   ```bash
   chmod +x deploy.sh
   ```

4. **Run the deployment**
   ```bash
   ./deploy.sh
   ```

5. **Follow the prompts:**
   - Enter your VPC ID when asked
   - Enter the 3 email addresses (inbound, outbound, staff review)
   - Configure crawler schedule (or press Enter for defaults)
   - Confirm the configuration summary
   - Wait for CodeBuild to complete (typically 10–15 minutes)

6. **Note the outputs** printed at the end:
   - Crawler S3 bucket name
   - ECS cluster ARN
   - Knowledge Base ID
   - Data Source ID

> The script creates a CodeBuild project, starts a build, and polls until completion. View real-time logs in the CodeBuild console link printed during execution.
>
> **Note**: If CloudShell disconnects during the polling phase (it times out after ~20 minutes of inactivity), the CodeBuild job continues running independently. You can check the build status in the CodeBuild console or by reconnecting to CloudShell and running:
> ```bash
> aws codebuild list-builds-for-project --project-name kcmo-chatbot-deploy --query 'ids[0]' --output text
> aws codebuild batch-get-builds --ids <BUILD_ID> --query 'builds[0].buildStatus' --output text
> ```

### Option B: Manual Deployment (Local CDK)

Deploy directly from your machine without CodeBuild.

1. **Navigate to the backend directory**
   ```bash
   cd backend
   ```

2. **Synthesize all stacks** (validates templates without deploying)
   ```bash
   npx cdk synth -c vpcId=vpc-xxxxxxxxx --quiet
   ```

3. **Deploy stacks in order**

   The stacks must be deployed sequentially due to cross-stack dependencies:

   ```bash
   # Stack 1: Crawler (ECS, S3 bucket, purge Lambda, EventBridge schedules)
   npx cdk deploy KcmoChatbotCrawlerStack -c vpcId=vpc-xxxxxxxxx --require-approval never

   # Stack 2: Email (SES receipt rules, SQS queues, dispatch Lambda)
   npx cdk deploy EmailIngestionStack -c vpcId=vpc-xxxxxxxxx --require-approval never

   # Stack 3: Knowledge Base (Bedrock KB, response generator, KB sync)
   npx cdk deploy KcmoChatbotKBStack -c vpcId=vpc-xxxxxxxxx --require-approval never
   ```

   Replace `vpc-xxxxxxxxx` with your actual VPC ID.

4. **Note the outputs**

   Each `cdk deploy` prints CloudFormation outputs. Key values:
   - `CrawlerBucketName` — S3 bucket for crawled documents
   - `CrawlerClusterArn` — ECS cluster for manual crawl triggers
   - `KnowledgeBaseId` — Bedrock KB ID
   - `DataSourceId` — Bedrock data source ID

---

## Post-Deployment Verification

### Verify Stack Status

```bash
# All 3 stacks should show CREATE_COMPLETE or UPDATE_COMPLETE
aws cloudformation describe-stacks --stack-name KcmoChatbotCrawlerStack --query 'Stacks[0].StackStatus'
aws cloudformation describe-stacks --stack-name EmailIngestionStack --query 'Stacks[0].StackStatus'
aws cloudformation describe-stacks --stack-name KcmoChatbotKBStack --query 'Stacks[0].StackStatus'
```

### Verify Lambda Functions

```bash
aws lambda list-functions --query "Functions[?contains(FunctionName, 'kcmo')].FunctionName" --output table
```

Expected functions:
- `kcmo-kb-purge-service`
- `kcmo-kb-sync-service`
- `kcmo-response-generator`
- `kcmo-email-dispatch-service` (or `email-outbound-processor`)

### Verify EventBridge Schedules

```bash
aws events list-rules --query "Rules[?contains(Name, 'kcmo')].{Name:Name,Schedule:ScheduleExpression,State:State}" --output table
```

Expected schedules (all UTC):
| Rule | Default Schedule | Purpose |
|------|----------|---------|
| `kcmo-kb-purge-weekly` | `cron(45 2 ? * SUN *)` | Purge kb-documents/ before crawl |
| `kcmo-crawler-schedule-1/2/3` | `cron(0 3 ? * SUN *)` | Weekly web crawler (13 ECS tasks) |
| `kcmo-kb-sync-weekly` | `cron(0 5 ? * SUN *)` | KB ingestion of crawled content |
| `kcmo-kb-sync-daily` | `cron(0 6 * * ? *)` | KB ingestion of admin responses |

> **Note**: When using `deploy.sh` (Option A), you are prompted to customize the crawler day, hour, and minute. The purge and KB sync schedules are auto-calculated relative to the crawler schedule. When using local CDK deploy (Option B), the schedules fall back to the defaults shown above unless overridden via `-c` context flags (e.g., `-c "crawlerSchedule=cron(0 3 ? * SUN *)"`). 

### Verify Knowledge Base

```bash
aws bedrock-agent list-knowledge-bases --query "knowledgeBaseSummaries[?contains(name, 'kcmo')]"
```

### Trigger a Test Crawl (Optional)

Use `test_crawler.sh` to run a single crawler job manually and verify the full pipeline works end-to-end.

### Activate SES Receipt Rule Set

The SES receipt rule set deploys in an **inactive** state. You must activate it manually for email receiving to work:

1. Go to the [SES console](https://console.aws.amazon.com/ses/) → **Email receiving** → **Rule sets**
2. Select `kcmo-chatbot-rules`
3. Click **Set as active**

> **Note**: Only one receipt rule set can be active per AWS account. Activating this rule set will deactivate any previously active rule set.

---

## Troubleshooting

### Issue: CDK Bootstrap Error
**Symptoms**: `This stack uses assets, so the toolkit stack must be deployed`

**Solution**:
```bash
cdk bootstrap aws://ACCOUNT_ID/us-east-1
```

### Issue: VPC Lookup Failure
**Symptoms**: `Could not find VPC with ID vpc-xxxxxxxxx`

**Solution**:
- Verify the VPC exists in the deployment region: `aws ec2 describe-vpcs --vpc-ids vpc-xxxxxxxxx`
- Ensure `CDK_DEFAULT_ACCOUNT` and `CDK_DEFAULT_REGION` are set (required for VPC lookups at synth time)

### Issue: Bedrock Model Access Denied
**Symptoms**: `AccessDeniedException` when invoking Bedrock model

**Solution**:
- Verify model access is enabled in the [Bedrock console](https://console.aws.amazon.com/bedrock/) under Model Access
- Ensure both Claude Sonnet and Titan Embed Text V2 are enabled
- Check that the `BEDROCK_MODEL_ID` in `.env` matches an enabled model

### Issue: SES Sending Failure
**Symptoms**: Email dispatch Lambda errors with `MessageRejected`

**Solution**:
- Verify email identities are verified in SES
- If in SES sandbox, recipient addresses must also be verified
- Check that the SES region matches the deployment region

### Issue: ECS Task Fails to Start
**Symptoms**: Crawler ECS tasks show `STOPPED` with `CannotPullContainerError`

**Solution**:
- Ensure the VPC has public subnets with internet access
- Verify the ECS task has `assignPublicIp: ENABLED`
- Check that the ECR image was built and pushed successfully during `cdk deploy`

### Issue: Permission Denied During Deployment
**Symptoms**: Access denied errors during `cdk deploy`

**Solution**:
- Verify your AWS credentials: `aws sts get-caller-identity`
- Ensure your IAM user/role has the required permissions (see [Requirements](#access-permissions))
- For CodeBuild deployments, the service role needs `AdministratorAccess` (or equivalent scoped policy)

---

## Cleanup

To remove all deployed resources, destroy stacks in reverse dependency order:

```bash
cd backend

# Stack 3: Knowledge Base
npx cdk destroy KcmoChatbotKBStack --force

# Stack 2: Email
npx cdk destroy EmailIngestionStack --force

# Stack 1: Crawler
npx cdk destroy KcmoChatbotCrawlerStack --force
```

> **Warning**: This deletes all resources including S3 buckets, Lambda functions, SQS queues, and the Bedrock Knowledge Base. The crawler S3 bucket has `RemovalPolicy.RETAIN` and will not be automatically deleted — remove it manually via the S3 console if needed.

---

## Next Steps

After successful deployment:
1. Review the [User Guide](./userGuide.md) to learn how to use the application
2. See the [Modification Guide](./modificationGuide.md) for customization options
