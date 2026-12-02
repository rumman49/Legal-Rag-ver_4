"""Retrieval strategies for legal RAG, used by the agent (rag/agent.py) and, where free, by every query.

No LLM call:
- expand_legal_terms : lay words -> statutory vocabulary for keyword search ("cheque bounce" ->
                       "dishonour of cheque"), so BM25 can match the language statutes actually use.
- rrf_merge          : reciprocal-rank fusion of several ranked lists (RAG-Fusion, decomposition).
- diversify          : at most N chunks from one document, so one long act cannot fill the context.
- cross_references   : "section 33B" / "sub-section (2) of section 7" mentioned inside a provision.
- verify_citations   : every section/article number the answer cites must appear in the context.

One LLM call each:
- hyde_passage       : HyDE, a hypothetical provision or judgment paragraph to embed instead of the question.
- multi_queries      : RAG-Fusion rewrites, including a step-back (general principle) query.
- decompose          : multi-part questions -> standalone sub-questions.
- grade_documents    : CRAG-style relevance grading of retrieved chunks.
"""
import json
import logging
import re
from typing import Dict, List, Optional, Sequence

from langchain_core.documents import Document

logger = logging.getLogger(__name__)

RRF_K = 60

# Lay term -> statutory phrasing. Keys are regexes matched case-insensitively on the question.
LEGAL_SYNONYMS: Dict[str, str] = {
    r"cheque\s*bounce|bounced\s+cheque": "dishonour of cheque insufficiency of funds",
    # Hinglish (Hindi in Roman script): the corpus is English, so name the statutory concept.
    r"\bfir\b.*\b(?:darj|nahi|nhi|register|likh)|\b(?:darj|register)\b.*\bfir\b|\bpolice\b.*\b(?:sunwai|sunvai|nahi\s+sun|nahi\s+(?:kar|likh|le))": "first information report cognizable offence officer in charge of police station information to police Code of Criminal Procedure Nagarik Suraksha Sanhita",
    r"\bzamanat\b|\bjamanat\b|\bbail\b": "bail in bailable and non-bailable offences Nagarik Suraksha Sanhita",
    r"\bchori\b|\bchura(?:ya|i|ye)\b": "theft Bharatiya Nyaya Sanhita punishment for theft",
    r"\bdhokha(?:dhadi)?\b|\bthag(?:i|a)\b": "cheating dishonestly inducing delivery of property Bharatiya Nyaya Sanhita",
    r"\bmarpeet\b|\bmaar(?:a|ta|te)\s+(?:hai|raha|rahe)\b|\bhamla\b": "voluntarily causing hurt grievous hurt assault Bharatiya Nyaya Sanhita",
    r"\bdahej\b|\bdahez\b": "dowry Dowry Prohibition Act cruelty by husband or relatives Bharatiya Nyaya Sanhita",
    r"\btalaak\b|\btalaq\b|\bdivorce\b": "divorce dissolution of marriage grounds Hindu Marriage Act",
    r"\bkiraya(?:dar)?\b|\bmakan\s*malik\b": "tenant landlord eviction rent control premises",
    r"\bsalary\s+nahi\b|\btankhwah\b|\bpagar\s+nahi\b": "payment of wages Code on Wages delay in payment of wages",
    r"\brishwat\b|\bghoos\b": "Prevention of Corruption Act public servant taking undue advantage illegal gratification",
    r"\bhatya\b|\bmaar\s+(?:diya|dala)\b": "Bharatiya Nyaya Sanhita murder punishment for murder culpable homicide",
    r"\bmurder(?:ed|ing|er)?\b|\bi\s+(?:have\s+)?(?:killed|stabbed|shot)\b": "Bharatiya Nyaya Sanhita murder punishment for murder culpable homicide arrest bail rights of accused",
    r"\bkill(?:ed|ing)?\b": "culpable homicide causing death",
    r"\brape\b": "rape sexual assault",
    r"\bmolest(?:ation|ed)?\b": "outraging modesty of woman assault criminal force",
    r"\beve[- ]?teasing\b|\bstalk(?:ing)?\b": "stalking sexual harassment insult modesty",
    r"\bdowry\b": "dowry demand cruelty by husband or relatives",
    r"\bdivorce\b": "divorce dissolution of marriage",
    r"\balimony\b|\bmaintenance\s+for\s+wife\b": "maintenance of wife permanent alimony",
    r"\bcustody\b": "custody guardianship of minor",
    r"\btheft\b|\bstole[n]?\b|\bstealing\b": "theft dishonestly taking movable property",
    r"\bfraud\b|\bscam\b|\bcheat(?:ed|ing)?\b": "cheating dishonestly inducing delivery of property",
    r"\bbribe(?:ry)?\b": "bribery gratification public servant corruption",
    r"\bdefam(?:ation|e|ed)\b": "defamation imputation harming reputation",
    r"\bhack(?:ing|ed)?\b|\bcyber\s*crime\b": "unauthorised access computer resource",
    r"\bdrunk(?:en)?\s+driv(?:ing|e)\b": "driving by a drunken person intoxicated",
    r"\bhit\s+and\s+run\b": "rash and negligent driving causing death",
    r"\banticipatory\s+bail\b": "anticipatory bail direction for grant of bail to person apprehending arrest",
    r"\bbail\b": "bail release bond surety",
    r"\bFIR\b|\bpolice\s+complaint\b": "information in cognizable cases first information report",
    r"\blandlord\b|\btenant\b|\brent\b|\beviction\b": "landlord tenant eviction rent tenancy premises",
    r"\bproperty\s+dispute\b|\binheritance\b": "succession partition inheritance heirs",
    r"\bwill\b(?=.*\b(?:property|estate|heir)\b)": "testamentary succession will probate",
    r"\bsack(?:ed)?\b|\bfired\b|\bfire\s+(?:me|us)\b|\blaid\s+off\b|\bterminat(?:ed|ion)\s+from\s+job\b": "Industrial Relations Code retrenchment of worker conditions precedent to retrenchment termination of service dismissal",
    r"\bsalary\b|\bwages?\b|\bnot\s+paid\b.*\b(?:employer|company|job|work)\b|\b(?:employer|company)\b.*\bnot\s+paid\b": "Code on Wages 2019 time limit for payment of wages employer responsible for payment of wages unpaid wages claims",
    r"\bconsumer\s+complaint\b|\bdefective\s+product\b": "consumer dispute deficiency in service defect in goods",
    r"\bRTI\b": "right to information public information officer",
    r"\bgst\b": "goods and services tax",
    r"\bland\s+grab(?:bing)?\b|\bencroach(?:ment|ed)?\b": "unauthorised occupation encroachment trespass",
    r"\bchild\s+labou?r\b": "child labour prohibition employment of children",
    r"\bdomestic\s+violence\b|\bwife\s+beating\b": "domestic violence aggrieved person protection order",
    r"\bfree\s+speech\b": "freedom of speech and expression",
    r"\bprivacy\b": "right to privacy personal liberty",
    r"\bdirectors?\b.*\b(?:cheque|check)\b|\b(?:cheque|check)\b.*\bdirectors?\b": "offences by companies person in charge of and responsible to the company for the conduct of its business",
    r"\barrest(?:ed)?\s+without\s+warrant\b": "arrest without warrant cognizable offence",
    r"\bsale\s+deed\b|\bregister(?:ing)?\s+(?:a\s+|my\s+)?(?:property|deed|sale)": "Registration Act compulsory registration of documents instruments of sale",
    r"\bhack(?:ed|ing)?\b|\bOTP\b|\bonline\s+(?:fraud|scam)\b|\bbank\s+account\b.*\b(?:online|fraud)\b": "Information Technology Act computer related offences dishonestly fraudulently identity theft cheating by personation",
    r"\btime\s+limit\b|\blimitation\s+period\b|\bhow\s+long\s+do\s+i\s+have\s+to\s+file\b": "Limitation Act period of limitation prescribed for suit appeal application",
    r"\bpollut(?:ing|ion|es|ed)\b": "Environment Protection Act Water Prevention and Control of Pollution Act discharge of pollutants",
    r"\bbuilder\b|\bpossession\s+of\s+(?:my\s+)?(?:flat|apartment|house)\b": "Real Estate Regulation and Development Act promoter failure to give possession interest compensation allottee",
    r"\bnot\s+looking\s+after\s+me\b|\bold\s+age\b.*\bchildren\b|\bsenior\s+citizen\b": "Maintenance and Welfare of Parents and Senior Citizens Act maintenance by children and relatives",
    r"\bdefault(?:ed|ing)?\s+(?:on\s+)?(?:my\s+|a\s+)?loan\b|\bloan\s+default\b|\bbank\b.*\brecover\b.*\bloan\b": "Securitisation and Reconstruction of Financial Assets Enforcement of Security Interest Recovery of Debts due to Banks",
    r"\b(?:husband|in-?laws?)\b.*\b(?:beat|hit|abus|harass|torture)|\bbeats?\s+me\b": "Protection of Women from Domestic Violence Act cruelty by husband or relatives of husband",
    r"\bpolice\b.*\b(?:refus|not\s+(?:register|accept|file))|\brefus\w*\s+to\s+(?:register|file)\b": "Code of Criminal Procedure Nagarik Suraksha Sanhita first information report cognizable offence officer in charge of police station",
    r"\bkeep\s+me\s+in\s+custody\b|\bproduced?\s+before\s+(?:a\s+)?magistrate\b": "person arrested not detained more than twenty-four hours without order of magistrate Code of Criminal Procedure",
    r"\b(?:neighbou?r|someone)\b.*\b(?:occup|encroach|grab)\w*\b.*\b(?:land|plot|property)\b": "trespass recovery of possession of immovable property Specific Relief Act",
    r"\bbail\b.*\b(?:theft|steal|stole)\b": "Code of Criminal Procedure bail in bailable and non-bailable offences when bail may be taken",
}
_SYN = [(re.compile(k, re.I), v) for k, v in LEGAL_SYNONYMS.items()]


def expand_legal_terms(query: str) -> str:
    """Appends statutory phrasings for lay terms; used for the keyword (BM25) side of hybrid search."""
    extra = [v for rx, v in _SYN if rx.search(query)]
    return f"{query} {' '.join(extra)}" if extra else query


def topic_queries(query: str, limit: int = 3) -> List[str]:
    """One short statutory query per lay topic, only when the question mixes two or more ("unpaid salary" AND
    "fire me"). Appending every phrasing to one string lets one topic drown out the others in the embedding,
    so each topic is also searched alone and the candidate lists are fused."""
    seen: List[str] = []
    for rx, v in _SYN:
        if rx.search(query) and v not in seen:
            seen.append(v)
    return seen[:limit] if len(seen) >= 2 else []


def _doc_key(d: Document) -> str:
    m = d.metadata
    return m.get("chunk_id") or f"{m.get('act_name')}|{m.get('section_no')}|{d.page_content[:60]}"


def rrf_merge(ranked_lists: Sequence[List[Document]], k: int = RRF_K, limit: int = 12) -> List[Document]:
    scores: Dict[str, float] = {}
    rep: Dict[str, Document] = {}
    for lst in ranked_lists:
        for rank, d in enumerate(lst, 1):
            key = _doc_key(d)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            rep.setdefault(key, d)
    return [rep[key] for key in sorted(scores, key=scores.get, reverse=True)[:limit]]


def diversify(docs: List[Document], per_doc: int = 3) -> List[Document]:
    counts: Dict[str, int] = {}
    out = []
    for d in docs:
        doc = d.metadata.get("doc_id") or d.metadata.get("act_name") or d.metadata.get("document_name") or ""
        if counts.get(doc, 0) >= per_doc:
            continue
        counts[doc] = counts.get(doc, 0) + 1
        out.append(d)
    return out


XREF_RE = re.compile(
    r"\b(?:sub-section\s*\(\d+[A-Z]?\)\s*of\s+)?(section|article|rule|regulation)s?\s+(\d{1,4}[A-Z]{0,3})\b"
    r"(?!\s+of\s+the\s+(?!said|this)\w)", re.I)


def cross_references(doc: Document, limit: int = 4) -> List[Dict[str, str]]:
    """Provisions of the SAME instrument that a chunk refers to (references to other acts are skipped)."""
    own = str(doc.metadata.get("section_no") or doc.metadata.get("article_no") or doc.metadata.get("rule_no") or "")
    out, seen = [], set()
    for kind, num in XREF_RE.findall(doc.page_content):
        kind = kind.lower()
        if num.upper() == own.upper() or (kind, num) in seen:
            continue
        seen.add((kind, num))
        out.append({"kind": kind, "number": num.upper()})
        if len(out) >= limit:
            break
    return out


CITE_RE = re.compile(r"\b(?:section|sec\.?|s\.)\s*(\d{1,4}[A-Z]{0,3})|\b(?:article|art\.)\s*(\d{1,3}[A-Z]?)"
                     r"|\b(?:rule|r\.)\s*(\d{1,3}[A-Z]?)", re.I)


# Sentences that say a provision is absent ("Section 138 is not in the retrieved sources") are honest, not
# citations, so they are excluded from the check.
ABSENCE_RE = re.compile(r"\b(?:none\s+of|no\s+(?:source|retrieved)|neither|"
                        r"not\s+(?:in|included|contained|present|found|available|part\s+of|among)|"
                        r"do(?:es)?\s+not\s+(?:contain|include|cover|mention|provide|have)|no\s+(?:information|mention|text)|"
                        r"(?:is|are)\s+(?:missing|absent)|isn't|aren't|doesn't|don't)\b", re.I)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


def verify_citations(answer: str, docs: List[Document], extra_text: str = "") -> Dict:
    """Section / article / rule numbers in the answer that no context document contains (possible hallucination)."""
    answer = " ".join(s for s in SENTENCE_SPLIT_RE.split(answer or "") if not ABSENCE_RE.search(s))
    context_nums = set()
    for d in docs:
        m = d.metadata
        for f in ("section_no", "article_no", "rule_no", "regulation_no"):
            if m.get(f):
                context_nums.add(str(m[f]).upper())
        for a, b, c in CITE_RE.findall(d.page_content):
            context_nums.add((a or b or c).upper())
    # Numbers the prompt itself supplied (old-law <-> new-law transition mappings) are not inventions.
    for a, b, c in CITE_RE.findall(extra_text or ""):
        context_nums.add((a or b or c).upper())
    cited = {(a or b or c).upper() for a, b, c in CITE_RE.findall(answer or "")}
    unsupported = sorted(cited - context_nums)
    return {"cited": sorted(cited), "unsupported": unsupported, "ok": not unsupported}


# ---- LLM-backed strategies ---------------------------------------------------------------------------

def _llm_text(prompt: str, provider: Optional[str], model_name: Optional[str]) -> str:
    from app.llm.provider import call_llm
    out = call_llm(prompt, provider=provider, model_name=model_name).content or ""
    return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()   # reasoning models (qwen3) emit thoughts


def _llm_json(prompt: str, provider: Optional[str], model_name: Optional[str], default):
    try:
        raw = _llm_text(prompt + "\nReturn only JSON, no commentary.", provider, model_name)
        m = re.search(r"(\{.*\}|\[.*\])", raw, re.S)
        return json.loads(m.group(1)) if m else default
    except Exception as e:
        logger.warning(f"[STRATEGY] LLM JSON step failed: {e}")
        return default


def hyde_passage(question: str, target: str = "statute", provider: Optional[str] = None,
                 model_name: Optional[str] = None) -> str:
    """HyDE: a short hypothetical text in the corpus's own register, embedded in place of the question."""
    if target == "judgment":
        style = ("a paragraph from an Indian High Court or Supreme Court judgment that decides this issue, "
                 "in formal judicial English, mentioning the statutory provisions involved")
    else:
        style = ("the text of an Indian statutory provision (section with heading, sub-sections and provisos, "
                 "drafting style of India Code) that would govern this question")
    prompt = (f"Write {style}. It does not need to be accurate; it is used only as a search key. "
              f"80-150 words. No preamble.\n\nQuestion: {question}")
    try:
        return _llm_text(prompt, provider, model_name)[:1500]
    except Exception as e:
        logger.warning(f"[STRATEGY] HyDE failed: {e}")
        return ""


def multi_queries(question: str, n: int = 3, provider: Optional[str] = None,
                  model_name: Optional[str] = None) -> List[str]:
    """RAG-Fusion rewrites: statutory-language paraphrases plus one step-back (general principle) query."""
    prompt = (
        f"Rewrite this Indian legal question as {n} different search queries for a statute and case-law "
        f"database: use statutory terms (e.g. 'dishonour of cheque', 'culpable homicide'), name the likely act "
        f"if obvious, and make the LAST one a step-back query about the general legal principle.\n"
        f'Question: {question}\nJSON: {{"queries": ["...", "..."]}}')
    data = _llm_json(prompt, provider, model_name, {"queries": []})
    qs = [q for q in (data.get("queries") if isinstance(data, dict) else data) or [] if isinstance(q, str) and q.strip()]
    return qs[:n]


COMPLEX_RE = re.compile(r"\?.+\?|\b(?:and\s+(?:also|what|how|whether|which)|compare|difference\s+between|"
                        r"versus|vs\.?|as\s+well\s+as|both|along\s+with)\b", re.I)


def looks_complex(question: str) -> bool:
    return len(question) > 140 or bool(COMPLEX_RE.search(question))


def decompose(question: str, provider: Optional[str] = None, model_name: Optional[str] = None,
              max_parts: int = 4) -> List[str]:
    """Splits a multi-part legal question into standalone sub-questions (or returns [question])."""
    prompt = (
        "Split this Indian legal question into the minimum number of standalone sub-questions that each need "
        f"their own research (max {max_parts}). Each must make sense alone (repeat the act/state/context). "
        "If it is already a single question, return it unchanged as the only item.\n"
        f'Question: {question}\nJSON: {{"sub_questions": ["..."]}}')
    data = _llm_json(prompt, provider, model_name, {"sub_questions": [question]})
    subs = [s for s in (data.get("sub_questions") if isinstance(data, dict) else data) or []
            if isinstance(s, str) and len(s.strip()) > 5]
    return subs[:max_parts] or [question]


def grade_documents(question: str, docs: List[Document], provider: Optional[str] = None,
                    model_name: Optional[str] = None) -> List[int]:
    """CRAG grading: indices of documents that help answer the question. On failure keeps everything."""
    if not docs:
        return []
    items = "\n".join(
        f"[{i}] {(d.metadata.get('heading_context') or d.metadata.get('act_name') or '')[:150]} :: "
        f"{re.sub(chr(10), ' ', d.page_content)[:300]}" for i, d in enumerate(docs))
    prompt = (
        "You grade retrieved legal sources. For the question, list the indices of sources that are relevant "
        "(they state the law, a definition, a procedure, a penalty, or a holding needed for the answer). "
        "Exclude sources about a different act, state or topic.\n"
        f"Question: {question}\nSources:\n{items}\n"
        'JSON: {"relevant": [0, 2]}')
    data = _llm_json(prompt, provider, model_name, None)
    if not isinstance(data, dict) or not isinstance(data.get("relevant"), list):
        return list(range(len(docs)))
    return [i for i in data["relevant"] if isinstance(i, int) and 0 <= i < len(docs)]
