<#
  LexCrew restore on the NEW PC. Never overwrites an existing project directory.

  .\restore.ps1 -Backup E:\lexcrew_backup -Root D:\Projects\Legal-Rag-ver_4 [-RestoreOllama] [-PythonExe "C:\Python312\python.exe"]

  Order: copy source + data  ->  verify checksums  ->  rewrite absolute paths in .env  ->  rebuild .venv from the lock file
         ->  restore MySQL  ->  Ollama models  ->  run migration\verify_migration.py.
  The restored tree is verified byte-for-byte against the source manifest BEFORE anything else runs.
  Prerequisites on the new PC: Python 3.12 (signed python.org build; uv's own unsigned Pythons are blocked by Smart App Control),
  uv, Git, Ollama, MySQL 8.4 (portable zip is fine) and a created empty MySQL user for the app.
#>
param(
  [Parameter(Mandatory=$true)][string]$Backup,
  [Parameter(Mandatory=$true)][string]$Root,
  [switch]$RestoreOllama,
  [string]$PythonExe = ""
)
$ErrorActionPreference = "Stop"
if ((Test-Path $Root) -and (Get-ChildItem $Root -Force -ErrorAction SilentlyContinue | Select-Object -First 1)) { throw "$Root already exists and is not empty. Refusing to overwrite." }
New-Item -ItemType Directory -Force $Root | Out-Null

Write-Host "1/8 source tree"
robocopy "$Backup\repo" $Root /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy (repo) failed" }
Write-Host "2/8 data (large)"
robocopy "$Backup\data" "$Root\data" /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy (data) failed" }
Write-Host "3/8 git history"
Set-Location $Root
git init -q
git fetch "$Backup\git\lexcrew.bundle" "refs/heads/*:refs/remotes/backup/*" 2>&1 | Out-Null
# Restore history WITHOUT touching the working files: a forced checkout would overwrite the uncommitted work that was just restored.
$sha = git rev-parse --verify -q backup/use-external-e5-index
if ($sha) {
  git symbolic-ref HEAD refs/heads/use-external-e5-index
  git update-ref refs/heads/use-external-e5-index $sha
  git reset -q            # mixed reset: index = branch tip, working tree untouched
}
git fetch "$Backup\git\lexcrew.bundle" "refs/heads/*:refs/heads/*" 2>&1 | Out-Null
Write-Host "   branches restored; uncommitted and untracked files are exactly as they were on the old machine"

Write-Host "4/8 verify checksums against the source manifest"
$py = if ($PythonExe) { $PythonExe } else { "python" }
& $py "$Root\migration\verify_backup.py" --restored $Root --manifest "$Backup\manifest.json"
if ($LASTEXITCODE -ne 0) { throw "Checksum verification failed: do not continue" }

Write-Host "5/8 secrets: decrypt backend\.env from secrets.7z (passphrase prompt) or copy it yourself per SECRETS.md"
$seven = (Get-Command 7z -ErrorAction SilentlyContinue).Source; if (-not $seven) { $seven = "C:\Program Files\7-Zip\7z.exe" }
if ((Test-Path "$Backup\secrets.7z") -and (Test-Path $seven)) {
  $p = Read-Host "Passphrase" -AsSecureString
  & $seven x "-p$([System.Net.NetworkCredential]::new('', $p).Password)" "-o$Root\backend" "$Backup\secrets.7z" -y | Out-Null
}
if (Test-Path "$Root\backend\.env") {
  Write-Host "   rewriting absolute paths in .env to $Root"
  $rootFwd = $Root -replace '\\', '/'
  (Get-Content "$Root\backend\.env") | ForEach-Object {
    $_ -replace 'C:/Projects/Legal-Rag-ver_4', $rootFwd
  } | Set-Content "$Root\backend\.env"
} else { Write-Warning "backend\.env is missing: create it from backend\.env.example before starting the app" }

Write-Host "6/8 Python environment (from backend\uv.lock; never copy a .venv between machines)"
$env:UV_PROJECT_ENVIRONMENT = "$Root\.venv"
$uvArgs = @("sync", "--project", "backend", "--frozen"); if ($PythonExe) { $uvArgs += @("--python", $PythonExe) }
& uv @uvArgs
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }

Write-Host "7/8 MySQL: restore the dump into the new server (password prompted)"
$sql = Get-ChildItem "$Backup\mysql\*.sql" | Select-Object -First 1
if ($sql) {
  $mysql = (Get-Command mysql -ErrorAction SilentlyContinue).Source
  if (-not $mysql) { $mysql = (Get-ChildItem "$env:LOCALAPPDATA\Programs\mysql*\bin\mysql.exe" -ErrorAction SilentlyContinue | Select-Object -First 1).FullName }
  $u = Read-Host "MySQL user"; $sec = Read-Host "MySQL password" -AsSecureString
  $env:MYSQL_PWD = [System.Net.NetworkCredential]::new("", $sec).Password
  try { cmd /c "`"$mysql`" --user=$u < `"$($sql.FullName)`"" } finally { Remove-Item Env:\MYSQL_PWD -ErrorAction SilentlyContinue }
}

Write-Host "8/8 Ollama models"
if ($RestoreOllama -and (Test-Path "$Backup\ollama\models")) {
  robocopy "$Backup\ollama\models" "$env:USERPROFILE\.ollama\models" /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
} elseif (Test-Path "$Backup\ollama_models.txt") {
  Get-Content "$Backup\ollama_models.txt" | Where-Object { $_ } | ForEach-Object { Write-Host "ollama pull $_"; ollama pull $_ }
}
Write-Host "Restore finished. Now run:  $Root\.venv\Scripts\python.exe $Root\migration\verify_migration.py"
