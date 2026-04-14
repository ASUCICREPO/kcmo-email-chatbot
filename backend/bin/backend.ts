#!/usr/bin/env node
// SPDX-License-Identifier: MIT
import * as path from 'path';
import * as dotenv from 'dotenv';
import * as cdk from 'aws-cdk-lib';
import { EmailIngestionOutboundStack } from '../lib/email-ingestion-outbound-stack';
import { CrawlerStack } from '../lib/crawler-stack';
import { KnowledgeBaseStack } from '../lib/knowledge-base-stack';

dotenv.config({ path: path.join(__dirname, '..', '.env') });

function getEnv(key: string, fallback?: string): string {
  const value = process.env[key] ?? fallback;
  if (value === undefined) throw new Error(`Missing required environment variable: ${key}`);
  return value;
}

function envInt(key: string, fallback: number): number {
  const raw = process.env[key];
  return raw !== undefined ? parseInt(raw, 10) : fallback;
}

const app = new cdk.App();

// ADR: Explicit env binding for account/region
// Rationale: SES inbound is only available in us-east-1, us-west-2, eu-west-1.
//            VPC lookups require a concrete account+region at synth time.
// Alternative: Environment-agnostic stack (rejected — breaks VPC lookup and SES region constraint)
const cdkEnv = {
  account: process.env.CDK_DEFAULT_ACCOUNT,
  region:  process.env.CDK_DEFAULT_REGION,
};

const allowedSendersRaw = process.env.ALLOWED_SENDERS ?? '';
const allowedSenders = allowedSendersRaw ? allowedSendersRaw.split(',').map(s => s.trim()) : [];

const emailConfig = {
  inboundEmailAddress:  getEnv('INBOUND_EMAIL_ADDRESS'),
  outboundEmailAddress: getEnv('OUTBOUND_EMAIL_ADDRESS'),
  staffReviewEmail:     getEnv('STAFF_REVIEW_EMAIL'),
  allowedSenders,

  inboundQueueName:  getEnv('INBOUND_QUEUE_NAME',  'kcmo-inbound-queue'),
  inboundDlqName:    getEnv('INBOUND_DLQ_NAME',    'kcmo-inbound-dlq'),
  outboundQueueName: getEnv('OUTBOUND_QUEUE_NAME', 'kcmo-outbound-queue'),
  outboundDlqName:   getEnv('OUTBOUND_DLQ_NAME',   'kcmo-outbound-dlq'),
  queueVisibilityTimeoutSec: envInt('QUEUE_VISIBILITY_TIMEOUT_SEC', 300),
  queueRetentionDays:        envInt('QUEUE_RETENTION_DAYS', 4),
  dlqRetentionDays:          envInt('DLQ_RETENTION_DAYS', 14),
  dlqMaxReceiveCount:        envInt('DLQ_MAX_RECEIVE_COUNT', 3),

  emailDispatchFunctionName: getEnv('EMAIL_DISPATCH_FUNCTION_NAME', 'kcmo-email-dispatch-service'),
  emailDispatchTimeoutSec:   envInt('EMAIL_DISPATCH_TIMEOUT_SEC', 300),
  emailDispatchMemoryMb:     envInt('EMAIL_DISPATCH_MEMORY_MB', 256),
  emailDispatchBatchSize:    envInt('EMAIL_DISPATCH_BATCH_SIZE', 1),

  emailDispatchLogGroup: getEnv('EMAIL_DISPATCH_LOG_GROUP', '/kcmo-chatbot/email-dispatch'),
  logRetentionDays:      getEnv('LOG_RETENTION_DAYS', '90'),

  sesRuleSetName:      getEnv('SES_RULE_SET_NAME',     'kcmo-chatbot-rules'),
  rawEmailPrefix:      getEnv('RAW_EMAIL_PREFIX',      'raw-emails/'),
  adminResponsePrefix: getEnv('ADMIN_RESPONSE_PREFIX', 'admin-responses/'),
};

// ================================================================
// Stack instantiation order:
//   1. CrawlerStack        — owns the shared S3 bucket
//   2. EmailIngestionStack — needs crawlerBucket
//   3. KnowledgeBaseStack  — needs emailBucket, queues, crawlerBucket
//                            also owns the KB sync Lambda + EventBridge rules
//
// ADR: KB sync Lambda lives in KnowledgeBaseStack
// Rationale: KBStack already has kb.knowledgeBaseId and dataSourceId in scope.
//   Putting the sync Lambda in CrawlerStack required Fn.importValue of KB exports,
//   which CDK still traces as a cross-stack reference and flags as cyclic
//   (CrawlerStack → KBStack via importValue, KBStack → CrawlerStack via addDependency).
//   Moving it to KBStack eliminates the cross-stack reference entirely.
// Alternative: separate KbSyncStack (rejected — adds a third stack for one Lambda)
// ================================================================

// ================================================================
// 1. Crawler Stack
// Owns: ECS Fargate web crawler, EventBridge weekly schedule, S3 bucket,
//       KB sync Lambda (wired after KBStack via addKbSync())
// ================================================================
const crawlerStack = new CrawlerStack(app, 'KcmoChatbotCrawlerStack', {
  env: cdkEnv,
  description: 'KCMO Chatbot — ECS Fargate web crawler with EventBridge weekly trigger',
});


// ================================================================
// 2. Email Ingestion & Outbound Stack
// Owns: S3 email bucket, SQS queues, inbound processor Lambda, outbound dispatch Lambda
// ================================================================
const emailStack = new EmailIngestionOutboundStack(app, 'EmailIngestionStack', {
  env: cdkEnv,
  emailConfig,
  chatbotBucket: crawlerStack.crawlerBucket,
  description: 'Email ingestion, SQS queues, and outbound Lambda',
});
emailStack.addDependency(crawlerStack);

// ================================================================
// 3. Knowledge Base Stack
// Owns: S3 vector store, Bedrock KB, S3 data source, response generator Lambda
// ================================================================
const kbStack = new KnowledgeBaseStack(app, 'KcmoChatbotKBStack', {
  env: cdkEnv,
  emailBucket:   emailStack.emailBucket,
  inboundQueue:  emailStack.inboundQueue,
  outboundQueue: emailStack.outboundQueue,
  crawlerBucket: crawlerStack.crawlerBucket,
  kbConfig: {
    knowledgeBaseName: getEnv('KNOWLEDGE_BASE_NAME', 'kcmo-knowledge-base'),
    bedrockModelId:    getEnv('BEDROCK_MODEL_ID', 'us.anthropic.claude-sonnet-4-6'),
    allowedSenders:    getEnv('ALLOWED_SENDERS', ''),
    responseGeneratorFunctionName: getEnv('RESPONSE_GENERATOR_FUNCTION_NAME', 'kcmo-response-generator'),
    responseGeneratorTimeoutSec:   envInt('RESPONSE_GENERATOR_TIMEOUT_SEC', 300),
    responseGeneratorMemoryMb:     envInt('RESPONSE_GENERATOR_MEMORY_MB', 512),
    responseGeneratorBatchSize:    envInt('RESPONSE_GENERATOR_BATCH_SIZE', 1),
  },
  description: 'KCMO Chatbot — Bedrock KB (S3 vectors), response generator Lambda',
});
kbStack.addDependency(crawlerStack);
kbStack.addDependency(emailStack);

