import * as path from 'path';
import * as os from 'os';
import * as cdk from 'aws-cdk-lib';
import { Construct } from 'constructs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as events from 'aws-cdk-lib/aws-events';
import * as events_targets from 'aws-cdk-lib/aws-events-targets';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { WebCrawlerConstruct } from '../web_crawler_construct';

// Job config shared by CDK and test_crawler.sh — single source of truth.
// eslint-disable-next-line @typescript-eslint/no-require-imports
const crawlerJobsConfig: CrawlerJob[] = require('../crawler-jobs.json');

// Per-job crawler configuration (maps to container env overrides)
interface CrawlerJob {
  jobId: string;          // S3 prefix: kb-documents/{jobId}/
  url: string;            // Seed URL
  useBrowser: 'on' | 'auto' | 'off';
  scopeType: 'path' | 'host' | 'subdomains' | 'all';
  maxPages: number;
  maxDepth?: number;
  pdfScope: 'all' | 'host' | 'path' | 'none';
  docScope: 'all' | 'host' | 'path' | 'none';
  extraSeeds?: string[];  // Additional seed URLs for the same container
}

export interface CrawlerStackProps extends cdk.StackProps {}

export class CrawlerStack extends cdk.Stack {
  public readonly crawlerBucket: s3.IBucket;

  constructor(scope: Construct, id: string, props: CrawlerStackProps) {
    super(scope, id, props);

    // Context values — override via: cdk deploy -c crawlerSchedule="cron(...)"
    const vpcId: string | undefined = this.node.tryGetContext('vpcId');
    const crawlerMaxPages: number = this.node.tryGetContext('crawlerMaxPages') ?? 5000;
    const crawlerSchedule: string = this.node.tryGetContext('crawlerSchedule') ?? 'cron(0 3 ? * SUN *)';

    const crawlerJobs: CrawlerJob[] = crawlerJobsConfig;

    // Shared construct: VPC, ECS cluster, Fargate task def, Docker image, IAM, SG.
    // All 13 jobs reuse the same task def — differentiated by env overrides at runtime.
    const crawler = new WebCrawlerConstruct(this, 'WebCrawler', {
      vpcId,
      crawlerConfig: { maxPages: crawlerMaxPages },
    });

    this.crawlerBucket = crawler.bucket;

    // Least privilege: crawler can only write to kb-documents/
    crawler.bucket.grantPut(crawler.taskRole, 'kb-documents/*');

    // Temporary: test prefix for manual test runs — remove when testing is done
    crawler.bucket.grantPut(crawler.taskRole, 'test-kb-docs/*');

    // --- EventBridge: weekly crawler schedule ---
    // 3 rules because EventBridge caps at 5 targets per rule (13 jobs = 5+5+3)
    const makeRule = (id: string, ruleName: string) => new events.Rule(this, id, {
      ruleName,
      description: 'Weekly KCMO web crawler trigger',
      schedule: events.Schedule.expression(crawlerSchedule),
    });

    const scheduleRules = [
      makeRule('CrawlerSchedule1', 'kcmo-crawler-schedule-1'),
      makeRule('CrawlerSchedule2', 'kcmo-crawler-schedule-2'),
      makeRule('CrawlerSchedule3', 'kcmo-crawler-schedule-3'),
    ];

    // EventBridge needs ecs:RunTask + iam:PassRole to launch Fargate tasks
    const eventBridgeRole = new iam.Role(this, 'CrawlerEventBridgeRole', {
      assumedBy: new iam.ServicePrincipal('events.amazonaws.com'),
      description: 'Allows EventBridge to run crawler ECS tasks',
    });

    eventBridgeRole.addToPolicy(new iam.PolicyStatement({
      actions: ['ecs:RunTask'],
      resources: [crawler.taskDefinition.taskDefinitionArn],
    }));

    eventBridgeRole.addToPolicy(new iam.PolicyStatement({
      actions: ['iam:PassRole'],
      resources: [crawler.taskRole.roleArn, crawler.executionRole.roleArn],
    }));

    // One ECS target per job — env overrides inject per-URL config (no image rebuild)
    const makeTarget = (job: CrawlerJob) => new events_targets.EcsTask({
      cluster: crawler.cluster,
      taskDefinition: crawler.taskDefinition,
      taskCount: 1,
      subnetSelection: { subnetType: ec2.SubnetType.PUBLIC },
      securityGroups: [crawler.securityGroup],
      assignPublicIp: true, // Public subnets without NAT need a public IP
      containerOverrides: [
        {
          containerName: crawler.containerName,
          environment: [
            { name: 'SEED_URL',    value: job.url },
            { name: 'JOB_ID',      value: job.jobId },
            { name: 'USE_BROWSER', value: job.useBrowser },
            { name: 'SCOPE_TYPE',  value: job.scopeType },
            { name: 'MAX_PAGES',   value: String(job.maxPages) },
            { name: 'MAX_DEPTH',   value: String(job.maxDepth ?? 3) },
            { name: 'PDF_SCOPE',   value: job.pdfScope },
            { name: 'DOC_SCOPE',   value: job.docScope },
            { name: 'EXTRA_SEEDS', value: JSON.stringify(job.extraSeeds ?? []) },
            { name: 'S3_PREFIX',   value: 'kb-documents' },
            { name: 'USE_S3',      value: 'true' },
          ],
        },
      ],
    });

    // Distribute jobs across rules: 0-4 → rule1, 5-9 → rule2, 10-12 → rule3
    const CHUNK = 5;
    for (let i = 0; i < crawlerJobs.length; i++) {
      const ruleIndex = Math.floor(i / CHUNK);
      scheduleRules[ruleIndex].addTarget(makeTarget(crawlerJobs[i]));
    }

    // --- Pre-crawl purge Lambda ---
    // Deletes kb-documents/ 15 min before crawl so KB only ingests fresh content.
    // Runs as a separate Lambda (not per-job) to also clean up removed jobs' stale data.
    const lambdaArch = os.arch() === 'arm64'
      ? lambda.Architecture.ARM_64
      : lambda.Architecture.X86_64;

    const purgeFn = new lambda.Function(this, 'KbPurgeService', {
      functionName: 'kcmo-kb-purge-service',
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambdaArch,
      handler: 'index.lambda_handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', 'lambda', 'kb-purge-service')),
      timeout: cdk.Duration.minutes(5),
      memorySize: 256,
      logGroup: new logs.LogGroup(this, 'KbPurgeLogs', {
        logGroupName: '/kcmo-chatbot/kb-purge',
        retention: logs.RetentionDays.THREE_MONTHS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      }),
      environment: {
        BUCKET_NAME: crawler.bucket.bucketName,
        PREFIX: 'kb-documents/',
      },
    });

    // Scoped to kb-documents/ only — admin-responses/ is untouched
    crawler.bucket.grantRead(purgeFn, 'kb-documents/*');
    crawler.bucket.grantDelete(purgeFn, 'kb-documents/*');

    // Fires 15 min before crawler — configurable via cdk.json context
    const kbPurgeSchedule: string = this.node.tryGetContext('kbPurgeSchedule') ?? 'cron(45 2 ? * SUN *)';

    new events.Rule(this, 'KbPurgeSchedule', {
      ruleName: 'kcmo-kb-purge-weekly',
      description: 'Pre-crawl purge — clears kb-documents/ before weekly crawl',
      schedule: events.Schedule.expression(kbPurgeSchedule),
      targets: [new events_targets.LambdaFunction(purgeFn)],
    });

    // --- Outputs ---
    new cdk.CfnOutput(this, 'CrawlerClusterArn', {
      value: crawler.cluster.clusterArn,
      description: 'ECS cluster ARN for manual crawl triggers',
    });

    new cdk.CfnOutput(this, 'CrawlerTaskDefinitionArn', {
      value: crawler.taskDefinition.taskDefinitionArn,
      description: 'Fargate task definition ARN',
    });

    new cdk.CfnOutput(this, 'CrawlerScheduleExpression', {
      value: crawlerSchedule,
      description: 'EventBridge cron for the crawler',
    });

    new cdk.CfnOutput(this, 'CrawlerJobCount', {
      value: String(crawlerJobs.length),
      description: 'Number of ECS tasks per scheduled run',
    });

    new cdk.CfnOutput(this, 'CrawlerBucketName', {
      value: crawler.bucket.bucketName,
      exportName: 'KcmoCrawlerBucketName',
      description: 'S3 bucket for crawled documents — imported by KB stack',
    });

    new cdk.CfnOutput(this, 'CrawlerBucketArn', {
      value: crawler.bucket.bucketArn,
      exportName: 'KcmoCrawlerBucketArn',
      description: 'S3 bucket ARN — imported by KB stack',
    });

    new cdk.CfnOutput(this, 'CrawlerVpcId', {
      value: crawler.vpc.vpcId,
      description: 'VPC ID used by crawler ECS tasks',
    });
  }
}
