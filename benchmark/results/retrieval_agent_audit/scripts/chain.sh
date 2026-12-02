#!/bin/bash
# runs after the first retrieval pass: extra questions, then the end-to-end set. Sequential so latency numbers are not inflated by self-contention.
cd /c/Projects/Legal-Rag-ver_4/benchmark/results/retrieval_agent_audit
while powershell -c "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | ?{\$_.CommandLine -match 'run_retrieval_http'} | measure | % Count" | grep -qv '^0'; do sleep 5; done
for i in 1 2 3 4 5 6; do
  PYTHONUTF8=1 python scripts/run_retrieval_http.py >> run_retrieval.log 2>&1
  python -c "import json;d=json.load(open('retrieval_http_raw.json',encoding='utf8'));q=json.load(open('retrieval_questions.json',encoding='utf8'))['questions'];import sys;sys.exit(0 if all(d.get(x['id'],{}).get('response') for x in q) else 1)" && break
  sleep 30
done
for i in 1 2 3 4 5 6; do
  PYTHONUTF8=1 python scripts/run_e2e_http.py >> run_e2e.log 2>&1
  python -c "import json;d=json.load(open('e2e_http_raw.json',encoding='utf8'));import sys;sys.exit(0 if len(d)>=7 and all(v.get('agents',{}).get('response') and v.get('baseline',{}).get('response') for v in d.values()) else 1)" && break
  sleep 30
done
echo CHAIN_DONE >> run_e2e.log
