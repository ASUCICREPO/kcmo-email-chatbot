#!/bin/bash
# ============================================================
# KCMO Chatbot — Full Deployment Script
# Uses CodeBuild to deploy 3 CDK stacks:
#   1. KcmoChatbotCrawlerStack  (ECS crawler, S3, purge Lambda)
#   2. EmailIngestionStack       (SES, SQS, email Lambdas)
#   3. KcmoChatbotKBStack        (Bedrock KB, response generator)
#
# Prerequisites:
#   - AWS CLI configured with sufficient permissions
#   - Git repo with remote origin set
# ============================================================

set -euo pipefail

echo "========================================================"
echo "  🚀 KCMO Chatbot — Deployment"
echo "========================================================"
echo ""

# -------------------------------------------------------------------------
# 1. Pre-flight checks
# -------------------------------------------------------------------------

# AWS CLI
if ! command -v aws &> /dev/null; then
    echo "❌ ERROR: AWS CLI not found. Install it first."
    exit 1
fi

# Git repo
GITHUB_URL=$(git remote get-url origin 2>/dev/null || true)
if [ -z "$GITHUB_URL" ]; then
    echo "❌ ERROR: Not a git repository or no remote origin set."
    exit 1
fi
echo "📦 Repo: $GITHUB_URL"

# AWS identity
AWS_ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)
if [ -z "$AWS_ACCOUNT" ]; then
    echo "❌ ERROR: Could not determine AWS account. Check your credentials."
    exit 1
fi

AWS_REGION=$(aws configure get region 2>/dev/null || true)
AWS_REGION=${AWS_REGION:-us-east-1}

echo "🔑 Account: $AWS_ACCOUNT"
echo "🌎 Region:  $AWS_REGION"
echo ""

# -------------------------------------------------------------------------
# 2. VPC configuration
# -------------------------------------------------------------------------

echo "🌐 The crawler ECS tasks require a VPC with public subnets."
echo ""

if [ -n "${VPC_ID:-}" ]; then
    echo "Using VPC_ID from environment: $VPC_ID"
else
    read -p "Enter VPC ID (vpc-xxxxxxxxx): " VPC_ID
fi

# Validate format
if [[ ! "$VPC_ID" =~ ^vpc-[a-f0-9]{8,17}$ ]]; then
    echo "❌ ERROR: Invalid VPC ID format."
    exit 1
fi

# Validate existence
if ! aws ec2 describe-vpcs --vpc-ids "$VPC_ID" --region "$AWS_REGION" > /dev/null 2>&1; then
    echo "❌ ERROR: VPC $VPC_ID not found in $AWS_REGION."
    exit 1
fi

echo "✅ VPC $VPC_ID validated"
echo ""

# -------------------------------------------------------------------------
# 3. Email configuration (required by CDK — no defaults)
# -------------------------------------------------------------------------

# Helper: read a value from backend/.env if present, else prompt
read_email_var() {
    local var_name="$1"
    local prompt_msg="$2"
    local current_val="${!var_name:-}"

    # Already set in environment — use it
    if [ -n "$current_val" ]; then
        echo "Using $var_name from environment: $current_val"
        return
    fi

    # Try backend/.env
    if [ -f "backend/.env" ]; then
        local env_val
        env_val=$(grep -E "^${var_name}=" backend/.env 2>/dev/null | head -1 | cut -d'=' -f2-)
        if [ -n "$env_val" ]; then
            export "$var_name=$env_val"
            echo "Using $var_name from backend/.env: $env_val"
            return
        fi
    fi

    # Prompt interactively
    read -p "$prompt_msg: " input_val
    if [ -z "$input_val" ]; then
        echo "❌ ERROR: $var_name is required."
        exit 1
    fi
    export "$var_name=$input_val"
}

echo "📧 The CDK stacks require 3 email addresses for SES configuration."
echo ""

read_email_var "INBOUND_EMAIL_ADDRESS"  "Inbound email address (e.g. inquiries@yourdomain.com)"
read_email_var "OUTBOUND_EMAIL_ADDRESS" "Outbound email address (e.g. noreply@yourdomain.com)"
read_email_var "STAFF_REVIEW_EMAIL"     "Staff review email address (e.g. staff-review@yourdomain.com)"

echo ""

# -------------------------------------------------------------------------
# 4. Schedule configuration
# -------------------------------------------------------------------------
# EventBridge uses UTC. We ask for day + hour + minute in plain language
# and construct the cron expressions internally.
# Purge runs 15 min before crawler; KB doc sync runs 2h after crawler.

VALID_DAYS="SUN MON TUE WED THU FRI SAT"

echo "--------------------------------------------------------"
echo "  ⏰ Schedule Configuration"
echo "  All times are in UTC (Coordinated Universal Time)."
echo "  Press Enter to accept the default shown in [brackets]."
echo "--------------------------------------------------------"
echo ""

# --- Crawler schedule ---
echo "1) Web Crawler — crawls city websites to update the knowledge base."
echo "   Runs weekly on a single day."
echo ""
echo "   Valid days: SUN MON TUE WED THU FRI SAT"
read -p "   Day of week [SUN]: " CRAWLER_DAY
CRAWLER_DAY=${CRAWLER_DAY:-SUN}
CRAWLER_DAY=$(echo "$CRAWLER_DAY" | tr '[:lower:]' '[:upper:]')
if [[ ! " $VALID_DAYS " =~ " $CRAWLER_DAY " ]]; then
    echo "❌ ERROR: Invalid day '$CRAWLER_DAY'. Must be one of: $VALID_DAYS"
    exit 1
fi

read -p "   Hour in UTC (0-23) [3]: " CRAWLER_HOUR
CRAWLER_HOUR=${CRAWLER_HOUR:-3}
if [[ ! "$CRAWLER_HOUR" =~ ^[0-9]+$ ]] || [ "$CRAWLER_HOUR" -lt 0 ] || [ "$CRAWLER_HOUR" -gt 23 ]; then
    echo "❌ ERROR: Hour must be 0-23."
    exit 1
fi

read -p "   Minute (0-59) [0]: " CRAWLER_MIN
CRAWLER_MIN=${CRAWLER_MIN:-0}
if [[ ! "$CRAWLER_MIN" =~ ^[0-9]+$ ]] || [ "$CRAWLER_MIN" -lt 0 ] || [ "$CRAWLER_MIN" -gt 59 ]; then
    echo "❌ ERROR: Minute must be 0-59."
    exit 1
fi

CRAWLER_SCHEDULE="cron($CRAWLER_MIN $CRAWLER_HOUR ? * $CRAWLER_DAY *)"

# --- Auto-calculate purge (15 min before crawler) ---
PURGE_MIN=$((CRAWLER_MIN - 15))
PURGE_HOUR=$CRAWLER_HOUR
PURGE_DAY=$CRAWLER_DAY
if [ "$PURGE_MIN" -lt 0 ]; then
    PURGE_MIN=$((PURGE_MIN + 60))
    PURGE_HOUR=$((PURGE_HOUR - 1))
    if [ "$PURGE_HOUR" -lt 0 ]; then
        PURGE_HOUR=23
        # Roll back one day
        DAY_INDEX=0
        for d in $VALID_DAYS; do
            if [ "$d" = "$PURGE_DAY" ]; then break; fi
            DAY_INDEX=$((DAY_INDEX + 1))
        done
        PREV_INDEX=$(( (DAY_INDEX - 1 + 7) % 7 ))
        IDX=0
        for d in $VALID_DAYS; do
            if [ "$IDX" -eq "$PREV_INDEX" ]; then PURGE_DAY=$d; break; fi
            IDX=$((IDX + 1))
        done
    fi
fi
KB_PURGE_SCHEDULE="cron($PURGE_MIN $PURGE_HOUR ? * $PURGE_DAY *)"

# --- Auto-calculate KB doc sync (2h after crawler) ---
SYNC_MIN=$CRAWLER_MIN
SYNC_HOUR=$((CRAWLER_HOUR + 2))
SYNC_DAY=$CRAWLER_DAY
if [ "$SYNC_HOUR" -gt 23 ]; then
    SYNC_HOUR=$((SYNC_HOUR - 24))
    DAY_INDEX=0
    for d in $VALID_DAYS; do
        if [ "$d" = "$SYNC_DAY" ]; then break; fi
        DAY_INDEX=$((DAY_INDEX + 1))
    done
    NEXT_INDEX=$(( (DAY_INDEX + 1) % 7 ))
    IDX=0
    for d in $VALID_DAYS; do
        if [ "$IDX" -eq "$NEXT_INDEX" ]; then SYNC_DAY=$d; break; fi
        IDX=$((IDX + 1))
    done
fi
KB_SYNC_DOCS_SCHEDULE="cron($SYNC_MIN $SYNC_HOUR ? * $SYNC_DAY *)"

echo ""
echo "   🕷️  Crawler:          $CRAWLER_DAY $(printf '%02d:%02d' $CRAWLER_HOUR $CRAWLER_MIN) UTC"
echo "   🗑️  KB Purge (auto):  $PURGE_DAY $(printf '%02d:%02d' $PURGE_HOUR $PURGE_MIN) UTC  (15 min before crawler)"
echo "   🔄 KB Sync (auto):   $SYNC_DAY $(printf '%02d:%02d' $SYNC_HOUR $SYNC_MIN) UTC  (2h after crawler)"
echo ""

# --- Daily admin-responses sync ---
echo "2) Admin Response Sync — ingests staff-approved replies into the KB."
echo "   Runs every day."
echo ""
read -p "   Hour in UTC (0-23) [6]: " ADMIN_SYNC_HOUR
ADMIN_SYNC_HOUR=${ADMIN_SYNC_HOUR:-6}
if [[ ! "$ADMIN_SYNC_HOUR" =~ ^[0-9]+$ ]] || [ "$ADMIN_SYNC_HOUR" -lt 0 ] || [ "$ADMIN_SYNC_HOUR" -gt 23 ]; then
    echo "❌ ERROR: Hour must be 0-23."
    exit 1
fi

read -p "   Minute (0-59) [0]: " ADMIN_SYNC_MIN
ADMIN_SYNC_MIN=${ADMIN_SYNC_MIN:-0}
if [[ ! "$ADMIN_SYNC_MIN" =~ ^[0-9]+$ ]] || [ "$ADMIN_SYNC_MIN" -lt 0 ] || [ "$ADMIN_SYNC_MIN" -gt 59 ]; then
    echo "❌ ERROR: Minute must be 0-59."
    exit 1
fi

KB_SYNC_ADMIN_SCHEDULE="cron($ADMIN_SYNC_MIN $ADMIN_SYNC_HOUR * * ? *)"

echo ""
echo "   📋 Admin Sync:       Daily $(printf '%02d:%02d' $ADMIN_SYNC_HOUR $ADMIN_SYNC_MIN) UTC"
echo ""

# -------------------------------------------------------------------------
# 5. Project name
# -------------------------------------------------------------------------

if [ -z "${PROJECT_NAME:-}" ]; then
    read -p "CodeBuild project name [kcmo-chatbot-deploy]: " PROJECT_NAME
    PROJECT_NAME=${PROJECT_NAME:-kcmo-chatbot-deploy}
fi

echo ""
echo "📋 Configuration:"
echo "  Project:  $PROJECT_NAME"
echo "  Repo:     $GITHUB_URL"
echo "  Account:  $AWS_ACCOUNT"
echo "  Region:   $AWS_REGION"
echo "  VPC:      $VPC_ID"
echo "  Inbound:  $INBOUND_EMAIL_ADDRESS"
echo "  Outbound: $OUTBOUND_EMAIL_ADDRESS"
echo "  Staff:    $STAFF_REVIEW_EMAIL"
echo ""
echo "  Schedules (UTC):"
echo "    Crawler:      $CRAWLER_DAY $(printf '%02d:%02d' $CRAWLER_HOUR $CRAWLER_MIN)"
echo "    KB Purge:     $PURGE_DAY $(printf '%02d:%02d' $PURGE_HOUR $PURGE_MIN)  (auto: 15 min before crawler)"
echo "    KB Doc Sync:  $SYNC_DAY $(printf '%02d:%02d' $SYNC_HOUR $SYNC_MIN)  (auto: 2h after crawler)"
echo "    Admin Sync:   Daily $(printf '%02d:%02d' $ADMIN_SYNC_HOUR $ADMIN_SYNC_MIN)"
echo ""
read -p "Proceed? (y/N) " CONFIRM
if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
    echo "🚫 Aborted."
    exit 0
fi
echo ""

# -------------------------------------------------------------------------
# 6. IAM role for CodeBuild
# -------------------------------------------------------------------------

ROLE_NAME="${PROJECT_NAME}-codebuild-role"

if ! aws iam get-role --role-name "$ROLE_NAME" > /dev/null 2>&1; then
    echo "🔐 Creating IAM role: $ROLE_NAME"

    TRUST_POLICY='{
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Service": "codebuild.amazonaws.com"},
            "Action": "sts:AssumeRole"
        }]
    }'

    aws iam create-role \
        --role-name "$ROLE_NAME" \
        --assume-role-policy-document "$TRUST_POLICY" > /dev/null

    # CDK deploy needs broad permissions (creates IAM roles, ECS, S3, Lambda, etc.)
    aws iam attach-role-policy \
        --role-name "$ROLE_NAME" \
        --policy-arn "arn:aws:iam::aws:policy/AdministratorAccess"

    echo "⏳ Waiting for IAM role propagation..."
    sleep 10
    echo "✅ IAM role created"
else
    echo "✅ IAM role exists: $ROLE_NAME"
fi

ROLE_ARN=$(aws iam get-role --role-name "$ROLE_NAME" --query 'Role.Arn' --output text)

# -------------------------------------------------------------------------
# 7. Create or update CodeBuild project
# -------------------------------------------------------------------------

echo "⚙️  Setting up CodeBuild project..."

ENV_VARS='[
    {"name": "AWS_ACCOUNT",            "value": "'"$AWS_ACCOUNT"'"},
    {"name": "AWS_REGION",             "value": "'"$AWS_REGION"'"},
    {"name": "VPC_ID",                 "value": "'"$VPC_ID"'"},
    {"name": "INBOUND_EMAIL_ADDRESS",  "value": "'"$INBOUND_EMAIL_ADDRESS"'"},
    {"name": "OUTBOUND_EMAIL_ADDRESS", "value": "'"$OUTBOUND_EMAIL_ADDRESS"'"},
    {"name": "STAFF_REVIEW_EMAIL",     "value": "'"$STAFF_REVIEW_EMAIL"'"},
    {"name": "CRAWLER_SCHEDULE",       "value": "'"$CRAWLER_SCHEDULE"'"},
    {"name": "KB_PURGE_SCHEDULE",      "value": "'"$KB_PURGE_SCHEDULE"'"},
    {"name": "KB_SYNC_DOCS_SCHEDULE",  "value": "'"$KB_SYNC_DOCS_SCHEDULE"'"},
    {"name": "KB_SYNC_ADMIN_SCHEDULE", "value": "'"$KB_SYNC_ADMIN_SCHEDULE"'"}
]'

BUILD_ENV='{
    "type": "LINUX_CONTAINER",
    "image": "aws/codebuild/amazonlinux-x86_64-standard:5.0",
    "computeType": "BUILD_GENERAL1_MEDIUM",
    "environmentVariables": '"$ENV_VARS"'
}'

SOURCE='{
    "type": "GITHUB",
    "location": "'"$GITHUB_URL"'",
    "buildspec": "buildspec.yml"
}'

if aws codebuild batch-get-projects --names "$PROJECT_NAME" --query 'projects[0].name' --output text 2>/dev/null | grep -q "$PROJECT_NAME"; then
    echo "🔄 Updating existing CodeBuild project..."
    aws codebuild update-project \
        --name "$PROJECT_NAME" \
        --source "$SOURCE" \
        --artifacts '{"type": "NO_ARTIFACTS"}' \
        --environment "$BUILD_ENV" \
        --service-role "$ROLE_ARN" > /dev/null
    echo "✅ CodeBuild project updated"
else
    echo "🆕 Creating CodeBuild project..."
    aws codebuild create-project \
        --name "$PROJECT_NAME" \
        --source "$SOURCE" \
        --artifacts '{"type": "NO_ARTIFACTS"}' \
        --environment "$BUILD_ENV" \
        --service-role "$ROLE_ARN" > /dev/null
    echo "✅ CodeBuild project created"
fi

# -------------------------------------------------------------------------
# 8. Start CodeBuild
# -------------------------------------------------------------------------

echo ""
echo "🏗️  Starting CDK deployment via CodeBuild..."

BUILD_ID=$(aws codebuild start-build \
    --project-name "$PROJECT_NAME" \
    --query 'build.id' \
    --output text)

if [ -z "$BUILD_ID" ] || [ "$BUILD_ID" = "None" ]; then
    echo "❌ ERROR: Failed to start CodeBuild."
    exit 1
fi

echo "🔨 Build ID: $BUILD_ID"
echo ""

# -------------------------------------------------------------------------
# 9. Poll build status
# -------------------------------------------------------------------------

echo "⏳ Waiting for deployment to complete..."
echo "📋 (View logs: https://$AWS_REGION.console.aws.amazon.com/codesuite/codebuild/projects/$PROJECT_NAME/history)"
echo ""

while true; do
    BUILD_STATUS=$(aws codebuild batch-get-builds \
        --ids "$BUILD_ID" \
        --query 'builds[0].buildStatus' \
        --output text)

    PHASE=$(aws codebuild batch-get-builds \
        --ids "$BUILD_ID" \
        --query 'builds[0].currentPhase' \
        --output text 2>/dev/null || echo "UNKNOWN")

    case $BUILD_STATUS in
        "IN_PROGRESS")
            echo "  [$PHASE] in progress... ($(date '+%H:%M:%S'))"
            sleep 30
            ;;
        "SUCCEEDED")
            echo ""
            echo "✅ CDK deployment succeeded"
            break
            ;;
        "FAILED"|"FAULT"|"TIMED_OUT"|"STOPPED")
            echo ""
            echo "❌ ERROR: Build $BUILD_STATUS"
            echo "📋 Check logs: https://$AWS_REGION.console.aws.amazon.com/codesuite/codebuild/projects/$PROJECT_NAME/history"
            exit 1
            ;;
        *)
            echo "  Status: $BUILD_STATUS"
            sleep 30
            ;;
    esac
done

# -------------------------------------------------------------------------
# 10. Print stack outputs
# -------------------------------------------------------------------------

echo ""
echo "========================================================"
echo "  📦 Stack Outputs"
echo "========================================================"
echo ""

# Crawler stack
CRAWLER_BUCKET=$(aws cloudformation describe-stacks \
    --stack-name KcmoChatbotCrawlerStack \
    --query 'Stacks[0].Outputs[?ExportName==`KcmoCrawlerBucketName`].OutputValue' \
    --output text 2>/dev/null || echo "N/A")

CRAWLER_CLUSTER=$(aws cloudformation describe-stacks \
    --stack-name KcmoChatbotCrawlerStack \
    --query 'Stacks[0].Outputs[?OutputKey==`CrawlerClusterArn`].OutputValue' \
    --output text 2>/dev/null || echo "N/A")

# KB stack
KB_ID=$(aws cloudformation describe-stacks \
    --stack-name KcmoChatbotKBStack \
    --query 'Stacks[0].Outputs[?ExportName==`KcmoKnowledgeBaseId`].OutputValue' \
    --output text 2>/dev/null || echo "N/A")

DATA_SOURCE_ID=$(aws cloudformation describe-stacks \
    --stack-name KcmoChatbotKBStack \
    --query 'Stacks[0].Outputs[?ExportName==`KcmoDataSourceId`].OutputValue' \
    --output text 2>/dev/null || echo "N/A")

echo "  Crawler Bucket:    $CRAWLER_BUCKET"
echo "  ECS Cluster:       $CRAWLER_CLUSTER"
echo "  Knowledge Base ID: $KB_ID"
echo "  Data Source ID:    $DATA_SOURCE_ID"
echo "  VPC:               $VPC_ID"
echo ""
echo "========================================================"
echo "  🎉 Deployment complete"
echo "========================================================"
echo ""
echo "📅 Configured schedules (UTC):"
echo "  🕷️  Crawler:      $CRAWLER_DAY $(printf '%02d:%02d' $CRAWLER_HOUR $CRAWLER_MIN)  (weekly)"
echo "  🗑️  KB Purge:     $PURGE_DAY $(printf '%02d:%02d' $PURGE_HOUR $PURGE_MIN)  (15 min before crawler)"
echo "  🔄 KB Doc Sync:  $SYNC_DAY $(printf '%02d:%02d' $SYNC_HOUR $SYNC_MIN)  (2h after crawler)"
echo "  📋 Admin Sync:   Daily $(printf '%02d:%02d' $ADMIN_SYNC_HOUR $ADMIN_SYNC_MIN)"
echo ""
echo "💡 To trigger a manual crawl and fill the Knowledge Base, run:"
echo "  cd backend && ./test_crawler.sh ecs all"
echo ""
echo "  This will trigger all 13 crawler jobs at once, scraping all configured"
echo "  city websites and storing the results in S3 for KB ingestion."
echo ""
echo "  To run a single job, use a job ID from backend/crawler-jobs.json:"
echo "  ./test_crawler.sh ecs kcmo-information-bulletins"
echo ""
