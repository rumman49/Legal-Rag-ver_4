def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:80])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


A = 'backend/app/agents/'

# ---------------- schemas: provenance fields (additive, all optional) ----------------
sub(A + 'schemas.py', '''    verified: bool = True            # False for anything that did not come from the corpus (external agents)''', '''    verified: bool = True            # False for anything that did not come from the corpus (external agents)
    doc_id: str = ""                 # corpus document id (stable across the run)
    source_file: str = ""
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    source_version: str = ""         # Act year / decision date / amendment version as recorded by the corpus''')
sub(A + 'schemas.py', '''class Claim(BaseModel):
    text: str
    evidence_ids: List[str] = Field(default_factory=list)
    quote: str = ""                  # verbatim words from the cited evidence that support the claim

    @field_validator("text", "quote", mode="before")''', '''class Claim(BaseModel):
    claim_id: str = ""               # assigned by the orchestrator (C1, C2, ...); kept unchanged to the final audit
    text: str
    evidence_ids: List[str] = Field(default_factory=list)
    quote: str = ""                  # verbatim words from the cited evidence that support the claim
    confidence: str = ""             # the model's own estimate (high/medium/low): informational, never used to verify
    uncertainty: str = ""            # what the model says it is unsure of

    @field_validator("text", "quote", "claim_id", "confidence", "uncertainty", mode="before")''')
sub(A + 'schemas.py', '''class Objection(BaseModel):
    issue: str
    severity: Literal["low", "medium", "high"] = "low"
    evidence_ids: List[str] = Field(default_factory=list)''', '''class Objection(BaseModel):
    issue: str
    severity: Literal["low", "medium", "high"] = "low"
    evidence_ids: List[str] = Field(default_factory=list)
    quote: str = ""                  # words copied from the cited evidence that show the problem; without a verifiable
                                     # quote an objection is downgraded to "low" and can never hold an answer''')
sub(A + 'schemas.py', '''    reasons: List[str] = Field(default_factory=list)
    status: Literal["verified", "needs_check", "rejected"] = "rejected"''', '''    reasons: List[str] = Field(default_factory=list)
    sources: List[Dict[str, Any]] = Field(default_factory=list)     # provenance of every evidence item that supports the claim
    status: Literal["verified", "needs_check", "rejected"] = "rejected"''')

# ---------------- evidence.py: fill provenance ----------------
sub(A + 'evidence.py', '''        text=doc.page_content, source_agent=source_agent, verified=True,''', '''        text=doc.page_content, source_agent=source_agent, verified=True,
        doc_id=str(m.get("doc_id") or m.get("parent_id") or ""), source_file=str(m.get("document_name") or m.get("source_file") or ""),
        page_start=_int(m.get("page_start")), page_end=_int(m.get("page_end")),
        source_version=str(m.get("version") or m.get("decision_date") or m.get("act_year") or ""),''')
sub(A + 'evidence.py', '''def _date(meta: Dict) -> str:''', '''def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def provenance(e: EvidenceItem) -> Dict:
    """Where a piece of evidence came from, for the claim audit. Built only from corpus metadata."""
    return {"evidence_id": e.id, "doc_id": e.doc_id, "title": e.title, "provision": e.provision, "kind": e.kind,
            "pages": [p for p in (e.page_start, e.page_end) if p is not None], "version": e.source_version,
            "date": e.date, "citation": e.citation, "judgment_part": e.judgment_part, "source_file": e.source_file}


def _date(meta: Dict) -> str:''')

# ---------------- llm.py: call budget, deadline, no retry on timeout ----------------
sub(A + 'llm.py', '''    tokens: Dict[str, Dict[str, int]] = field(default_factory=dict)       # agent_id -> {prompt, completion} (Ollama counts)''', '''    tokens: Dict[str, Dict[str, int]] = field(default_factory=dict)       # agent_id -> {prompt, completion} (Ollama counts)
    max_calls: int = 99                      # set by Nexus: total model calls this run may make
    deadline: Optional[float] = None         # epoch seconds after which optional model stages are skipped

    def can_call(self) -> bool:
        """Optional model stages (counter-argument, revision) check this first. The first analysis call is always allowed."""
        return self.llm_calls < self.max_calls and (self.deadline is None or time.time() < self.deadline)''')
sub(A + 'llm.py', '''def call_agent(ctx: RunContext, agent_id: str, user: str, schema: Type[BaseModel],
               system_override: Optional[str] = None) -> Tuple[Optional[BaseModel], Optional[str]]:''', '''def call_agent(ctx: RunContext, agent_id: str, user: str, schema: Type[BaseModel],
               system_override: Optional[str] = None, essential: bool = False) -> Tuple[Optional[BaseModel], Optional[str]]:''')
sub(A + 'llm.py', '''    prompt, err = user, None
    for attempt in range(g.retries + 1):''', '''    prompt, err = user, None
    if not essential and not ctx.can_call():
        return None, "model-call budget or run deadline exhausted"
    for attempt in range(g.retries + 1):
        if attempt > 0 and not essential and not ctx.can_call():
            break''')
sub(A + 'llm.py', '''        if err.startswith(("ConnectError", "ConnectTimeout")):
            break                                               # Ollama is down; retrying will not help''', '''        if err.startswith(("ConnectError", "ConnectTimeout", "ReadTimeout")):
            break              # Ollama is down or stalled: a second 150 s attempt only doubles the wait (18 timeouts in the logs)''')

# ---------------- research.py: budget and reasons in the plan, agent failures recorded ----------------
sub(A + 'research.py', '''    plan["agents"] = [a for a in agents if registry.get_agent(a).enabled]''', '''    plan["agents"] = [a for a in agents if registry.get_agent(a).enabled]
    plan["why"] = [f"legislation research: always (the law is the evidence base)"] + \\
                  (["rules research: the question mentions rules, regulations or notifications"] if "rules_research" in plan["agents"] else []) + \\
                  (["case-law research: the question asks for judgments or names a case/landmark topic"] if "case_law_research" in plan["agents"] else []) + \\
                  (["issue spotting by the supervisor model: a situation-style or multi-part question"] if plan["planner"] == "llm" else [])
    # Nexus call budget for the stages after planning: analysis + counter-argument + one revision. An exact provision lookup
    # needs only analysis (plus one spare for a retry).
    plan["budget"] = {"max_llm_calls": 2 if plan["exact_ref"] else 3, "deadline_s": 240}''')
sub(A + 'research.py', '''    order = {a: i for i, a in enumerate(ALL_RESEARCH)}
    for job in sorted(results, key=lambda j: order[j[0]]):''', '''    store.failures = [(job[0], err) for job, (docs, err) in results.items() if err]     # surfaced to compliance, never silent
    order = {a: i for i, a in enumerate(ALL_RESEARCH)}
    for job in sorted(results, key=lambda j: order[j[0]]):''')
sub(A + 'evidence.py', '''        self.items: List[EvidenceItem] = []
        self._keys: set = set()''', '''        self.items: List[EvidenceItem] = []
        self._keys: set = set()
        self.failures: List = []          # (agent_id, error) for research agents that raised''')

print("part 1 ok")
