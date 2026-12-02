"""Tests for the live agent-event stream (3D control room backend). No Ollama, corpus or network needed.
Run from the repo root:  .venv\\Scripts\\python.exe -m unittest backend.tests.test_agent_events -v"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["AGENT_STATE_DIR"] = tempfile.mkdtemp(prefix="agent_events_test_")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.documents import Document  # noqa: E402

from app.agents import events  # noqa: E402
from app.agents.orchestrator import run_multi_agent  # noqa: E402
from app.api.agents_routes import router  # noqa: E402

MURDER = ("103. Punishment for murder.-(1) Whoever commits murder shall be punished with death or imprisonment "
          "for life, and shall also be liable to fine.")
META = {"act_name": "Bharatiya Nyaya Sanhita, 2023", "jurisdiction": "Central", "status": "in_force", "section_no": "103"}
GOOD = {"claims": [{"text": "Murder under Section 103 of the Bharatiya Nyaya Sanhita, 2023 is punishable with death "
                            "or imprisonment for life and fine", "evidence_ids": ["E1"],
                    "quote": "shall be punished with death or imprisonment for life, and shall also be liable to fine"}]}


def llm(agent, system, user):
    if agent == "legal_analysis":
        return json.dumps(GOOD)
    if agent == "opposing_counsel":
        return json.dumps({"objections": []})
    if agent == "explainer":
        return json.dumps({"explanation": "Murder is punished with death or life imprisonment. [E1]"})
    return json.dumps({"topics": ["criminal"], "sub_questions": []})


class Retriever:
    def __init__(self, delay=0.0, fail_types=()):
        self.delay, self.fail_types = delay, set(fail_types)

    def retrieve(self, q, top_k=4, filters=None):
        time.sleep(self.delay)
        types = filters.document_types if filters else set()
        if types & self.fail_types or (filters is None and self.fail_types):
            raise RuntimeError("index offline")
        t = "judgment" if "judgment" in types else "rule" if types & {"rule", "regulation"} else "act"
        return [Document(page_content=MURDER, metadata={**META, "document_type": t})]


def run(q, retriever, **kw):
    rid = "t" + __import__("uuid").uuid4().hex[:10]
    res = run_multi_agent(q, retriever=retriever, llm_fn=llm, run_id=rid, **kw)
    return rid, res, events.get_run(rid).events


def ev_of(evs, agent, etype):
    return [e for e in evs if e["agent_id"] == agent and e["event_type"] == etype]


class EventFlowTests(unittest.TestCase):
    def test_full_workflow_order_and_shape(self):
        rid, res, evs = run("What is the punishment for murder under the rules and judgments on bail?",
                            Retriever(), explain=True)
        self.assertEqual(res["status"], "answered")
        self.assertEqual([e["seq"] for e in evs], list(range(1, len(evs) + 1)))
        for e in evs:
            for k in ("run_id", "event_id", "agent_id", "event_type", "status", "timestamp", "task_summary",
                      "parent_agent_id", "duration", "evidence_count", "model_name"):
                self.assertIn(k, e)
        self.assertEqual(evs[0]["event_type"], "run_started")
        self.assertEqual(evs[-1]["event_type"], "run_completed")
        idx = lambda a, t: next(i for i, e in enumerate(evs) if e["agent_id"] == a and e["event_type"] == t)
        self.assertLess(idx("supervisor", "plan_created"), idx("legislation_research", "started"))
        self.assertLess(idx("legislation_research", "completed"), idx("legal_analysis", "started"))
        self.assertLess(idx("legal_analysis", "started"), idx("opposing_counsel", "started"))
        self.assertLess(idx("opposing_counsel", "completed"), idx("citation_checker", "started"))
        self.assertLess(idx("citation_checker", "completed"), idx("compliance", "started"))
        self.assertLess(idx("compliance", "completed"), idx("explainer", "started"))
        self.assertEqual(ev_of(evs, "explainer", "completed")[0]["model_name"] is not None, True)
        # every one of the nine agents ends in a terminal state
        last = {}
        for e in evs:
            if e["event_type"] != "handoff":
                last[e["agent_id"]] = e["status"]
        self.assertEqual(set(last), set(events.WORKFLOW_AGENTS))
        self.assertTrue(all(v in ("completed", "skipped") for v in last.values()), last)

    def test_parallel_research_really_overlaps(self):
        rid, res, evs = run("Which rules and judgments apply to bail for murder?", Retriever(delay=0.4))
        starts = [e for e in evs if e["event_type"] == "started" and e["agent_id"].endswith("_research")]
        dones = [e for e in evs if e["event_type"] == "completed" and e["agent_id"].endswith("_research")]
        self.assertGreaterEqual(len(starts), 2)
        # all research agents started before the first one completed => genuinely concurrent
        self.assertLess(max(e["timestamp"] for e in starts), min(e["timestamp"] for e in dones))
        self.assertTrue(all((e["duration"] or 0) >= 350 for e in dones))
        self.assertTrue(all(e["evidence_count"] == 1 for e in dones))

    def test_sequential_pool_shows_queueing_not_fake_parallelism(self):
        from app.agents import registry
        registry.update_global({"max_parallel_research": 1})
        try:
            rid, res, evs = run("Which rules and judgments apply to bail for murder?", Retriever(delay=0.3))
        finally:
            registry.update_global({"max_parallel_research": 3})
        starts = [e for e in evs if e["event_type"] == "started" and e["agent_id"].endswith("_research")]
        dones = [e for e in evs if e["event_type"] == "completed" and e["agent_id"].endswith("_research")]
        self.assertGreaterEqual(len(starts), 2)
        # with one worker, the second agent may start only after the first completed
        second = sorted(starts, key=lambda e: e["timestamp"])[1]
        self.assertGreaterEqual(second["timestamp"], min(e["timestamp"] for e in dones))
        self.assertEqual(len([e for e in evs if e["event_type"] == "queued"]), len(starts))

    def test_failed_agent_is_reported(self):
        rid, res, evs = run("Which rules and judgments apply to bail for murder?",
                            Retriever(fail_types={"judgment"}))
        f = ev_of(evs, "case_law_research", "failed")
        self.assertEqual(len(f), 1)
        self.assertIn("index offline", f[0]["data"]["error"])
        self.assertEqual(res["status"], "answered")          # one failing agent does not sink the run

    def test_decline_closes_stream_and_skips_unreached(self):
        rid, res, evs = run("What is section 103 BNS?", Retriever(fail_types={"act"}))
        self.assertEqual(res["status"], "declined")
        self.assertEqual(evs[-1]["event_type"], "run_completed")
        self.assertEqual(evs[-1]["data"]["run_status"], "declined")
        self.assertTrue(events.get_run(rid).finished)
        self.assertEqual(ev_of(evs, "citation_checker", "skipped")[0]["status"], "skipped")

    def test_events_persist_and_reload(self):
        rid, res, evs = run("What is section 103 BNS?", Retriever())
        events._runs.pop(rid)                                # simulate a process restart
        again = events.get_run(rid)
        self.assertEqual(len(again.events), len(evs))
        self.assertTrue(again.finished)

    def test_concurrent_runs_do_not_mix(self):
        out = {}

        def go(i):
            out[i] = run("What is section 103 BNS?", Retriever(delay=0.1))

        ts = [threading.Thread(target=go, args=(i,)) for i in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len({v[0] for v in out.values()}), 3)
        for rid, _, evs in out.values():
            self.assertTrue(all(e["run_id"] == rid for e in evs))
            self.assertEqual(evs[-1]["event_type"], "run_completed")


class HumanReviewTests(unittest.TestCase):
    def test_review_holds_run_open_then_finishes_after_decision(self):
        from app.agents import review
        from app.agents.orchestrator import finalize_review
        rid, res, evs = run("What is the punishment for murder under the old IPC?", Retriever(), explain=True)
        self.assertEqual(res["status"], "pending_human_review")
        run_log = events.get_run(rid)
        self.assertEqual(run_log.status, "awaiting_review")
        self.assertFalse(run_log.finished)                     # the stream stays open for the human decision
        last = {}
        for e in evs:
            if e["event_type"] != "handoff":
                last[e["agent_id"]] = e["status"]
        self.assertEqual(last["compliance"], "awaiting_review")
        self.assertEqual(last["explainer"], "waiting")
        review.decide(res["review_id"], "Adv. Test Reviewer", "approve")
        from unittest import mock
        with mock.patch("app.agents.orchestrator.run_explainer", return_value="Simple text. [E1]"):
            finalize_review(res["review_id"])
        after = events.get_run(rid)
        self.assertTrue(after.finished)
        self.assertEqual(after.events[-1]["event_type"], "run_completed")
        self.assertTrue(any(e["agent_id"] == "explainer" and e["event_type"] == "completed" for e in after.events))
        self.assertEqual(after.last_status["compliance"], "completed")


class SseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = FastAPI()
        app.include_router(router)
        cls.client = TestClient(app)

    @staticmethod
    def parse(text):
        out = []
        for block in text.split("\n\n"):
            ev = {}
            for ln in block.splitlines():
                if ln.startswith(":") or ":" not in ln:
                    continue
                k, v = ln.split(":", 1)
                ev[k] = v.strip()
            if ev.get("event"):
                out.append(ev)
        return out

    def test_roster_is_public_and_hides_prompts(self):
        r = self.client.get("/api/agents/roster")
        self.assertEqual(r.status_code, 200)
        ids = {a["id"] for a in r.json()}
        self.assertTrue(set(events.WORKFLOW_AGENTS) <= ids)
        for a in r.json():
            self.assertEqual(set(a), {"id", "name", "role", "kind", "enabled", "model"})
        self.assertTrue(next(a for a in r.json() if a["id"] == "legal_analysis")["model"])

    def test_stream_replays_history_then_ends(self):
        rid, res, evs = run("What is section 103 BNS?", Retriever())
        r = self.client.get(f"/api/agents/runs/{rid}/events")
        self.assertEqual(r.headers["content-type"].split(";")[0], "text/event-stream")
        parsed = self.parse(r.text)
        agent = [p for p in parsed if p["event"] == "agent"]
        self.assertEqual(len(agent), len(evs))
        self.assertEqual([p["event"] for p in parsed if p["event"] != "agent"], ["sync", "end"])
        self.assertEqual(json.loads(agent[0]["data"])["event_type"], "run_started")

    def test_resume_with_last_event_id_has_no_gaps_or_duplicates(self):
        rid, res, evs = run("What is section 103 BNS?", Retriever())
        r = self.client.get(f"/api/agents/runs/{rid}/events", headers={"Last-Event-ID": "5"})
        seqs = [json.loads(p["data"])["seq"] for p in self.parse(r.text) if p["event"] == "agent"]
        self.assertEqual(seqs, list(range(6, len(evs) + 1)))

    def test_start_run_endpoint_and_snapshot(self):
        from app.agents import runner
        import app.agents.orchestrator as orch
        real = orch.run_multi_agent
        # route through the real pipeline but with the scripted LLM and fake retriever
        orch.run_multi_agent = lambda q, **kw: real(q, retriever=Retriever(delay=0.05), llm_fn=llm, **kw)
        try:
            rid = self.client.post("/api/agents/runs", json={"query": "What is section 103 BNS?"}).json()["run_id"]
            for _ in range(100):
                snap = self.client.get(f"/api/agents/runs/{rid}").json()
                if snap["status"] in ("completed", "declined", "failed"):
                    break
                time.sleep(0.1)
        finally:
            orch.run_multi_agent = real
        self.assertEqual(snap["status"], "completed")
        self.assertEqual(snap["result"]["status"], "answered")
        part = self.client.get(f"/api/agents/runs/{rid}?after=3").json()
        self.assertEqual(part["events"][0]["seq"], 4)
        self.assertIn(rid, [r["run_id"] for r in self.client.get("/api/agents/runs").json()])
        self.assertEqual(self.client.get("/api/agents/runs/nope").status_code, 404)
        self.assertEqual(self.client.post("/api/agents/runs", json={"query": " "}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
