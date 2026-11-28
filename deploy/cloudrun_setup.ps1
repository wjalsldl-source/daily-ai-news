<#
.SYNOPSIS
  一键将「每日资讯」部署到 Google Cloud Run Jobs + Cloud Scheduler
  可直接使用 Google AI Pro 会员每月 $10 USD Google Cloud 额度（实际月消耗约 $1~$3）。

.EXAMPLE
  .\deploy\cloudrun_setup.ps1 -ProjectId "your-gcp-project-id" -Region "asia-east1"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectId,

    [string]$Region = "asia-east1",
    [string]$JobName = "daily-ai-news-job",
    [string]$RepoName = "daily-ai-news"
)

$ErrorActionPreference = "Stop"
$Image = "$Region-docker.pkg.dev/$ProjectId/$RepoName/engine:latest"

Write-Host "==> 1. 启用所需 GCP 服务 (Cloud Run / Cloud Build / Artifact Registry / Scheduler)" -ForegroundColor Cyan
gcloud config set project $ProjectId
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com cloudscheduler.googleapis.com

Write-Host "==> 2. 创建 Artifact Registry 仓库（若已存在将自动跳过）" -ForegroundColor Cyan
gcloud artifacts repositories create $RepoName --repository-format=docker --location=$Region 2>$null

Write-Host "==> 3. 云端构建 Docker 镜像: $Image" -ForegroundColor Cyan
gcloud builds submit --tag $Image .

Write-Host "==> 4. 创建/更新 Cloud Run Job（建议随后在控制台或 --set-env-vars 填入 .env 密钥与 R2 配置）" -ForegroundColor Cyan
gcloud run jobs deploy $JobName `
    --image $Image `
    --region $Region `
    --memory 2Gi `
    --cpu 1 `
    --task-timeout 600s `
    --max-retries 1

Write-Host "==> 5. 创建每日 07:35 (Asia/Shanghai) Cloud Scheduler 定时任务" -ForegroundColor Cyan
Write-Host "请将 <SERVICE_ACCOUNT_EMAIL> 替换为具备 roles/run.invoker 权限的服务账号后执行：" -ForegroundColor Yellow
Write-Host @"
gcloud scheduler jobs create http daily-ai-news-trigger `
  --location $Region `
  --schedule "35 7 * * *" `
  --time-zone "Asia/Shanghai" `
  --uri "https://$Region-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/$ProjectId/jobs/${JobName}:run" `
  --http-method POST `
  --oauth-service-account-email "<SERVICE_ACCOUNT_EMAIL>"
"@
