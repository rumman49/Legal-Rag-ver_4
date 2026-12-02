"""Agentic retrieval: an LLM picks retrieval tools, reads compact results, and decides when it has enough.

Flow
1. Fast path (no LLM planning): a provision cited together with its act ("section 8 Aadhaar Act",
   "BNS 103") and nothing else to research goes straight to exact lookup.
2. Agent loop (at most MAX_ROUNDS tool rounds): the planner LLM sees the question plus the filters parsed
   from it, calls tools, and sees short summaries of what came back ([D3] heading | type | state | year |
   snippet). It can refine: follow a cross-reference, switch to judgments, narrow by state, map IPC->BNS.
3. Answering is NOT done by the planner. Everything collected is deduplicated by provision, reranked
   against the question, and passed to run_legal_rag_chain, so the grounding rules, the "no context ->
   decline" gate, language handling and citation format are the same as /api/ask.
4. If the provider cannot do tool calling (or fails), it falls back to the normal hybrid retriever.

The returned `trace` lists every tool call with its arguments and hit count, for debugging and UI display.
"""
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool

from app.rag.corpus_store import get_corpus_store
from app.rag.hybrid_retriever import LegalHybridRetriever, dedupe_provisions, provision_key, query_exact_provisions
from app.rag.legal_refs import extract_references
from app.rag.query_filters import DELEGATED_TYPES, STATUTE_TYPES, QueryFilters, describe, merge, parse_filters
from app.rag.reranker import get_shared_reranker
from app.rag import strategies

logger = logging.getLogger(__name__)

MAX_ROUNDS = 4
MAX_CONTEXT_DOCS = 6
SNIPPET_CHARS = 380
RESEARCH_WORDS = re.compile(
    r"\b(?:judg|case|precedent|held|compare|difference|versus|vs\.?|notification|circular|rules?\s+under|"
    r"amend|punish|procedure|how|why|when|which|state|applicab|explain|interpret)", re.I)

PLANNER_PROMPT = """You are the retrieval planner for an Indian legal research assistant.
Your job is ONLY to gather the right source material with the tools. Another step writes the answer.

The corpus holds: central and state Acts, the Constitution, Rules, Regulations, Ordinances, Notifications,
Circulars, Orders (India Code), and court judgments. Every item has metadata: document_type, jurisdiction
(a state or "Central"), year, status (in_force/repealed), and for judgments court, court_level, decision date.

How to choose tools:
- Provision cited with its act ("s. 8 Aadhaar Act", "Article 21", "Rule 3 of X Rules") -> lookup_provision.
- "What does the law say about ..." -> search_statutes (set jurisdiction when a state is named or implied;
  central laws are always included automatically).
- Case law, "what did the court hold", interpretation, landmark cases -> search_judgments.
- Notifications / circulars / rules / orders issued under an act -> search_delegated with parent_act.
- "What is the X Act about", "when was X enacted", "who administers X" -> get_document_overview.
- Old criminal law <-> new (IPC<->BNS, CrPC<->BNSS, IEA<->BSA) -> map_old_new_section, then lookup_provision.
- A retrieved provision refers to another section that is needed ("subject to section 33B") ->
  lookup_provision for that section of the same act.
- A retrieved result [D#] refers to other sections you need -> follow_references(D#).
- Broad question that spans statute and case law -> search_statutes AND search_judgments.
- Several distinct issues or a comparison -> decompose_and_search (sub-questions may already be listed below).
- Vague, lay-language question ("can my landlord throw me out") -> multi_query_search, or hyde_search when
  the first search returns little. hyde_search(target='judgment') for "how have courts treated X".

Rules:
- Use the filters already parsed from the question unless they are clearly wrong.
- Prefer 1-3 well-aimed calls. Do not repeat a call with the same arguments.
- Results show [D#] ids. When you have enough material, or nothing more can be found, reply with one
  line: DONE: <which D# ids matter most>. Never answer the legal question yourself."""


def _summary(doc_id: str, d: Document) -> str:
    m = d.metadata
    bits = [m.get("heading_context") or m.get("hierarchy_path") or m.get("act_name") or "?"]
    meta = [m.get("document_type"), m.get("jurisdiction"),
            m.get("decision_date") or m.get("issued_date") or m.get("act_year"), m.get("court"),
            m.get("status") if m.get("status") not in (None, "in_force", "decided") else None]
    meta = " | ".join(str(x) for x in meta if x)
    text = re.sub(r"\s+", " ", d.page_content)[:SNIPPET_CHARS]
    return f"[{doc_id}] {bits[0]}" + (f" ({meta})" if meta else "") + f"\n    {text}"


class AgentSession:
    """Holds one question's tool state: collected documents and the trace."""

    def __init__(self, query: str, retriever: LegalHybridRetriever, provider: Optional[str] = None,
                 model_name: Optional[str] = None):
        self.query = query
        self.retriever = retriever
        self.provider = provider
        self.model_name = model_name
        self.base_filters: QueryFilters = parse_filters(query)
        self.docs: Dict[str, Document] = {}     # D# -> doc
        self.keys: Dict[str, str] = {}          # provision key -> D#
        self.trace: List[Dict[str, Any]] = []
        self.seen_calls: set = set()

    # ---- bookkeeping ---------------------------------------------------------------------------

    def _add(self, docs: List[Document]) -> List[str]:
        ids = []
        for d in docs:
            k = provision_key(d.metadata) or d.page_content[:80]
            if k in self.keys:
                ids.append(self.keys[k])
                continue
            did = f"D{len(self.docs) + 1}"
            self.docs[did] = d
            self.keys[k] = did
            ids.append(did)
        return ids

    def _run(self, tool: str, args: Dict, fn) -> str:
        sig = json.dumps([tool, args], sort_keys=True, default=str)
        if sig in self.seen_calls:
            return "Already called with these arguments; use the earlier results or try something different."
        self.seen_calls.add(sig)
        t0 = time.time()
        try:
            docs = fn() or []
        except Exception as e:
            logger.warning(f"[AGENT] tool {tool} failed: {e}")
            self.trace.append({"tool": tool, "args": args, "error": str(e)})
            return f"Tool error: {e}"
        ids = self._add(docs)
        self.trace.append({"tool": tool, "args": args, "hits": len(docs), "ids": ids,
                           "ms": int((time.time() - t0) * 1000)})
        if not docs:
            return "No results. Consider a broader query, different filters, or another tool."
        return "\n".join(_summary(i, self.docs[i]) for i in ids)

    def _filters(self, **overrides) -> QueryFilters:
        return merge(self.base_filters, **overrides)

    # ---- tools ---------------------------------------------------------------------------------

    def lookup_provision(self, act: str, number: str, kind: str = "section") -> str:
        """Exact lookup of one provision. act: words from the act/rules title (e.g. 'Aadhaar', 'Bharatiya
        Nyaya Sanhita', 'Constitution'); number: '8', '33B', '21A'; kind: section | article | rule | regulation."""
        kind = (kind or "section").lower().rstrip("s")
        field = {"section": "section_no", "article": "article_no", "rule": "rule_no",
                 "regulation": "regulation_no"}.get(kind, "section_no")

        def fn():
            needle = act.lower().strip()
            for alias in extract_references(f"{kind} {number} {act}"):   # resolves BNS/IPC/CrPC aliases
                if alias.get("act_needle"):
                    needle = alias["act_needle"]
                    break
            num = str(number).upper()
            found = query_exact_provisions(act_needle=needle, limit=4, **{field: num})
            if not found and kind == "article":
                found = query_exact_provisions(act_needle="constitution", limit=4, article_no=num)
            if not found:
                found = _fuzzy_provision(needle, num, field)
            return found
        return self._run("lookup_provision", {"act": act, "number": number, "kind": kind}, fn)

    def search_statutes(self, query: str, jurisdiction: Optional[str] = None, document_type: Optional[str] = None,
                        year_from: Optional[int] = None, year_to: Optional[int] = None,
                        include_repealed: bool = False) -> str:
        """Hybrid (semantic + keyword) search over Acts, Constitution, Rules, Regulations, Ordinances,
        Notifications and Circulars. jurisdiction: a state name or 'Central'; document_type: act | rule |
        regulation | notification | circular | ordinance | constitution."""
        types = {document_type} if document_type else (self.base_filters.document_types - {"judgment"})
        f = self._filters(jurisdictions=jurisdiction, year_from=year_from, year_to=year_to)
        f.document_types = types
        f.strict_types = bool(document_type)
        f.statute_only = True
        f.court_levels = set()
        f.include_repealed = include_repealed or f.include_repealed
        return self._run("search_statutes", {"query": query, **{k: v for k, v in describe_args(f).items()}},
                         lambda: self.retriever.retrieve(query, top_k=5, filters=f))

    def search_judgments(self, query: str, court_level: Optional[str] = None, jurisdiction: Optional[str] = None,
                         year_from: Optional[int] = None, year_to: Optional[int] = None) -> str:
        """Search court judgments. court_level: supreme_court | high_court | tribunal | lower_court;
        jurisdiction: state of a High Court; years filter the decision date."""
        f = self._filters(court_levels=court_level, jurisdictions=jurisdiction, year_from=year_from, year_to=year_to)
        f.document_types = {"judgment"}
        f.strict_types = True
        f.include_repealed = True        # old judgments stay good law unless overruled
        return self._run("search_judgments", {"query": query, **describe_args(f)},
                         lambda: self.retriever.retrieve(query, top_k=5, filters=f))

    def search_delegated(self, query: str, parent_act: Optional[str] = None, document_type: Optional[str] = None,
                         jurisdiction: Optional[str] = None) -> str:
        """Search rules, regulations, notifications, circulars and orders, optionally only those issued under
        a parent act (words from its title, e.g. 'Central Excise Act'). document_type narrows the kind."""
        types = {document_type} if document_type else set(DELEGATED_TYPES)
        f = self._filters(jurisdictions=jurisdiction, act_needle=parent_act)
        f.document_types = types
        f.strict_types = True
        f.statute_only = True
        f.court_levels = set()
        return self._run("search_delegated", {"query": query, **describe_args(f)},
                         lambda: self.retriever.retrieve(f"{query} {parent_act or ''}".strip(), top_k=5, filters=f))

    def get_document_overview(self, title: str, jurisdiction: Optional[str] = None) -> str:
        """Overview card of an act, rule set, notification or judgment: type, jurisdiction, year, act number,
        status, long title, amending acts, contents outline (or court, bench, outcome for judgments)."""
        f = self._filters(jurisdictions=jurisdiction)
        f.document_types = set()
        from app.rag.query_filters import make_predicate

        def fn():
            cards = get_corpus_store().find_cards(title, limit=3, predicate=make_predicate(f))
            if cards:
                return cards
            # Corpora built before overview cards existed: fall back to the act's first provisions.
            return query_exact_provisions(act_needle=title.lower(), section_no="1", limit=2)
        return self._run("get_document_overview", {"title": title, "jurisdiction": jurisdiction}, fn)

    def map_old_new_section(self, act: str, section: str) -> str:
        """Maps a section between old and new criminal laws: IPC<->BNS, CrPC<->BNSS, Indian Evidence Act<->BSA.
        act: the code the section number belongs to (e.g. 'IPC', 'BNS'). Returns the corresponding section."""
        sig = json.dumps(["map_old_new_section", act, section])
        if sig in self.seen_calls:
            return "Already mapped."
        self.seen_calls.add(sig)
        try:
            from app.rag.law_mapping_service import get_law_mapping_service
            row = get_law_mapping_service().lookup_section(act, str(section))
        except Exception as e:
            logger.warning(f"[AGENT] mapping lookup failed: {e}")
            row = None
        self.trace.append({"tool": "map_old_new_section", "args": {"act": act, "section": section},
                           "hits": 1 if row else 0})
        if not row:
            return "No mapping found for that section (the mapping table may be incomplete)."
        return "Mapping: " + json.dumps({k: v for k, v in row.items() if v not in (None, "")}, default=str)

    def hyde_search(self, question: str, target: str = "statute", jurisdiction: Optional[str] = None) -> str:
        """HyDE: drafts a hypothetical provision (target='statute') or judgment paragraph (target='judgment')
        for the question and searches by its meaning. Best for plain-language or descriptive questions whose
        wording is far from statutory language, when search_statutes found little."""
        def fn():
            passage = strategies.hyde_passage(question, target, self.provider, self.model_name)
            if not passage:
                return []
            f = self._filters(jurisdictions=jurisdiction)
            f.document_types = {"judgment"} if target == "judgment" else set()
            f.strict_types = target == "judgment"
            f.statute_only = target != "judgment"
            f.court_levels = set()
            return self.retriever.semantic_search(passage, top_k=5, filters=f, as_passage=True,
                                                  rerank_query=question)
        return self._run("hyde_search", {"question": question, "target": target, "jurisdiction": jurisdiction}, fn)

    def multi_query_search(self, question: str) -> str:
        """RAG-Fusion: rewrites the question into statutory-language variants plus a step-back (general
        principle) query, searches each with hybrid search, and fuses the rankings. Use for vague questions."""
        def fn():
            queries = [question] + strategies.multi_queries(question, 3, self.provider, self.model_name)
            self.trace.append({"rewrites": queries[1:]})
            lists = [self.retriever.retrieve(q, top_k=5) for q in queries]
            return strategies.rrf_merge(lists, limit=6)
        return self._run("multi_query_search", {"question": question}, fn)

    def decompose_and_search(self, question: str) -> str:
        """Query decomposition: splits a multi-part question into standalone sub-questions, runs hybrid search
        for each, and fuses the results. Use for comparisons and questions with several distinct issues."""
        def fn():
            subs = strategies.decompose(question, self.provider, self.model_name)
            self.trace.append({"sub_questions": subs})
            return strategies.rrf_merge([self.retriever.retrieve(s, top_k=4) for s in subs], limit=8)
        return self._run("decompose_and_search", {"question": question}, fn)

    def follow_references(self, doc_id: str) -> str:
        """Fetches the sections/articles/rules of the same instrument that a retrieved result [D#] refers to
        (e.g. 'subject to section 33B', 'under sub-section (2) of section 7')."""
        def fn():
            d = self.docs.get(doc_id.strip("[] "))
            if d is None:
                return []
            act = (d.metadata.get("act_name") or "").lower()
            found: List[Document] = []
            for ref in strategies.cross_references(d):
                field = {"section": "section_no", "article": "article_no", "rule": "rule_no",
                         "regulation": "regulation_no"}[ref["kind"]]
                found += query_exact_provisions(act_needle=act, limit=1, **{field: ref["number"]})
            return found
        return self._run("follow_references", {"doc_id": doc_id}, fn)

    def tools(self) -> List[StructuredTool]:
        return [StructuredTool.from_function(f) for f in (
            self.lookup_provision, self.search_statutes, self.search_judgments, self.search_delegated,
            self.get_document_overview, self.map_old_new_section, self.hyde_search, self.multi_query_search,
            self.decompose_and_search, self.follow_references)]


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _fuzzy_provision(needle: str, number: str, field: str) -> List[Document]:
    """Exact number, forgiving title: punctuation-insensitive ('Goa Daman and Diu' = 'Goa, Daman and Diu'),
    and a section asked of a Rules title is tried as a rule (and vice versa)."""
    store = get_corpus_store()
    want = _norm_title(needle)
    fields = [field] + [f for f in ("section_no", "rule_no", "regulation_no") if f != field]
    for fld in fields:
        hits = [k for k in store.refs.get((fld, number), []) if want and want in _norm_title(k[0])]
        if hits:
            return [store.merged(store.docs[store.groups[k][0]]) for k in hits[:3]]
    return []


MAX_CALLS_PER_ROUND = 5


def describe_args(f: QueryFilters) -> Dict:
    d = f.as_dict()
    d.pop("explicit", None)
    return d


def _fast_path(query: str, session: AgentSession) -> bool:
    """Plain citation with its act and nothing else to research: exact lookup, no planner calls."""
    refs = [r for r in extract_references(query) if r.get("act_needle")]
    if not refs or len(query) > 120 or RESEARCH_WORDS.search(query):
        return False
    docs = session.retriever.retrieve(query, top_k=4)
    if not docs:
        return False
    session._add(docs)
    session.trace.append({"tool": "fast_path_exact_lookup", "args": {"refs": [r["raw"] for r in refs]},
                          "hits": len(docs)})
    return True


def run_agent(query: str, retriever: LegalHybridRetriever, provider: Optional[str] = None,
              model_name: Optional[str] = None, max_rounds: int = MAX_ROUNDS, grade: bool = True) -> Dict[str, Any]:
    """Returns {'documents': [...], 'trace': [...], 'filters': [...], 'mode': 'fast'|'agent'|'fallback'}."""
    from app.llm.provider import call_llm, get_llm

    session = AgentSession(query, retriever, provider, model_name)
    mode = "agent"
    if _fast_path(query, session):
        mode = "fast"
    else:
        try:
            tools = session.tools()
            get_llm(provider=provider, model_name=model_name)      # fail fast if the provider is unusable
            hint = describe(session.base_filters)
            brief = f"Question: {query}\nFilters parsed from the question: {', '.join(hint) if hint else 'none'}"
            # Decomposition up front for multi-issue questions, so the planner researches each part.
            if strategies.looks_complex(query):
                subs = strategies.decompose(query, provider, model_name)
                if len(subs) > 1:
                    session.trace.append({"sub_questions": subs})
                    brief += "\nSub-questions to cover:\n" + "\n".join(f"- {s}" for s in subs)
            messages = [SystemMessage(content=PLANNER_PROMPT), HumanMessage(content=brief)]
            tool_map = {t.name: t for t in tools}
            for _ in range(max_rounds):
                ai: AIMessage = call_llm(messages, provider=provider, model_name=model_name, tools=tools)
                messages.append(ai)
                calls = getattr(ai, "tool_calls", None) or []
                if not calls:
                    session.trace.append({"planner": (ai.content or "")[:300]})
                    break
                for n, call in enumerate(calls):
                    tool = tool_map.get(call["name"])
                    if n >= MAX_CALLS_PER_ROUND:     # every tool_call needs a reply, even skipped ones
                        out = f"Skipped: at most {MAX_CALLS_PER_ROUND} calls per round. Re-issue it if still needed."
                    else:
                        out = tool.invoke(call.get("args") or {}) if tool else f"Unknown tool {call['name']}"
                    messages.append(ToolMessage(content=str(out)[:6000], tool_call_id=call["id"]))
        except Exception as e:
            logger.warning(f"[AGENT] planner unavailable ({e}); falling back to hybrid retrieval.")
            session.trace.append({"fallback": str(e)[:300]})
            mode = "fallback"
            session._add(retriever.retrieve(query, top_k=4))

        if mode == "agent" and not session.docs:
            # The planner found nothing (or stopped early): one plain hybrid pass before declining.
            session._add(retriever.retrieve(query, top_k=4))
            session.trace.append({"tool": "safety_net_hybrid", "hits": len(session.docs)})

    docs = dedupe_provisions(list(session.docs.values()))

    # CRAG: grade what was collected; drop off-topic sources; if too little survives, one corrective pass
    # with RAG-Fusion rewrites (and HyDE if that still finds nothing) before the answer step.
    if mode != "fast" and grade and docs:
        keep = strategies.grade_documents(query, docs, provider, model_name)
        dropped = len(docs) - len(keep)
        docs = [docs[i] for i in keep]
        session.trace.append({"crag": {"kept": len(docs), "dropped": dropped}})
        if len(docs) < 2:
            before = set(session.docs)
            session.multi_query_search(query)
            new = [session.docs[i] for i in session.docs if i not in before]
            if not new:
                session.hyde_search(query)
                new = [session.docs[i] for i in session.docs if i not in before]
            if new:
                extra = strategies.grade_documents(query, new, provider, model_name)
                docs += [new[i] for i in extra]
                session.trace.append({"crag_corrective": {"added": len(extra)}})
    docs = strategies.diversify(docs, per_doc=3)
    if len(docs) > MAX_CONTEXT_DOCS:
        try:
            docs = get_shared_reranker().rerank(query, docs, top_k=MAX_CONTEXT_DOCS)
        except Exception as e:
            logger.warning(f"[AGENT] rerank failed: {e}")
            docs = docs[:MAX_CONTEXT_DOCS]
    store = get_corpus_store()
    final = []
    for d in docs:
        try:
            final.append(store.merged(d))
        except Exception:
            final.append(d)
    logger.info(f"[AGENT] mode={mode} tools={[t.get('tool') for t in session.trace if t.get('tool')]} "
                f"docs={len(final)}")
    return {"documents": final, "trace": session.trace, "filters": describe(session.base_filters), "mode": mode}
