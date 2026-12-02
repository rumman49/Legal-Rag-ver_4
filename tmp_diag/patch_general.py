def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


# ---------------- evidence.py: relevance-based compression, slot allocation, sources block ----------------
E = 'backend/app/agents/evidence.py'
sub(E, '''from typing import Dict, Iterable, List, Optional
''', '''import os
import re
from typing import Dict, Iterable, List, Optional
''')
sub(E, '''PROMPT_TOTAL_CHARS = 4800''', '''PROMPT_TOTAL_GENERAL = 6400   # general mode: larger budget (still inside num_ctx=4096 with the prompt and the answer)
PROMPT_TOTAL_CHARS = 4800''')
sub(E, '''def kind_of(meta: Dict) -> str:''', '''def general_mode() -> bool:
    """LEXCREW_GENERAL=0 restores the previous behaviour (used to compare old and new on identical code)."""
    return os.environ.get("LEXCREW_GENERAL", "1") != "0"


_SPLIT = re.compile(r"(?<=[.;:])\\s+(?=[A-Z(\\[0-9\\u201c\\"])")
_STRUCT = re.compile(r"\\b(provided that|provided further|exception|except|unless|explanation|illustration|notwithstanding|"
                     r"shall not|held|we hold|conclude[ds]?|directed?|punish\\w*|imprisonment|fine|liable|ingredients?)\\b", re.I)
_WORD = re.compile(r"[a-z]{4,}")


def compress(text: str, query: str, budget: int) -> str:
    """Fit `text` into `budget` characters by RELEVANCE, not by cutting the tail: the opening sentence (heading /
    definition) is always kept, then the sentences that share words with the query or carry structure that changes the
    legal meaning (provisos, exceptions, explanations, holdings, punishments), re-joined in their original order with
    an ellipsis wherever text was left out. Nothing is rewritten."""
    body = " ".join((text or "").split())
    if len(body) <= budget:
        return body
    sents = [s for s in _SPLIT.split(body) if s.strip()] or [body]
    qw = {w[:5] for w in _WORD.findall((query or "").lower())}
    score = []
    for i, s in enumerate(sents):
        sw = {w[:5] for w in _WORD.findall(s.lower())}
        score.append((10 if i == 0 else 0) + 2 * len(qw & sw) + (3 if _STRUCT.search(s) else 0) - i * 0.01)
    keep, used = set(), 0
    for i in sorted(range(len(sents)), key=lambda i: -score[i]):
        n = len(sents[i]) + 1
        if used + n > budget and keep:
            continue
        keep.add(i)
        used += n
    out, prev = [], -1
    for i in sorted(keep):
        out.append(("… " if i != prev + 1 and out else "") + sents[i][:budget])
        prev = i
    return " ".join(out)[:budget + 40]


def kind_of(meta: Dict) -> str:''')
sub(E, '''    def top(self, limit: int) -> List[EvidenceItem]:
        """Prompt budget: legislation and rules first (they are the law), then judgments, in retrieval order."""
        order = {"legislation": 0, "rule": 1, "judgment": 2, "external": 3}
        return sorted(self.items, key=lambda e: order[e.kind])[:limit]''', '''    def top(self, limit: int, wants_judgments: bool = False) -> List[EvidenceItem]:
        """Prompt budget: legislation and rules first (they are the law), then judgments, in retrieval order.
        General mode: when the question asks for judgments, at least two slots are reserved for them (otherwise four
        statute items push every judgment out of the prompt), and items are ranked by retrieval score within a kind."""
        order = {"legislation": 0, "rule": 1, "judgment": 2, "external": 3}
        if not general_mode():
            return sorted(self.items, key=lambda e: order[e.kind])[:limit]
        ranked = sorted(self.items, key=lambda e: (order[e.kind], -(e.score if e.score is not None else 0.0)))
        if not wants_judgments:
            return ranked[:limit]
        judg = [e for e in ranked if e.kind == "judgment"][:max(2, limit // 2)]
        rest = [e for e in ranked if e not in judg][:max(0, limit - len(judg))]
        return rest + judg''')
sub(E, '''def format_for_prompt(items: List[EvidenceItem], chars: Optional[int] = None) -> str:
    """Evidence block for a model. Delimited so that text inside it is read as data."""
    if not items:
        return "(no evidence retrieved)"
    chars = chars or max(PROMPT_MIN_CHARS, PROMPT_TOTAL_CHARS // len(items))
    parts = []
    for e in items:
        body = " ".join(e.text.split())
        parts.append(f"{header(e)}\\n<<<EVIDENCE_TEXT\\n{body[:chars]}\\nEVIDENCE_TEXT>>>")
    return "\\n\\n".join(parts)''', '''def format_for_prompt(items: List[EvidenceItem], chars: Optional[int] = None, query: str = "") -> str:
    """Evidence block for a model. Delimited so that text inside it is read as data."""
    if not items:
        return "(no evidence retrieved)"
    general = general_mode()
    total = PROMPT_TOTAL_GENERAL if general else PROMPT_TOTAL_CHARS
    chars = chars or max(PROMPT_MIN_CHARS, total // len(items))
    parts = []
    for e in items:
        body = compress(e.text, query, chars) if general else " ".join(e.text.split())[:chars]
        parts.append(f"{header(e)}\\n<<<EVIDENCE_TEXT\\n{body}\\nEVIDENCE_TEXT>>>")
    return "\\n\\n".join(parts)


def sources_block(items: List[EvidenceItem]) -> str:
    """Deterministic list of what the answer rests on (from metadata only): which Act/case, which provision or paragraph,
    court, date, citation and which part of a judgment the text came from. Lets the reader see, for example, that a
    cited judgment is a different case or year than the one they had in mind."""
    lines = []
    for e in items:
        bits = [e.label()]
        if e.kind == "judgment":
            bits += [x for x in (e.court, e.date[:4] if e.date else "", e.citation,
                                 PART_LABEL.get(e.judgment_part, e.judgment_part)) if x]
        elif e.status and e.status not in ("in_force", "decided"):
            bits.append(e.status)
        lines.append(f"- [{e.id}] " + " | ".join(b for b in bits if b))
    return "Sources used:\\n" + "\\n".join(lines) if lines else ""''')

# ---------------- reasoning.py: pass the query / judgment need into the prompt ----------------
R = 'backend/app/agents/reasoning.py'
sub(R, '''def run_analysis(ctx: RunContext, question: str, store: EvidenceStore, prior: Optional[List[Claim]] = None,
                 objections: Optional[List[Objection]] = None) -> Optional[AnalysisOutput]:
    items = store.top(PROMPT_ITEMS)
    user = f"Question: {question}\\n\\nEVIDENCE:\\n{format_for_prompt(items)}\\n"''', '''def run_analysis(ctx: RunContext, question: str, store: EvidenceStore, prior: Optional[List[Claim]] = None,
                 objections: Optional[List[Objection]] = None, wants_judgments: bool = False) -> Optional[AnalysisOutput]:
    items = store.top(PROMPT_ITEMS, wants_judgments)
    user = f"Question: {question}\\n\\nEVIDENCE:\\n{format_for_prompt(items, query=question)}\\n"''')
sub(R, '''def run_opposing(ctx: RunContext, question: str, store: EvidenceStore, claims: List[Claim]) -> List[Objection]:
    if not registry.get_agent("opposing_counsel").enabled or not claims:
        return []
    user = (f"Question: {question}\\n\\nEVIDENCE:\\n{format_for_prompt(store.top(PROMPT_ITEMS))}\\n\\n"''', '''def run_opposing(ctx: RunContext, question: str, store: EvidenceStore, claims: List[Claim],
                 wants_judgments: bool = False) -> List[Objection]:
    if not registry.get_agent("opposing_counsel").enabled or not claims:
        return []
    user = (f"Question: {question}\\n\\nEVIDENCE:\\n{format_for_prompt(store.top(PROMPT_ITEMS, wants_judgments), query=question)}\\n\\n"''')

# ---------------- orchestrator.py ----------------
O = 'backend/app/agents/orchestrator.py'
sub(O, '''draft = run_analysis(ctx, q, store)''', '''draft = run_analysis(ctx, q, store, wants_judgments=plan["wants_case_law"])''')
sub(O, '''objections = run_opposing(ctx, q, store, draft.claims)''', '''objections = run_opposing(ctx, q, store, draft.claims, plan["wants_case_law"])''')
sub(O, '''revised = run_analysis(ctx, q, store, prior=draft.claims, objections=objections)''', '''revised = run_analysis(ctx, q, store, prior=draft.claims, objections=objections, wants_judgments=plan["wants_case_law"])''')
sub(O, '''    answer = compose_answer(verified, comp["answer_notes"])''', '''    answer = compose_answer(verified, comp["answer_notes"])
    if general_mode() and used:
        answer += "\\n\\n" + sources_block(used)''')
sub(O, '''from app.agents.evidence import EvidenceStore''', '''from app.agents.evidence import EvidenceStore, general_mode, sources_block''')

# ---------------- research.py: issue spotting for situation-style questions ----------------
S = 'backend/app/agents/research.py'
sub(S, '''def classify_topics(q: str)''', '''SCENARIO = re.compile(r"\\b(i|my|me|we|our|someone|somebody|he|she|they|police|employer|landlord|neighbou?r|husband|wife|"
                      r"boss|company|bank)\\b.*\\b(was|were|has|have|had|did|does|not|without|refus\\w+|threat\\w+|beat\\w+|"
                      r"arrest\\w*|stole\\w*|cheat\\w+|asked|demand\\w*|took|taken|fired|harass\\w*)\\b", re.I)


def classify_topics(q: str)''')
sub(S, '''    if plan["complex"] and use_llm and registry.get_agent("supervisor").enabled and not plan["exact_ref"]:''', '''    plan["scenario"] = bool(SCENARIO.search(question)) and not plan["exact_ref"]
    from app.agents.evidence import general_mode
    spot = plan["complex"] or (general_mode() and plan["scenario"])      # issue spotting also for situation-style questions
    if spot and use_llm and registry.get_agent("supervisor").enabled and not plan["exact_ref"]:''')
sub(S, '''            plan["sub_questions"] = subs or [question]''', '''            plan["sub_questions"] = ([question] + [s for s in subs if s != question])[:4] if general_mode() and subs else (subs or [question])''')

# ---------------- registry.py: supervisor prompt (general, not example-driven) ----------------
G = 'backend/app/agents/registry.py'
sub(G, '''"it has several parts, split it into at most 3 standalone sub-questions that each repeat the act/state context. "''', '''"it has several parts, split it into at most 3 standalone sub-questions that each repeat the act/state context. "
        "If instead it describes a situation, list up to 3 distinct legal issues the facts raise (offence, right, remedy or "
        "procedure), each as a short search query in statutory vocabulary, naming the likely Act only when you are confident. "''')
print("ok")
