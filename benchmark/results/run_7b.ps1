cd C:\Projects\Legal-Rag-ver_4
while ((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1MB -lt 13) { Start-Sleep 30 }
"memory free, starting $(Get-Date)" | Out-File benchmark\results\answer_7b.log
for ($i=0; $i -lt 8; $i++) {
  & C:\Projects\Legal-Rag-ver_4\.venv\Scripts\python.exe benchmark/answer_bench.py --model qwen2.5:7b --systems baseline,agents --n 10 --tag fast7b *>> benchmark\results\answer_7b.log
  if (Test-Path benchmark\results\answer_bench_fast7b.json) { break }
}
