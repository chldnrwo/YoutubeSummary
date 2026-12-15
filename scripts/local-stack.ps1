<#
 로컬 비교·검증용 신규 스택 실행기 (테스트 DB 사본 전용 — 운영 데이터·원격 서버와 무관)
 사용: powershell -File scripts/local-stack.ps1 start|stop|status|restart|reset-data [-Legacy]
   start       Chroma(8001) → API(8000) → Worker → Vite(5173) 기동 (이미 떠 있으면 건너뜀)
   stop        이 스크립트가 기록한 프로세스만 종료 (data/run/pids)
   reset-data  data/test(원본 사본)에서 data/run 사본을 새로 만듦 (스택이 멈춘 상태에서만)
   -Legacy     레거시 Streamlit 비교 인스턴스(8501, 별도 사본 data/bench_legacy)도 함께 다룸
 실제 Gemini 호출: LLM_MODE=live 이지만 Worker는 --no-scheduler, 자동 호출 없음. 사용자가 분석/RAG/신문을 직접 실행할 때만 발생.
#>
param([Parameter(Position=0)][ValidateSet('start','stop','status','restart','reset-data')][string]$Cmd = 'status', [switch]$Legacy)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Run = Join-Path $Root 'data\run'
$Logs = Join-Path $Run 'logs'
$Pids = Join-Path $Run 'pids'
$Py = Join-Path $Root '.venv\Scripts\python.exe'
New-Item -ItemType Directory -Force $Logs, $Pids | Out-Null

$envVars = @{
  PYTHONUTF8 = '1'; PYTHONPATH = $Root; APP_ENV = 'dev'; LLM_MODE = 'live'; DEV_LOGIN = '1'
  CHROMA_HOST = '127.0.0.1'; CHROMA_PORT = '8001'
  INSIGHT_DB_PATH = (Join-Path $Run 'insights.db'); CHROMA_PATH = (Join-Path $Run 'chroma_db')
  PUBLIC_ORIGIN = 'http://localhost:5173'; ALLOWED_ORIGINS = 'http://localhost:5173,http://127.0.0.1:5173'
}
function Port-Open($p) { [bool](Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) }
function Start-Svc($name, $port, $exe, $argList, $workdir) {
  if ($port -and (Port-Open $port)) { Write-Host "[$name] 이미 실행 중 (포트 $port)"; return }
  foreach ($k in $envVars.Keys) { Set-Item -Path "Env:$k" -Value $envVars[$k] }
  $p = Start-Process -FilePath $exe -ArgumentList $argList -WorkingDirectory $workdir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $Logs "$name.out.log") -RedirectStandardError (Join-Path $Logs "$name.err.log")
  $p.Id | Set-Content (Join-Path $Pids "$name.pid")
  Write-Host "[$name] 시작 pid=$($p.Id)"
}
function Wait-Port($p, $sec = 60) { for ($i = 0; $i -lt $sec * 2; $i++) { if (Port-Open $p) { return $true }; Start-Sleep -Milliseconds 500 }; return $false }
function Stop-Svc($name) {
  $f = Join-Path $Pids "$name.pid"
  if (-not (Test-Path $f)) { return }
  $id = [int](Get-Content $f)
  # 자식 프로세스(uvicorn reload 등) 포함 종료, 기록된 pid만 대상
  & taskkill /PID $id /T /F 2>$null | Out-Null
  Remove-Item $f -Force; Write-Host "[$name] 종료 pid=$id"
}

switch ($Cmd) {
  'reset-data' {
    if (Port-Open 8000 -or (Port-Open 8001)) { throw '스택이 실행 중입니다. 먼저 stop 하세요.' }
    Remove-Item -Recurse -Force (Join-Path $Run 'insights.db*'), (Join-Path $Run 'chroma_db') -ErrorAction SilentlyContinue
    & $Py -c "import sqlite3,shutil; s=sqlite3.connect('file:data/test/insights.db?mode=ro',uri=True); d=sqlite3.connect('data/run/insights.db'); s.backup(d); d.close(); s.close(); shutil.copytree('data/test/chroma_db','data/run/chroma_db')"
    Write-Host 'data/run 을 data/test 사본에서 새로 만들었습니다.'
  }
  'start' {
    Start-Svc 'chroma' 8001 (Join-Path $Root '.venv\Scripts\chroma.exe') "run --path `"$($envVars.CHROMA_PATH)`" --host 127.0.0.1 --port 8001" $Root
    if (-not (Wait-Port 8001)) { throw 'Chroma 기동 실패 (logs 확인)' }
    Start-Svc 'api' 8000 $Py '-m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000' $Root
    if (-not (Wait-Port 8000 180)) { throw 'API 기동 실패 (logs 확인)' }
    $wf = Join-Path $Pids 'worker.pid'
    $wid = if (Test-Path $wf) { [int](Get-Content $wf) } else { 0 }
    if ($wid -gt 0 -and (Get-Process -Id $wid -ErrorAction SilentlyContinue)) { Write-Host '[worker] 이미 실행 중' }
    else { Start-Svc 'worker' $null $Py '-m backend.worker --no-scheduler' $Root }
    Start-Svc 'web' 5173 (Join-Path $Root 'frontend\node_modules\.bin\vite.cmd') '--port 5173 --strictPort' (Join-Path $Root 'frontend')
    if ($Legacy) {
      $b = Join-Path $Root 'data\bench_legacy'
      if (-not (Test-Path (Join-Path $b 'app.py'))) { throw 'data\bench_legacy 가 없습니다. 먼저: python -m backend.bench.legacy_apptest --fresh --repeat 1 (사본 준비)' }
      Copy-Item (Join-Path $PSScriptRoot 'legacy_launch.py') (Join-Path $b 'launch.py') -Force
      Start-Svc 'legacy' 8501 (Join-Path $Root '.venv\Scripts\streamlit.exe') "run launch.py --server.port 8501 --server.headless true --browser.gatherUsageStats false" $b
    }
    Start-Sleep 2; & $PSCommandPath status
  }
  'stop' {
    foreach ($n in 'legacy', 'web', 'worker', 'api', 'chroma') { Stop-Svc $n }
  }
  'restart' { & $PSCommandPath stop; Start-Sleep 2; & $PSCommandPath start @(if ($Legacy) { '-Legacy' }) }
  'status' {
    foreach ($s in @(@('chroma', 8001), @('api', 8000), @('worker', 0), @('web', 5173), @('legacy', 8501))) {
      $n, $port = $s
      $pidf = Join-Path $Pids "$n.pid"; $id = if (Test-Path $pidf) { [int](Get-Content $pidf) } else { 0 }
      $alive = ($id -gt 0) -and (Get-Process -Id $id -ErrorAction SilentlyContinue)
      $listen = if ($port) { Port-Open $port } else { $null }
      Write-Host ("{0,-8} pid={1,-7} 프로세스={2,-5} 포트{3}={4}" -f $n, $id, [bool]$alive, $port, $listen)
    }
    try { Write-Host ('health: ' + (Invoke-RestMethod http://127.0.0.1:8000/api/health | ConvertTo-Json -Compress)) } catch { Write-Host 'health: API 응답 없음' }
  }
}
