"""Measures the REAL token size of the baseline answer prompt (system prompt + 4 sources) with Ollama's own tokenizer
(prompt_eval_count, num_predict=1 so no answer is generated), at num_ctx 16384 (true size) and at the production num_ctx 4096.
Uses real indexed provisions (mini store, no corpus load). usage: prompt_budget.py <json_out>"""
import json, sys, logging, urllib.request
sys.path.insert(0, r"C:/Projects/Legal-Rag-ver_4/backend"); logging.disable(logging.CRITICAL)
from langchain_core.documents import Document
from langchain_core.prompts import ChatPromptTemplate
from app.rag.corpus_store import CorpusStore, _normalize
from app.rag.rag_pipeline import build_dynamic_system_prompt, format_context
P = r"C:/Projects/Legal-Rag-ver_4/data/build_full/chunks/215006d42b58/chunks.jsonl"
WANT = {"96806875faa6", "ba721079fbaa", "5a47d6c8cf39", "f746ce46fd79", "3337bae62cf3"}
store = CorpusStore()
for line in open(P, encoding="utf8"):
    if any(('"doc_id": "%s"' % d) in line for d in WANT):
        r = json.loads(line)
        if r["doc_id"] in WANT:
            store._add(Document(page_content=r["text"], metadata=_normalize(r)), r["chunk_id"])
g = lambda n, s: store.find_provisions(act_needle=n, section_no=s, limit=1)[0]
SETS = {
 "exceptions_BNS101_+3": ("What are the exceptions under which culpable homicide is not murder in the BNS?", [g("bharatiya nyaya sanhita", "101"), g("bharatiya nyaya sanhita", "105"), g("bharatiya nyaya sanhita", "110"), g("bharatiya nyaya sanhita", "103")]),
 "RTI8_+3": ("What exemptions from disclosure does section 8 of the Right to Information Act provide?", [g("right to information act", "8"), g("right to information act", "6"), g("right to information act", "7"), g("right to information act", "9")]),
 "NI138_alone": ("What is the proviso to section 138 of the Negotiable Instruments Act?", [g("negotiable instruments act", "138")]),
 "BNSS35_+3": ("When can the police arrest without a warrant under BNSS?", [g("bharatiya nagarik suraksha", "35"), g("bharatiya nagarik suraksha", "170"), g("bharatiya nagarik suraksha", "55"), g("bharatiya nagarik suraksha", "47")]),
}


def count(system, user, num_ctx):
    body = {"model": "qwen2.5:3b", "stream": False, "keep_alive": "30m", "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"num_predict": 1, "num_ctx": num_ctx, "temperature": 0}}
    req = urllib.request.Request("http://localhost:11434/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=300)).get("prompt_eval_count")


res = {}
for name, (q, docs) in SETS.items():
    ctx = format_context(docs)
    sysmsg = build_dynamic_system_prompt(q, docs, "detailed").replace("{{", "{").replace("}}", "}").replace("{context}", ctx)
    res[name] = {"system_chars_without_context": len(sysmsg) - len(ctx), "context_chars": len(ctx), "full_prompt_chars": len(sysmsg),
                 "prompt_tokens_true": count(sysmsg, q, 16384), "prompt_tokens_at_num_ctx_4096": count(sysmsg, q, 4096),
                 "num_predict_cap": 450, "num_ctx": 4096}
    r = res[name]; r["tokens_left_for_answer_if_true_size"] = 4096 - r["prompt_tokens_true"]
    print(name, r, flush=True)
json.dump(res, open(sys.argv[1], "w"), indent=1)
