# Edit the controller values before deploying. Worker identity defaults to this
# computer's name, which prevents copied scripts from registering duplicate IDs.
$env:CONTROLLER_URL = "ws://10.63.8.134:8000/ws/worker"
$env:WORKER_TOKEN = "JCNAKSDNIOXCKNWICM13CMC12"
$env:WORKER_ID = $env:COMPUTERNAME.ToLowerInvariant()
$env:WORKER_NAME = $env:COMPUTERNAME
# VM/VPN networks often cannot resolve browser WebRTC .local candidates.
$env:WORKER_MEDIA_MODE = "jpeg"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Error "未找到虚拟环境 Python：$python。请先在项目目录安装依赖。"
    exit 1
}

Set-Location $projectRoot
& $python -m backend.remote_worker