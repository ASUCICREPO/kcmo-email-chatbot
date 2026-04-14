// SPDX-License-Identifier: MIT
import * as path from 'path';
import * as os from 'os';
import * as cdk from 'aws-cdk-lib';
import { RemovalPolicy, Duration } from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3n from 'aws-cdk-lib/aws-s3-notifications';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as lambda_event_sources from 'aws-cdk-lib/aws-lambda-event-sources';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as ses from 'aws-cdk-lib/aws-ses';
import * as ses_actions from 'aws-cdk-lib/aws-ses-actions';

// ---------------------------------------------------------------
// Configuration interface — values are resolved in bin/backend.ts
// from .env and passed in via props.
// ---------------------------------------------------------------
export interface EmailConfig {
  inboundEmailAddress: string;
  outboundEmailAddress: string;
  staffReviewEmail: string;
  allowedSenders: string[];

  inboundQueueName: string;
  inboundDlqName: string;
  outboundQueueName: string;
  outboundDlqName: string;
  queueVisibilityTimeoutSec: number;
  queueRetentionDays: number;
  dlqRetentionDays: number;
  dlqMaxReceiveCount: number;
  emailDispatchFunctionName: string;
  emailDispatchTimeoutSec: number;
  emailDispatchMemoryMb: number;
  emailDispatchBatchSize: number;
  emailDispatchLogGroup: string;
  logRetentionDays: string;
  sesRuleSetName: string;
  rawEmailPrefix: string;
  adminResponsePrefix: string;
}

interface EmailIngestionOutboundStackProps extends cdk.StackProps {
  emailConfig: EmailConfig;
  chatbotBucket: s3.IBucket;
}


// ================================================================
// Email Ingestion & Outbound Stack
// Owns: S3 bucket (testing) or uses shared bucket (production),
//       SQS queues, inbound processor Lambda, outbound dispatch Lambda
// ================================================================
export class EmailIngestionOutboundStack extends cdk.Stack {
  public readonly emailBucket: s3.Bucket;
  public readonly chatbotBucket: s3.IBucket;
  public readonly inboundQueue: sqs.Queue;
  public readonly outboundQueue: sqs.Queue;
  public readonly outboundFn: lambda.Function;

  constructor(scope: Construct, id: string, props: EmailIngestionOutboundStackProps) {
    super(scope, id, props);

    const cfg = props.emailConfig;

    // Lambda architecture detection
    const hostArch = os.arch();
    const lambdaArch = hostArch === 'arm64'
      ? lambda.Architecture.ARM_64
      : lambda.Architecture.X86_64;

    // ================================================================
    // S3 — Email storage (two buckets)
    // ================================================================
    // Own bucket for raw inbound emails
    this.emailBucket = new s3.Bucket(this, 'EmailBucket', {
      bucketName: `email-storage-${this.account}`,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    // Shared crawler bucket for admin-responses (staff-approved replies)
    this.chatbotBucket = props.chatbotBucket;


    this.chatbotBucket.addToResourcePolicy(new iam.PolicyStatement({
      effect: iam.Effect.ALLOW,
      principals: [new iam.ServicePrincipal('ses.amazonaws.com')],
      actions: ['s3:PutObject'],
      resources: [this.chatbotBucket.arnForObjects('admin-responses/*')],
      conditions: {
        StringEquals: { 'aws:SourceAccount': this.account },
      },
    }));

    // ================================================================
    // SQS — Inbound queue with DLQ
    // ================================================================
    const inboundDlq = new sqs.Queue(this, 'InboundDLQ', {
      queueName: cfg.inboundDlqName,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      retentionPeriod: Duration.days(cfg.dlqRetentionDays),
    });

    this.inboundQueue = new sqs.Queue(this, 'InboundQueue', {
      queueName: cfg.inboundQueueName,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      visibilityTimeout: Duration.seconds(cfg.queueVisibilityTimeoutSec),
      retentionPeriod: Duration.days(cfg.queueRetentionDays),
      deadLetterQueue: { queue: inboundDlq, maxReceiveCount: cfg.dlqMaxReceiveCount },
    });

    // S3 notification → SQS when email arrives
    this.emailBucket.addEventNotification(
      s3.EventType.OBJECT_CREATED,
      new s3n.SqsDestination(this.inboundQueue),
      { prefix: cfg.rawEmailPrefix },
    );

    // ================================================================
    // SQS — Outbound queue with DLQ
    // ================================================================
    const outboundDlq = new sqs.Queue(this, 'OutboundDLQ', {
      queueName: cfg.outboundDlqName,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      retentionPeriod: Duration.days(cfg.dlqRetentionDays),
    });

    this.outboundQueue = new sqs.Queue(this, 'OutboundQueue', {
      queueName: cfg.outboundQueueName,
      encryption: sqs.QueueEncryption.SQS_MANAGED,
      visibilityTimeout: Duration.seconds(cfg.queueVisibilityTimeoutSec),
      retentionPeriod: Duration.days(cfg.queueRetentionDays),
      deadLetterQueue: { queue: outboundDlq, maxReceiveCount: cfg.dlqMaxReceiveCount },
    });

    // ================================================================

    // ================================================================
    // Lambda — Outbound Email Dispatch
    // ================================================================

    const outboundLogGroup = new logs.LogGroup(this, 'OutboundProcessorLogs', {
      logGroupName: cfg.emailDispatchLogGroup,
      retention: parseInt(cfg.logRetentionDays, 10) as logs.RetentionDays,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    this.outboundFn = new lambda.Function(this, 'OutboundProcessor', {
      functionName: cfg.emailDispatchFunctionName,
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambdaArch,
      handler: 'index.lambda_handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', 'lambda', 'email-dispatch-service')),
      timeout: Duration.seconds(cfg.emailDispatchTimeoutSec),
      memorySize: cfg.emailDispatchMemoryMb,
      logGroup: outboundLogGroup,
      environment: {
        OUTBOUND_EMAIL_ADDRESS: cfg.outboundEmailAddress,
        STAFF_REVIEW_EMAIL: cfg.staffReviewEmail,
      },
    });

    this.outboundFn.addEventSource(
      new lambda_event_sources.SqsEventSource(this.outboundQueue, { batchSize: cfg.emailDispatchBatchSize }),
    );


    // IAM: SES send permission scoped to outbound + staff review identities
    // SES resolves email address identities up to the domain level, so we
    // must include both the email address and the domain identity ARNs.
    const outboundDomain = cfg.outboundEmailAddress.split('@')[1];
    this.outboundFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ['ses:SendEmail'],
      resources: [
        `arn:aws:ses:${this.region}:${this.account}:identity/${cfg.outboundEmailAddress}`,
        `arn:aws:ses:${this.region}:${this.account}:identity/${outboundDomain}`,
        `arn:aws:ses:${this.region}:${this.account}:identity/${cfg.staffReviewEmail}`,
      ],
    }));

    // ================================================================
    // SES — Receipt Rules
    // ================================================================
    const ruleSet = new ses.ReceiptRuleSet(this, 'ChatbotRuleSet', {
      receiptRuleSetName: cfg.sesRuleSetName,
    });
    
    ruleSet.addRule('InboundInquiryRule', {
      recipients: [cfg.inboundEmailAddress],
      actions: [
        new ses_actions.S3({ bucket: this.emailBucket, objectKeyPrefix: cfg.rawEmailPrefix }),
      ],
      scanEnabled: true,
    });
    
    ruleSet.addRule('KbResponseRule', {
      recipients: [cfg.outboundEmailAddress],
      actions: [
        new ses_actions.S3({ bucket: this.chatbotBucket, objectKeyPrefix: cfg.adminResponsePrefix }),
      ],
      scanEnabled: true,
    });
  }
}
