// SPDX-License-Identifier: MIT
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { RemovalPolicy } from "aws-cdk-lib";
import { Construct } from "constructs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as lambda_event_sources from "aws-cdk-lib/aws-lambda-event-sources";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as events from "aws-cdk-lib/aws-events";
import * as events_targets from "aws-cdk-lib/aws-events-targets";
import { bedrock, s3vectors } from "@cdklabs/generative-ai-cdk-constructs";

// ---------------------------------------------------------------
// Configuration interface — all values resolved in bin/backend.ts
// from .env / cdk.json context. Cross-stack CDK construct refs
// (emailBucket, inboundQueue, outboundQueue) are passed as props.
// ---------------------------------------------------------------
export interface KbConfig {
  /** Bedrock KB name */
  knowledgeBaseName: string;
  /** Foundation model ID for answer synthesis — must be enabled in Bedrock Model Access */
  bedrockModelId: string;
  /** Comma-separated list of allowed sender emails (empty = allow all) */
  allowedSenders?: string;
  /** Response Generator Lambda tuning */
  responseGeneratorFunctionName: string;
  responseGeneratorTimeoutSec: number;
  responseGeneratorMemoryMb: number;
  responseGeneratorBatchSize: number;
}

export interface KnowledgeBaseStackProps extends cdk.StackProps {
  kbConfig: KbConfig;
  /** Email bucket from EmailIngestionStack — holds raw-emails/ */
  emailBucket: s3.IBucket;
  /** Inbound SQS queue from EmailIngestionStack — triggers response generator */
  inboundQueue: sqs.IQueue;
  /** Outbound SQS queue from EmailIngestionStack — receives draft responses */
  outboundQueue: sqs.IQueue;
  /** Crawler bucket from CrawlerStack — holds kb-documents/ for KB ingestion */
  crawlerBucket: s3.IBucket;
}

export class KnowledgeBaseStack extends cdk.Stack {
  public readonly knowledgeBaseId: string;
  public readonly dataSourceId: string;

  constructor(scope: Construct, id: string, props: KnowledgeBaseStackProps) {
    super(scope, id, props);

    const { kbConfig: cfg, emailBucket, inboundQueue, outboundQueue, crawlerBucket } = props;

    // ==================== Strands Lambda Layer ====================
    const strandsLayerArn = `arn:aws:lambda:${this.region}:856699698935:layer:strands-agents-py3_12-x86_64:1`;
    const strandsLayer = lambda.LayerVersion.fromLayerVersionArn(this, "StrandsLayer", strandsLayerArn);

    // ==================== Embeddings Model ====================
    // Single source of truth for model + dimension — used by both VectorIndex and KB.
    const embeddingsModel = bedrock.BedrockFoundationModel.TITAN_EMBED_TEXT_V2_1024;

    // ==================== S3 Vector Store ====================
    const vectorBucket = new s3vectors.VectorBucket(this, "KcmoVectorBucket", {
      vectorBucketName: `kcmo-vector-store-${this.account}`,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    const vectorIndex = new s3vectors.VectorIndex(this, "KcmoVectorIndex", {
      vectorBucket,
      vectorIndexName: "kcmo-kb-index",
      dimension: embeddingsModel.vectorDimensions!,
      nonFilterableMetadataKeys: ["AMAZON_BEDROCK_TEXT", "AMAZON_BEDROCK_METADATA"],
    });

    // ==================== Supplemental Data Storage ====================
    // Used by Bedrock Data Automation to store extracted multimodal artifacts.
    const supplementalBucket = new s3.Bucket(this, "SupplementalDataBucket", {
      bucketName: `kcmo-kb-supplemental-${this.account}`,
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    const supplementalStorage = bedrock.SupplementalDataStorageLocation.s3({
      uri: `s3://${supplementalBucket.bucketName}/`,
    });

    // ==================== Knowledge Base ====================
    const kb = new bedrock.VectorKnowledgeBase(this, "KnowledgeBase", {
      name: cfg.knowledgeBaseName,
      description: "KCMO e-check permit KB — sources: ECS web crawler, municipal codes",
      embeddingsModel,
      vectorStore: vectorIndex,
      instruction: "Use this knowledge base to answer questions about KCMO e-check permits, municipal codes, and building regulations.",
      supplementalDataStorageLocations: [supplementalStorage],
    });

    supplementalBucket.grantReadWrite(kb.role);
    this.knowledgeBaseId = kb.knowledgeBaseId;

    // ==================== S3 Data Sources (L2) ====================
    // L2 bedrock.S3DataSource allows one inclusionPrefix per source,
    // so we create two: one for KB documents, one for admin responses.
    const kbDocsDataSource = new bedrock.S3DataSource(this, "S3DataSource", {
      bucket: crawlerBucket,
      knowledgeBase: kb,
      dataSourceName: "kcmo-kb-docs-source",
      inclusionPrefixes: ["kb-documents/kb-data-source/"],
      chunkingStrategy: bedrock.ChunkingStrategy.DEFAULT,
      parsingStrategy: bedrock.ParsingStrategy.bedrockDataAutomation(),
    });

    new bedrock.S3DataSource(this, "AdminResponsesDataSource", {
      bucket: crawlerBucket,
      knowledgeBase: kb,
      dataSourceName: "kcmo-admin-responses-source",
      inclusionPrefixes: ["admin-responses/"],
      chunkingStrategy: bedrock.ChunkingStrategy.DEFAULT,
      parsingStrategy: bedrock.ParsingStrategy.bedrockDataAutomation(),
    });

    this.dataSourceId = kbDocsDataSource.dataSourceId;

    // ==================== Logs Bucket ====================
    // Stores per-interaction logs (email input + agent response) for auditing and KB retraining.
    const logsBucket = new s3.Bucket(this, "LogsBucket", {
      bucketName: `kcmo-chatbot-logs-${this.account}-${this.region}`,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      removalPolicy: RemovalPolicy.RETAIN,
      lifecycleRules: [{ expiration: cdk.Duration.days(365) }],
    });

    // ==================== Response Generator Lambda ====================
    // Trigger : SQS InboundQueue (S3 PUT notifications for raw-emails/)
    // Flow    : fetch email → parse → Strands Agent (KB + S3 tools) → outbound SQS → log to S3
    const responseGeneratorFn = new lambda.Function(this, "ResponseGenerator", {
      functionName: cfg.responseGeneratorFunctionName,
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.X86_64,
      handler: "index.lambda_handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "..", "lambda", "response-generator")),
      layers: [strandsLayer],
      timeout: cdk.Duration.seconds(cfg.responseGeneratorTimeoutSec),
      memorySize: cfg.responseGeneratorMemoryMb,
      logGroup: new logs.LogGroup(this, "ResponseGeneratorLogs", {
        logGroupName: "/kcmo-chatbot/response-generator",
        retention: logs.RetentionDays.THREE_MONTHS,
        removalPolicy: RemovalPolicy.DESTROY,
      }),
      environment: {
        KNOWLEDGE_BASE_ID:   kb.knowledgeBaseId,
        BEDROCK_MODEL_ID:    cfg.bedrockModelId,
        OUTBOUND_QUEUE_URL:  outboundQueue.queueUrl,
        EMAIL_BUCKET_NAME:   emailBucket.bucketName,
        LOGS_BUCKET_NAME:    logsBucket.bucketName,
        ALLOWED_SENDERS:     cfg.allowedSenders ?? "",
      },
    });

    // One email per invocation — predictable Bedrock billing + simpler DLQ retries
    responseGeneratorFn.addEventSource(
      new lambda_event_sources.SqsEventSource(inboundQueue, {
        batchSize: cfg.responseGeneratorBatchSize,
      }),
    );

    // IAM: Bedrock — least-privilege for KB retrieval and model invocation
    responseGeneratorFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["bedrock:Retrieve"],
      resources: [kb.knowledgeBaseArn],
    }));

    responseGeneratorFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      resources: [
        `arn:aws:bedrock:*::foundation-model/${cfg.bedrockModelId}`,
        `arn:aws:bedrock:${this.region}:${this.account}:inference-profile/us.${cfg.bedrockModelId}`,
      ],
    }));

    responseGeneratorFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["bedrock:GetInferenceProfile"],
      resources: [`arn:aws:bedrock:${this.region}:${this.account}:inference-profile/us.${cfg.bedrockModelId}`],
    }));

    // IAM: read raw emails, publish drafts, write logs, read crawler docs
    emailBucket.grantRead(responseGeneratorFn, "raw-emails/*");
    outboundQueue.grantSendMessages(responseGeneratorFn);
    logsBucket.grantWrite(responseGeneratorFn);

    responseGeneratorFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["s3:GetObject"],
      resources: [`${crawlerBucket.bucketArn}/kb-documents/*`],
    }));

    responseGeneratorFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["s3:ListBucket"],
      resources: [crawlerBucket.bucketArn],
      conditions: { StringLike: { "s3:prefix": ["kb-documents/*"] } },
    }));

    // ==================== KB Sync Lambda ====================
    // Triggers Bedrock StartIngestionJob on a schedule to keep the KB fresh.
    const kbSyncFn = new lambda.Function(this, "KbSyncService", {
      functionName: "kcmo-kb-sync-service",
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.X86_64,
      handler: "index.lambda_handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "..", "lambda", "kb-sync-service")),
      timeout: cdk.Duration.minutes(5),
      memorySize: 256,
      logGroup: new logs.LogGroup(this, "KbSyncLogs", {
        logGroupName: "/kcmo-chatbot/kb-sync",
        retention: logs.RetentionDays.THREE_MONTHS,
        removalPolicy: RemovalPolicy.DESTROY,
      }),
      environment: {
        KNOWLEDGE_BASE_ID: kb.knowledgeBaseId,
        DATA_SOURCE_ID:    kbDocsDataSource.dataSourceId,
      },
    });

    kbSyncFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["bedrock:StartIngestionJob"],
      resources: [kb.knowledgeBaseArn],
    }));

    // ==================== EventBridge Sync Rules ====================
    const kbSyncDocumentsSchedule: string = this.node.tryGetContext('kbSyncDocumentsSchedule') ?? 'cron(0 5 ? * SUN *)';
    const kbSyncAdminResponsesSchedule: string = this.node.tryGetContext('kbSyncAdminResponsesSchedule') ?? 'cron(0 6 * * ? *)';

    // Rule 1: Weekly — sync kb-documents/ every Sunday at 05:00 UTC (~2h after crawler)
    new events.Rule(this, "KbSyncWeekly", {
      ruleName: "kcmo-kb-sync-weekly",
      description: "Weekly KB sync — ingests kb-documents/ into Bedrock Knowledge Base after crawler run",
      schedule: events.Schedule.expression(kbSyncDocumentsSchedule),
      targets: [new events_targets.LambdaFunction(kbSyncFn, {
        event: events.RuleTargetInput.fromObject({ syncPrefix: "kb-documents/" }),
      })],
    });

    // Rule 2: Daily — sync admin-responses/ every day at 06:00 UTC
    new events.Rule(this, "KbSyncDaily", {
      ruleName: "kcmo-kb-sync-daily",
      description: "Daily KB sync — ingests admin-responses/ into Bedrock Knowledge Base",
      schedule: events.Schedule.expression(kbSyncAdminResponsesSchedule),
      targets: [new events_targets.LambdaFunction(kbSyncFn, {
        event: events.RuleTargetInput.fromObject({ syncPrefix: "admin-responses/" }),
      })],
    });

    // ==================== Outputs ====================
    new cdk.CfnOutput(this, "KnowledgeBaseId", {
      value: kb.knowledgeBaseId,
      exportName: "KcmoKnowledgeBaseId",
      description: "Bedrock KB ID",
    });

    new cdk.CfnOutput(this, "DataSourceId", {
      value: kbDocsDataSource.dataSourceId,
      exportName: "KcmoDataSourceId",
      description: "Bedrock KB S3 data source ID — import in CrawlerStack KB sync Lambda",
    });

    new cdk.CfnOutput(this, "VectorBucketName", {
      value: vectorBucket.vectorBucketName,
      exportName: "KcmoVectorBucketName",
      description: "Amazon S3 Vectors bucket name",
    });

    new cdk.CfnOutput(this, "LogsBucketName", {
      value: logsBucket.bucketName,
      exportName: "KcmoLogsBucketName",
      description: "S3 bucket for response generator interaction logs",
    });

    new cdk.CfnOutput(this, "ResponseGeneratorFunctionArn", {
      value: responseGeneratorFn.functionArn,
      exportName: "KcmoResponseGeneratorArn",
      description: "Response Generator Lambda ARN",
    });
  }
}
