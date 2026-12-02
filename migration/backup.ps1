<#
  LexCrew full backup. Non-destructive: nothing on this machine is moved, changed or deleted.
  Run with the app, benchmarks and ablation STOPPED (Chroma and MySQL must be quiet).

  .\migration\backup.ps1 -Dest E:\lexcrew_backup [-IncludeOllama] [-IncludeVenv] [-SkipHash]

  Produces under -Dest:
    repo\              working tree INCLUDING untracked source (everything except .venv, data, __pycache__, .git)
    git\lexcrew.bundle every branch and tag (git history is NOT the whole project: much source is untracked, see PLAN.md)
    git\untracked.txt  list of untracked files at backup time
    data\              entire data directory (Chroma index, chunks, models, staged judgments + approval records, agent state, ...)
    mysql\             mysqldump of the application database (password prompted, never stored)
    ollama\            (optional) copy of the Ollama model store
    secrets.7z         backend\.env encrypted with a passphrase you type (AES-256, headers encrypted); see SECRETS.md
    manifest.json, source_state.json, size_report.txt, BACKUP_OK.txt
  Secrets are NEVER copied in plaintext.
#>
param(
  [Parameter(Mandatory=$true)][string]$Dest,
  [switch]$IncludeOllama,
  [switch]$IncludeVenv,
  [switch]$SkipHash
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $Root
$py = Join-Path $Root ".venv\Scripts\python.exe"

if (Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where-Object { $_.CommandLine -match 'main.py|answer_bench|heldout_bench|ablation_bench|uvicorn' }) {
  throw "A LexCrew server or benchmark is still running. Stop it first (Chroma and MySQL must be quiet)."
}
New-Item -ItemType Directory -Force $Dest, "$Dest\git", "$Dest\mysql" | Out-Null
$free = (Get-PSDrive ($Dest.Substring(0,1))).Free
$need = (Get-ChildItem data -Recurse -File -Force | Measure-Object Length -Sum).Sum
if ($free -lt $need * 1.1) { throw "Not enough free space on $Dest ($([math]::Round($free/1GB)) GB free, $([math]::Round($need/1GB)) GB needed)" }

Write-Host "1/7 git bundle (all branches and tags)"
git bundle create "$Dest\git\lexcrew.bundle" --all
git status --porcelain | Where-Object { $_ -match '^\?\?' } | Set-Content "$Dest\git\untracked.txt"
git stash list | Set-Content "$Dest\git\stashes.txt"
git branch -a | Set-Content "$Dest\git\branches.txt"

Write-Host "2/7 working tree (tracked + untracked source), excluding .venv, data, caches, secrets"
robocopy $Root "$Dest\repo" /E /COPY:DAT /R:2 /W:2 /XD .venv data __pycache__ .git node_modules /XF .env .env.bak* data.7z /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy (repo) failed: $LASTEXITCODE" }

Write-Host "3/7 data directory (large: Chroma, chunks, models; staged judgments and approvals)"
robocopy "$Root\data" "$Dest\data" /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy (data) failed: $LASTEXITCODE" }

Write-Host "4/7 MySQL dump (database name from backend\.env; password prompted)"
$envText = Get-Content "$Root\backend\.env"
function EnvVal($k) { ($envText | Where-Object { $_ -match "^$k=" } | Select-Object -First 1) -replace "^$k=", "" }
$db = EnvVal "MYSQL_DATABASE"; $user = EnvVal "MYSQL_USER"; $hostn = EnvVal "MYSQL_HOST"; $port = EnvVal "MYSQL_PORT"
$mysqldump = (Get-ChildItem "$env:LOCALAPPDATA\Programs\mysql*\bin\mysqldump.exe" -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
if (-not $mysqldump) { $mysqldump = (Get-Command mysqldump -ErrorAction SilentlyContinue).Source }
if (-not $mysqldump) { throw "mysqldump not found" }
$sec = Read-Host "MySQL password for user $user" -AsSecureString
$env:MYSQL_PWD = [System.Net.NetworkCredential]::new("", $sec).Password
try { & $mysqldump --host=$hostn --port=$port --user=$user --single-transaction --routines --triggers --databases $db --result-file="$Dest\mysql\$db.sql" }
finally { Remove-Item Env:\MYSQL_PWD -ErrorAction SilentlyContinue }
if ($LASTEXITCODE -ne 0) { throw "mysqldump failed" }

if ($IncludeOllama) {
  Write-Host "5/7 Ollama model store"
  robocopy "$env:USERPROFILE\.ollama\models" "$Dest\ollama\models" /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "robocopy (ollama) failed: $LASTEXITCODE" }
} else { Write-Host "5/7 Ollama models skipped (re-pull on the new PC with migration\ollama_models.txt)" }
& $py -c "import json;d=json.load(open('migration/source_state.json')) if __import__('os').path.exists('migration/source_state.json') else {};[print(m['name']) for m in d.get('ollama',[]) if isinstance(d.get('ollama'),list)]" | Set-Content "$Dest\ollama_models.txt"

if ($IncludeVenv) { Write-Host "venv copy skipped on purpose: rebuild with 'uv sync --frozen' (a copied venv points at the old Python path)" }

Write-Host "6/7 secrets (encrypted)"
$seven = (Get-Command 7z -ErrorAction SilentlyContinue).Source
if (-not $seven) { $seven = "C:\Program Files\7-Zip\7z.exe" }
if (Test-Path $seven) {
  $p1 = Read-Host "Passphrase for secrets.7z (share it out-of-band, never with the archive)" -AsSecureString
  $pw = [System.Net.NetworkCredential]::new("", $p1).Password
  & $seven a -t7z -mhe=on "-p$pw" "$Dest\secrets.7z" "$Root\backend\.env" | Out-Null
  $pw = $null
} else { Write-Warning "7-Zip not found: secrets NOT archived. Transfer backend\.env by the procedure in SECRETS.md." }

Write-Host "7/7 manifest, source state, size report"
$mArgs = @("migration\build_manifest.py", "--out", "$Dest\manifest.json"); if ($SkipHash) { $mArgs += "--no-hash" }
& $py @mArgs
if (Test-Path migration\source_state.json) { Copy-Item migration\source_state.json "$Dest\source_state.json" }
Get-ChildItem $Dest -Directory | ForEach-Object { "{0,10:N2} GB  {1}" -f ((Get-ChildItem $_.FullName -Recurse -File | Measure-Object Length -Sum).Sum/1GB), $_.Name } | Set-Content "$Dest\size_report.txt"
Get-Content "$Dest\size_report.txt"
"Backup finished $(Get-Date -Format s) from $env:COMPUTERNAME. Verify with: python migration\verify_backup.py $Dest" | Set-Content "$Dest\BACKUP_OK.txt"
Write-Host "Done. The source machine was not modified."
