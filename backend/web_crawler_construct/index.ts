import * as path from "path";
import { Duration, RemovalPolicy } from "aws-cdk-lib";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as ecr_assets from "aws-cdk-lib/aws-ecr-assets";
import * as logs from "aws-cdk-lib/aws-logs";
import { Construct } from "constructs";

/**
 * Configuration options for the web crawler behavior.
 */
export interface CrawlerConfig {
  /**
   * Maximum depth of links to follow from the start URL.
   * @default 3
   */
  maxDepth?: number;

  /**
   * Maximum number of pages to crawl.
   * @default 500
   */
  maxPages?: number;

  /**
   * Maximum number of concurrent requests.
   * @default 10
   */
  maxConcurrent?: number;

  /**
   * Scope type for crawling. Controls which links are followed.
   * - `"all"` - Follow all links (no restrictions)
   * - `"domain"` - Only follow links on the same domain
   * - `"subdomain"` - Only follow links on the same subdomain
   * - `"path"` - Only follow links under the same path
   * @default "all"
   */
  scopeType?: string;
}

/**
 * Props for the WebCrawlerConstruct.
 */
export interface WebCrawlerConstructProps {
  /**
   * ARN of an existing S3 bucket to use for storing crawled data.
   * If not provided, a new bucket is created with versioning, encryption,
   * and lifecycle rules for the `jobs/` prefix.
   * @default - A new S3 bucket is created
   */
  s3BucketArn?: string;

  /**
   * ID of an existing VPC to use for ECS tasks.
   * If not provided, a new VPC is created with 2 AZs and public subnets only.
   * @remarks When using an existing VPC, ensure it has public subnets with
   * internet access for the crawler to reach external URLs.
   * @default - A new VPC is created
   */
  vpcId?: string;

  /**
   * Crawler configuration overrides for depth, pages, concurrency, and scope.
   * @default - Uses default values: maxDepth=3, maxPages=500, maxConcurrent=10, scopeType="all"
   */
  crawlerConfig?: CrawlerConfig;
}

/**
 * A reusable AWS CDK L2 construct that creates a complete web crawler infrastructure
 * on ECS Fargate, including S3 storage, VPC networking, IAM roles, and CloudWatch logging.
 *
 * @remarks
 * This construct can either create new S3 buckets and VPCs, or use existing ones
 * by providing their ARN/ID. The crawler is triggered by running the ECS task
 * with a `START_URL` environment variable override.
 *
 * @example
 * // Create with all new resources (defaults)
 * const crawler = new WebCrawlerConstruct(this, "Crawler");
 *
 * @example
 * // Use existing S3 bucket and VPC
 * const crawler = new WebCrawlerConstruct(this, "Crawler", {
 *   s3BucketArn: "arn:aws:s3:::my-existing-bucket",
 *   vpcId: "vpc-12345678",
 *   crawlerConfig: {
 *     scopeType: "domain",
 *     maxDepth: 5,
 *     maxPages: 1000,
 *   },
 * });
 *
 * @example
 * // Trigger the crawler via ECS RunTask with EventBridge
 * new targets.EcsTask({
 *   cluster: crawler.cluster,
 *   taskDefinition: crawler.taskDefinition,
 *   containerOverrides: [{
 *     containerName: crawler.containerName,
 *     environment: [{ name: "START_URL", value: "https://example.com" }],
 *   }],
 * });
 */
export class WebCrawlerConstruct extends Construct {
  /** The S3 bucket used for storing crawled data (created or imported). */
  public readonly bucket: s3.IBucket;

  /** The VPC where ECS tasks run (created or imported). */
  public readonly vpc: ec2.IVpc;

  /** The ECS cluster for running crawler tasks. */
  public readonly cluster: ecs.ICluster;

  /** The Fargate task definition for the crawler container. */
  public readonly taskDefinition: ecs.FargateTaskDefinition;

  /** Security group attached to the ECS tasks (allows all outbound). */
  public readonly securityGroup: ec2.ISecurityGroup;

  /** CloudWatch log group for crawler logs. */
  public readonly logGroup: logs.ILogGroup;

  /** IAM role assumed by the running task (has S3 read/write on jobs/*). */
  public readonly taskRole: iam.IRole;

  /** IAM role used by ECS to pull images and write logs. */
  public readonly executionRole: iam.IRole;

  /** Name of the container (needed for environment overrides when triggering). */
  public readonly containerName: string;

  constructor(scope: Construct, id: string, props?: WebCrawlerConstructProps) {
    super(scope, id);

    // ==========================================
    // S3 Bucket for Crawled Data
    // ==========================================

    if (props?.s3BucketArn) {
      this.bucket = s3.Bucket.fromBucketArn(
        this,
        "ImportedBucket",
        props.s3BucketArn
      );
    } else {
      this.bucket = new s3.Bucket(this, "CrawlerDataBucket", {
        versioned: true,
        encryption: s3.BucketEncryption.S3_MANAGED,
        blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
        removalPolicy: RemovalPolicy.RETAIN,
        lifecycleRules: [
          {
            id: "TransitionOldJobs",
            prefix: "jobs/",
            transitions: [
              {
                storageClass: s3.StorageClass.INTELLIGENT_TIERING,
                transitionAfter: Duration.days(30),
              },
            ],
          },
        ],
      });
    }

    // ==========================================
    // VPC for ECS Tasks
    // ==========================================

    if (props?.vpcId) {
      this.vpc = ec2.Vpc.fromLookup(this, "ImportedVpc", {
        vpcId: props.vpcId,
      });
    } else {
      this.vpc = new ec2.Vpc(this, "CrawlerVPC", {
        maxAzs: 2,
        natGateways: 0,
        subnetConfiguration: [
          {
            name: "Public",
            subnetType: ec2.SubnetType.PUBLIC,
            cidrMask: 24,
          },
        ],
      });
    }

    // ==========================================
    // ECS Cluster
    // ==========================================

    this.cluster = new ecs.Cluster(this, "CrawlerCluster", {
      vpc: this.vpc,
      clusterName: `web-crawler-cluster-${id}`,
      containerInsightsV2: ecs.ContainerInsights.ENHANCED,
    });

    // ==========================================
    // CloudWatch Log Group
    // ==========================================

    this.logGroup = new logs.LogGroup(this, "CrawlerLogGroup", {
      logGroupName: `/ecs/web-crawler-${id}`,
      retention: logs.RetentionDays.TWO_WEEKS,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    // ==========================================
    // IAM Role for ECS Task
    // ==========================================

    this.taskRole = new iam.Role(this, "CrawlerTaskRole", {
      assumedBy: new iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
      description:
        "Role for web crawler ECS task - S3 read/write on jobs prefix",
    });

    this.bucket.grantReadWrite(this.taskRole, "jobs/*");

    // ==========================================
    // ECS Task Execution Role
    // ==========================================

    this.executionRole = new iam.Role(this, "CrawlerExecutionRole", {
      assumedBy: new iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "service-role/AmazonECSTaskExecutionRolePolicy"
        ),
      ],
    });

    // ==========================================
    // Docker Image from Local Dockerfile
    // ==========================================

    const parentDir = path.resolve(__dirname, "..", "..");

    const dockerImage = new ecr_assets.DockerImageAsset(
      this,
      "CrawlerImage",
      {
        directory: parentDir,
        file: "Dockerfile",
        // ADR: Force linux/amd64 platform | Rationale: Fargate default is x86_64;
        //      building on Apple Silicon (ARM64) without this produces an exec format
        //      error at runtime. Alternative: use ARM64 Fargate (requires changing
        //      task def runtimePlatform — more complex, deferred to prod hardening)
        platform: ecr_assets.Platform.LINUX_AMD64,
        exclude: [
          "backend/node_modules",
          "backend/cdk.out",
          "cdk_deployment",
          "test_configs",
          "output",
          "venv",
          "venv311",
          ".venv",
          ".git",
          "__pycache__",
          "**/__pycache__",
          "*.md",
          ".DS_Store",
          "**/*.pyc",
          "**/*.js.map",
          "**/*.d.ts",
        ],
      }
    );

    // ==========================================
    // ECS Task Definition — 2 vCPU / 4 GB
    // ==========================================

    this.taskDefinition = new ecs.FargateTaskDefinition(
      this,
      "CrawlerTaskDef",
      {
        // ADR: 4 vCPU / 8 GB | Rationale: browser-based crawling (Playwright) is
        //      memory-intensive; 2 vCPU / 4 GB caused slow crawls on JS-heavy sites.
        //      Alternative: 2 vCPU / 4 GB (rejected — insufficient for concurrent browser tabs)
        memoryLimitMiB: 8192,
        cpu: 4096,
        taskRole: this.taskRole,
        executionRole: this.executionRole,
      }
    );

    const crawlerConfig = props?.crawlerConfig ?? {};

    const container = this.taskDefinition.addContainer("CrawlerContainer", {
      image: ecs.ContainerImage.fromDockerImageAsset(dockerImage),
      logging: ecs.LogDrivers.awsLogs({
        streamPrefix: "crawler",
        logGroup: this.logGroup,
      }),
      environment: {
        USE_S3: "true",
        S3_BUCKET: this.bucket.bucketName,
        SCOPE_TYPE: crawlerConfig.scopeType ?? "all",
        MAX_DEPTH: String(crawlerConfig.maxDepth ?? 3),
        MAX_PAGES: String(crawlerConfig.maxPages ?? 500),
        MAX_CONCURRENT: String(crawlerConfig.maxConcurrent ?? 10),
      },
      stopTimeout: Duration.seconds(120),
    });

    this.containerName = container.containerName;

    // ==========================================
    // Security Group
    // ==========================================

    this.securityGroup = new ec2.SecurityGroup(this, "CrawlerSG", {
      vpc: this.vpc,
      allowAllOutbound: true,
    });
  }
}
