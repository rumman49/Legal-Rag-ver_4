cd C:\Projects\Legal-Rag-ver_4
for ($i=0; $i -lt 8; $i++) {
  & C:\Projects\Legal-Rag-ver_4\.venv\Scripts\python.exe benchmark/answer_bench.py --model qwen2.5:3b --systems baseline,agents --n 10 --tag fast *>> benchmark\results\answer_fast.log
  if (Test-Path benchmark\results\answer_bench_fast.json) { break }
}
