# Starts the ADK web UI for the agent with persistent local sessions and memory.
#   Run from the repo root:  .\scripts\dev.ps1
#   Then open http://127.0.0.1:8000
# Sessions and memory are kept in .adk\ (git-ignored), so they survive restarts.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

New-Item -ItemType Directory -Force ".adk" | Out-Null

& ".\.venv\Scripts\adk.exe" web `
    --session_service_uri "sqlite:///.adk/sessions.db" `
    --memory_service_uri "sqlite:///.adk/memory.db" `
    --port 8000 `
    --reload_agents `
    agent
