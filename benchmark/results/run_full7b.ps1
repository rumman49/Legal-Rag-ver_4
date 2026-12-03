cd C:\Projects\Legal-Rag-ver_4
function Busy { [bool](Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where-Object { $_.CommandLine -match 'ablation_bench|retrieval_metrics|model_bench|agent_bench' }) }
while ((Busy) -or ((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1MB -lt 12)) { Start-Sleep 30 }
"clear, starting $(Get-Date)" | Out-File benchmark\results\answer_full7b.log
for ($i=0; $i -lt 12; $i++) {
  & C:\Projects\Legal-Rag-ver_4\.venv\Scripts\python.exe benchmark/answer_bench.py --model qwen2.5:7b --systems baseline,agents --tag full7b *>> benchmark\results\answer_full7b.log
  if (Test-Path benchmark\results\answer_bench_full7b.json) { break }
}
"done $(Get-Date)" | Out-File -Append benchmark\results\answer_full7b.log
