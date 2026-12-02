"""Configurable legal data sources. Defaults are catalogue entries only: nothing is fetched until an admin enables a
source and a run is requested. Cost/auth/robots facts are descriptive and shown in the control centre.

Never bypass CAPTCHA, logins or access restrictions: a source flagged `restricted` is human-assisted only.
"""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from app.agents import store

FILE = "acquisition_sources.json"
Access = Literal["free", "free_registration", "paid", "restricted"]
Method = Literal["direct_download", "rest_api", "crawl4ai", "playwright", "firecrawl_mcp", "mcp", "manual"]


class Source(BaseModel):
    id: str
    name: str
    kind: Literal["legislation", "regulation", "judgment", "mixed"] = "mixed"
    access: Access = "free"
    method: Method = "direct_download"
    base_url: str = ""
    allowed_hosts: List[str] = Field(default_factory=list)   # fetches outside these hosts are refused
    env_token: str = ""                                      # env var holding an API token (never stored here)
    enabled: bool = False
    rate_limit_seconds: float = 3.0
    respect_robots: bool = True
    schedule_hours: Optional[float] = None                   # None = manual runs only
    document_type_hint: Optional[str] = None
    notes: str = ""
    seed_urls: List[str] = Field(default_factory=list)       # direct document URLs to ingest on a run


DEFAULTS: List[Source] = [
    Source(id="india_code", name="India Code (Legislative Dept)", kind="legislation", access="free",
           base_url="https://www.indiacode.nic.in", allowed_hosts=["www.indiacode.nic.in", "indiacode.nic.in"],
           document_type_hint="act", notes="Official. Corpus already built from it; use for updates/amendments. PDFs are downloadable."),
    Source(id="sci_judgments", name="Supreme Court of India judgments portal", kind="judgment", access="free",
           base_url="https://api.sci.gov.in", allowed_hosts=["api.sci.gov.in", "www.sci.gov.in", "main.sci.gov.in"],
           document_type_hint="judgment", notes="Official. Interactive site: CAPTCHA-protected search is NOT automated; ingest downloaded PDFs via seed_urls or upload."),
    Source(id="escr", name="Supreme Court e-SCR", kind="judgment", access="free_registration",
           base_url="https://digiscr.sci.gov.in", allowed_hosts=["digiscr.sci.gov.in"], document_type_hint="judgment",
           notes="Official reports. Terms may restrict bulk copying; respect them. Direct PDF URLs only."),
    Source(id="high_courts", name="High Court judgment portals (services.ecourts.gov.in)", kind="judgment", access="restricted",
           method="manual", base_url="https://judgments.ecourts.gov.in", allowed_hosts=["judgments.ecourts.gov.in"],
           document_type_hint="judgment", notes="CAPTCHA on search: human-assisted download only. Seed PDF URLs allowed."),
    Source(id="rbi", name="RBI circulars and master directions", kind="regulation", access="free",
           base_url="https://rbi.org.in", allowed_hosts=["rbi.org.in", "www.rbi.org.in", "rbidocs.rbi.org.in"],
           document_type_hint="circular", notes="Official PDFs/HTML. robots.txt respected."),
    Source(id="ministries", name="Government ministry websites", kind="mixed", access="free",
           method="direct_download", allowed_hosts=["egazette.gov.in", "legislative.gov.in", "meity.gov.in", "mha.gov.in",
                                                    "labour.gov.in", "financeindia.gov.in", "doj.gov.in"],
           notes="Per-ministry notifications; add the exact PDF URLs as seed_urls."),
    Source(id="indian_kanoon", name="Indian Kanoon API", kind="judgment", access="paid", method="rest_api",
           base_url="https://api.indiankanoon.org", allowed_hosts=["api.indiankanoon.org"], env_token="INDIANKANOON_TOKEN",
           document_type_hint="judgment", notes="Paid, token required (INDIANKANOON_TOKEN). Per-request charges; check their terms before bulk use."),
    Source(id="crawl4ai", name="Crawl4AI (self-hosted)", kind="mixed", access="free", method="crawl4ai",
           base_url="http://localhost:11235", allowed_hosts=["localhost", "127.0.0.1"],
           notes="Optional self-hosted crawler for JS pages. Target sites are still checked against robots.txt and allowed_hosts of the source being crawled."),
    Source(id="firecrawl_mcp", name="Firecrawl MCP", kind="mixed", access="paid", method="firecrawl_mcp",
           env_token="FIRECRAWL_API_KEY", notes="Register as an MCP connector in the Agent Control Center; paid API key."),
]


def list_sources() -> List[Source]:
    saved: Dict[str, Any] = store.read_json(FILE, {})
    out = []
    for d in DEFAULTS:
        out.append(Source(**{**d.model_dump(), **saved.get(d.id, {})}))
    for sid, raw in saved.items():
        if sid not in {d.id for d in DEFAULTS}:
            out.append(Source(**raw))
    return out


def get_source(sid: str) -> Source:
    for s in list_sources():
        if s.id == sid:
            return s
    raise KeyError(sid)


def save_source(s: Source) -> Source:
    if s.access == "restricted" and s.method not in ("manual", "direct_download"):
        raise ValueError("restricted sources are human-assisted: method must be manual or direct_download")
    store.update_json(FILE, {}, lambda d: {**d, s.id: s.model_dump()})
    return s


def public_view(s: Source) -> Dict[str, Any]:
    import os
    d = s.model_dump()
    d["token_configured"] = bool(s.env_token and os.environ.get(s.env_token))
    return d
