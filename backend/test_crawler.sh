#!/bin/bash
# ============================================================
# KCMO Crawler Test Script
#
# Modes:
#   local  — run crawler locally using Python venv (fast iteration)
#   ecs    — trigger a real ECS Fargate task using CDK stack outputs
#
# Usage:
#   ./test_crawler.sh local  [job-id]
#   ./test_crawler.sh ecs    [job-id]
#   ./test_crawler.sh ecs    all              ← triggers all 13 production jobs
#   ./test_crawler.sh ecs    test [job-id]   ← triggers job writing to test-kb-docs/ prefix
#
# Examples:
#   ./test_crawler.sh local kcmo-information-bulletins
#   ./test_crawler.sh ecs   municode-ch88-zoning-dev-code
#   ./test_crawler.sh ecs   test kcmo-trash-recycling    ← writes to test-kb-docs/
#   ./test_crawler.sh ecs   test kcmo-short-term-rentals ← writes to test-kb-docs/
#   ./test_crawler.sh ecs   all
#
# If job-id is omitted, defaults to: kcmo-information-bulletins
# ============================================================

set -e

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

JOBS_CONFIG="$(dirname "$0")/crawler-jobs.json"

# Verify jq is available — required to parse crawler-jobs.json
if ! command -v jq &>/dev/null; then
  echo -e "${RED}Error: 'jq' is required but not installed.${NC}"
  echo "Install it with: brew install jq"
  exit 1
fi

# Verify config file exists
if [[ ! -f "$JOBS_CONFIG" ]]; then
  echo -e "${RED}Error: crawler-jobs.json not found at $JOBS_CONFIG${NC}"
  exit 1
fi

# Build ALL_JOBS list dynamically from the JSON config
ALL_JOBS=$(jq -r '.[].jobId' "$JOBS_CONFIG" | tr '\n' ' ')

# ============================================================
# Job lookup — reads all fields from crawler-jobs.json
# ============================================================
get_job_field() {
  local job_id="$1"
  local field="$2"
  jq -r --arg id "$job_id" --arg field "$field" \
    '.[] | select(.jobId == $id) | .[$field] // empty' "$JOBS_CONFIG"
}

get_job_url()       { get_job_field "$1" "url"; }
get_job_browser()   { get_job_field "$1" "useBrowser"; }
get_job_scope()     { get_job_field "$1" "scopeType"; }
get_job_max_pages() { get_job_field "$1" "maxPages"; }
get_job_max_depth() { get_job_field "$1" "maxDepth"; }
get_job_pdf_scope() { get_job_field "$1" "pdfScope"; }
get_job_doc_scope() { get_job_field "$1" "docScope"; }
# Returns extraSeeds as a compact JSON array string, e.g. '["url1","url2"]'
# Returns '[]' if the field is absent (jq outputs 'null' for missing fields → default to [])
get_job_extra_seeds() {
  local result
  result=$(jq -c --arg id "$1" '.[] | select(.jobId == $id) | .extraSeeds // []' "$JOBS_CONFIG")
  echo "${result:-[]}"
}

# ============================================================
# Parse args
# ============================================================
MODE="${1:-local}"
JOB_ID="${2:-kcmo-information-bulletins}"
TEST_MODE=false

if [[ "$MODE" != "local" && "$MODE" != "ecs" ]]; then
  echo -e "${RED}Error: mode must be 'local' or 'ecs'${NC}"
  echo "Usage: ./test_crawler.sh [local|ecs] [job-id|all|test <job-id>]"
  exit 1
fi

# Handle: ./test_crawler.sh ecs test [job-id]
if [[ "$MODE" == "ecs" && "$JOB_ID" == "test" ]]; then
  TEST_MODE=true
  JOB_ID="${3:-kcmo-information-bulletins}"
fi

# ============================================================
# ECS MODE
# ============================================================
if [[ "$MODE" == "ecs" ]]; then
  echo -e "${CYAN}========================================"
  echo -e "  KCMO Crawler — ECS Mode"
  echo -e "========================================${NC}"

  STACK_NAME="KcmoChatbotCrawlerStack"

  echo -e "${YELLOW}Fetching CDK stack outputs...${NC}"

  CLUSTER_ARN=$(aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --query "Stacks[0].Outputs[?OutputKey=='CrawlerClusterArn'].OutputValue" \
    --output text)

  TASK_DEF_ARN=$(aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --query "Stacks[0].Outputs[?OutputKey=='CrawlerTaskDefinitionArn'].OutputValue" \
    --output text)

  VPC_ID=$(aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --query "Stacks[0].Outputs[?OutputKey=='CrawlerVpcId'].OutputValue" \
    --output text)

  if [[ -z "$CLUSTER_ARN" || -z "$TASK_DEF_ARN" || -z "$VPC_ID" ]]; then
    echo -e "${RED}Error: Could not fetch stack outputs. Is KcmoChatbotCrawlerStack deployed?${NC}"
    echo "Run: cd backend && npx cdk deploy KcmoChatbotCrawlerStack"
    exit 1
  fi

  echo -e "  Cluster:   ${CLUSTER_ARN}"
  echo -e "  Task def:  ${TASK_DEF_ARN}"

  SUBNET_ID=$(aws ec2 describe-subnets \
    --filters "Name=vpc-id,Values=$VPC_ID" "Name=map-public-ip-on-launch,Values=true" \
    --query "Subnets[0].SubnetId" \
    --output text)

  SG_ID=$(aws ec2 describe-security-groups \
    --filters "Name=vpc-id,Values=$VPC_ID" "Name=tag:aws:cloudformation:stack-name,Values=$STACK_NAME" \
    --query "SecurityGroups[0].GroupId" \
    --output text)

  echo -e "  VPC:       ${VPC_ID}"
  echo -e "  Subnet:    ${SUBNET_ID}"
  echo -e "  Sec Group: ${SG_ID}"
  echo ""

  # Helper to trigger one ECS task
  # $1 = job_id, $2 = s3_prefix override (optional, defaults to kb-documents)
  trigger_ecs_job() {
    local job_id="$1"
    local s3_prefix="${2:-kb-documents}"
    local url browser scope max_pages max_depth pdf_scope doc_scope extra_seeds
    url=$(get_job_url "$job_id")
    browser=$(get_job_browser "$job_id")
    scope=$(get_job_scope "$job_id")
    max_pages=$(get_job_max_pages "$job_id")
    max_depth=$(get_job_max_depth "$job_id")
    pdf_scope=$(get_job_pdf_scope "$job_id")
    doc_scope=$(get_job_doc_scope "$job_id")
    extra_seeds=$(get_job_extra_seeds "$job_id")

    if [[ -z "$url" ]]; then
      echo -e "${RED}Unknown job-id: $job_id${NC}"
      echo "Available jobs:"
      for j in $ALL_JOBS; do echo "  $j"; done
      exit 1
    fi

    echo -e "${YELLOW}Triggering ECS task: ${job_id}${NC}"
    echo -e "  URL:         ${url}"
    echo -e "  USE_BROWSER: ${browser}"
    echo -e "  SCOPE_TYPE:  ${scope}"
    echo -e "  MAX_PAGES:   ${max_pages}"
    echo -e "  MAX_DEPTH:   ${max_depth}"
    echo -e "  PDF_SCOPE:   ${pdf_scope}"
    echo -e "  DOC_SCOPE:   ${doc_scope}"
    echo -e "  EXTRA_SEEDS: ${extra_seeds}"
    echo -e "  S3_PREFIX:   ${s3_prefix}"

    TASK_ARN=$(aws ecs run-task \
      --cluster "$CLUSTER_ARN" \
      --task-definition "$TASK_DEF_ARN" \
      --launch-type FARGATE \
      --network-configuration "awsvpcConfiguration={subnets=[$SUBNET_ID],securityGroups=[$SG_ID],assignPublicIp=ENABLED}" \
      --overrides "{
        \"containerOverrides\": [{
          \"name\": \"CrawlerContainer\",
          \"environment\": [
            {\"name\": \"SEED_URL\",    \"value\": \"$url\"},
            {\"name\": \"JOB_ID\",      \"value\": \"$job_id\"},
            {\"name\": \"USE_BROWSER\", \"value\": \"$browser\"},
            {\"name\": \"SCOPE_TYPE\",  \"value\": \"$scope\"},
            {\"name\": \"MAX_PAGES\",   \"value\": \"$max_pages\"},
            {\"name\": \"MAX_DEPTH\",   \"value\": \"$max_depth\"},
            {\"name\": \"PDF_SCOPE\",   \"value\": \"$pdf_scope\"},
            {\"name\": \"DOC_SCOPE\",   \"value\": \"$doc_scope\"},
            {\"name\": \"EXTRA_SEEDS\", \"value\": $(echo "$extra_seeds" | jq -Rs .)},
            {\"name\": \"S3_PREFIX\",   \"value\": \"$s3_prefix\"},
            {\"name\": \"USE_S3\",      \"value\": \"true\"}
          ]
        }]
      }" \
      --query "tasks[0].taskArn" --output text)

    echo -e "  ${GREEN}Task started: ${TASK_ARN}${NC}"
    echo -e "  Monitor logs:"
    echo -e "    aws logs tail /ecs/web-crawler-WebCrawler --follow"
    echo ""
  }

  if [[ "$TEST_MODE" == "true" && "$JOB_ID" == "all" ]]; then
    echo -e "${YELLOW}Triggering ALL jobs in test mode (writes to test-kb-docs/)...${NC}"
    echo ""
    for job in $ALL_JOBS; do
      trigger_ecs_job "$job" "test-kb-docs"
    done
    echo -e "${GREEN}All test ECS tasks submitted.${NC}"
  elif [[ "$JOB_ID" == "all" ]]; then
    echo -e "${YELLOW}Triggering all crawler jobs (writes to kb-documents/)...${NC}"
    echo ""
    for job in $ALL_JOBS; do
      trigger_ecs_job "$job"
    done
    echo -e "${GREEN}All ECS tasks submitted.${NC}"
  elif [[ "$TEST_MODE" == "true" ]]; then
    echo -e "${YELLOW}Triggering test job: ${JOB_ID} (writes to test-kb-docs/)...${NC}"
    echo ""
    trigger_ecs_job "$JOB_ID" "test-kb-docs"
    echo -e "${GREEN}Test ECS task submitted.${NC}"
  else
    trigger_ecs_job "$JOB_ID"
  fi

  exit 0
fi

# ============================================================
# LOCAL MODE
# ============================================================
echo -e "${CYAN}========================================"
echo -e "  KCMO Crawler — Local Mode"
echo -e "========================================${NC}"

URL=$(get_job_url "$JOB_ID")
BROWSER=$(get_job_browser "$JOB_ID")
SCOPE=$(get_job_scope "$JOB_ID")

if [[ -z "$URL" ]]; then
  echo -e "${RED}Unknown job-id: $JOB_ID${NC}"
  echo "Available jobs:"
  for j in $ALL_JOBS; do echo "  $j"; done
  exit 1
fi

echo -e "${YELLOW}Job ID:      ${JOB_ID}${NC}"
echo -e "${YELLOW}URL:         ${URL}${NC}"
echo -e "${YELLOW}USE_BROWSER: ${BROWSER}${NC}"
echo -e "${YELLOW}SCOPE_TYPE:  ${SCOPE}${NC}"
echo ""

# Set up venv
if [ ! -d "venv" ]; then
  echo -e "${YELLOW}Creating virtual environment...${NC}"
  python3 -m venv venv
fi

source venv/bin/activate

# Install deps if needed
if ! python3 -c "import aiohttp" 2>/dev/null; then
  echo -e "${YELLOW}Installing dependencies...${NC}"
  pip3 install -q -r requirements.txt
fi

# Install Chromium if browser mode is on
if [[ "$BROWSER" == "on" ]]; then
  if ! python3 -c "from playwright.sync_api import sync_playwright; sync_playwright().start().chromium.launch()" 2>/dev/null; then
    echo -e "${YELLOW}Installing Chromium for browser mode...${NC}"
    playwright install chromium
  fi
fi

mkdir -p output

echo -e "${GREEN}Starting local crawl (max 50 pages for testing)...${NC}"
echo ""

JOB_ID="$JOB_ID" \
USE_BROWSER="$BROWSER" \
SCOPE_TYPE="$SCOPE" \
  python3 -m worker.main \
    --url "$URL" \
    --max-pages 50 \
    2>&1 | tee "crawler_test_${JOB_ID}.log"

echo ""
echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}Local crawl complete!${NC}"
echo -e "${GREEN}========================================${NC}"
echo ""
echo -e "  Log:    crawler_test_${JOB_ID}.log"
echo -e "  Output: output/"
echo ""

JOB_DIR=$(ls -t output/ | head -n 1)
if [ -n "$JOB_DIR" ]; then
  echo -e "${YELLOW}Job directory: output/${JOB_DIR}${NC}"
  if [ -d "output/${JOB_DIR}/all/markdown" ]; then
    MD_COUNT=$(ls -1 "output/${JOB_DIR}/all/markdown/"*.md 2>/dev/null | wc -l)
    echo "  Markdown files: $MD_COUNT"
  fi
  if [ -d "output/${JOB_DIR}/pdfs" ]; then
    PDF_COUNT=$(ls -1 "output/${JOB_DIR}/pdfs/"*.pdf 2>/dev/null | wc -l)
    echo "  PDF files: $PDF_COUNT"
  fi
fi
