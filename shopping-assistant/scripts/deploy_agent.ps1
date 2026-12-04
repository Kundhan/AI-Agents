# Deploys the agent to Agent Engine (Vertex AI Agent Runtime).
#   Run from the repo root:  .\scripts\deploy_agent.ps1
#
# Why a build folder: `adk deploy agent_engine` uploads every line of the agent
# folder's .env as plain environment variables, which would include API keys.
# So the agent is copied to .deploy\agent WITHOUT .env, and settings come from
# deploy\agent_engine_config.json, where keys are Secret Manager references.
#
# The first deploy creates the agent and saves its ID to deploy\agent_engine_id.txt;
# later deploys update that same agent. The ID file is git-ignored.

$ErrorActionPreference = "Stop"
$Project = $env:GOOGLE_CLOUD_PROJECT
if (-not $Project) { throw "Set GOOGLE_CLOUD_PROJECT to the project to deploy to." }
$Region = "us-central1"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$build = Join-Path $root ".deploy\agent"
if (Test-Path $build) { Remove-Item $build -Recurse -Force }
New-Item -ItemType Directory -Force $build | Out-Null

# Copy the agent package, leaving out local-only files.
robocopy "agent" $build /E /XF ".env" "*.pyc" /XD "__pycache__" ".adk" /NFL /NDL /NJH /NJS /NP | Out-Null
if (Test-Path (Join-Path $build ".env")) { throw "Refusing to deploy: .env was copied into the build folder." }
Copy-Item "deploy\agent_engine_config.json" (Join-Path $build ".agent_engine_config.json")

# Runs as a dedicated account with only what the agent needs: Vertex AI
# (model, Sessions, Memory Bank), the SerpApi secret, logs, metrics, traces.
$ServiceAccount = "agent-runtime@$Project.iam.gserviceaccount.com"

$args = @("deploy", "agent_engine", "--project", $Project, "--region", $Region,
          "--service_account", $ServiceAccount,
          "--display_name", "clothing-deals-assistant",
          "--temp_folder", (Join-Path $root ".deploy\staging"))
$idFile = "deploy\agent_engine_id.txt"
if (Test-Path $idFile) {
    $id = (Get-Content $idFile -Raw).Trim()
    if ($id) { $args += @("--agent_engine_id", $id); Write-Host "Updating existing agent $id" }
}
$args += $build

$log = Join-Path $root ".deploy\deploy.log"
# adk writes warnings to stderr; with "Stop", PowerShell would treat the first
# warning as fatal and abort the deploy midway. Judge success by the exit code.
$ErrorActionPreference = "Continue"
& ".\.venv\Scripts\adk.exe" @args 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log
$exitCode = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($exitCode -ne 0) { throw "adk deploy failed with exit code $exitCode (see $log)" }

# Save the new agent's ID on first deploy.
$created = Select-String -Path $log -Pattern "reasoningEngines/(\d+)" | Select-Object -Last 1
if ($created -and -not (Test-Path $idFile)) {
    $created.Matches[0].Groups[1].Value | Set-Content $idFile -Encoding ascii
    Write-Host "Saved agent ID to $idFile"
}
