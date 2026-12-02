import re


def cut_method(path, name):
    s = open(path, encoding='utf-8').read()
    m = re.search(r"\n    def " + name + r"\(.*?(?=\n    def |\n\nclass |\n\n\nclass |\Z)", s, re.S)
    assert m, name
    s = s[:m.start()] + s[m.end():]
    open(path, 'w', encoding='utf-8').write(s)


V = 'backend/tests/test_verifier_regressions.py'
cut_method(V, 'test_high_objection_reviewed_only_when_tied_to_used_evidence')
cut_method(V, 'test_objection_to_a_rejected_draft_claim_is_resolved_by_the_rejection')
L = 'backend/tests/test_live_execution_and_legal.py'
cut_method(L, 'test_support_dispute_by_the_model_does_not_override_the_checker_but_exceptions_still_do')

s = open(L, encoding='utf-8').read()
s += '''

class CorroboratedObjectionTests(unittest.TestCase):
    """A model's high-severity objection holds the answer only when a deterministic check backs it."""

    PROVISO = THEFT + " Provided that nothing in this section applies to a person acting in good faith."

    def setUp(self):
        from app.agents.schemas import Objection
        self.Objection = Objection
        self.plan = {"old_law": False, "historical": False, "personal_advice": False, "personal_context": False}

    def build(self, evidence_text, claim_text, evidence_ids=("E1",)):
        s = store(bns(evidence_text))
        ok, bad = verify_claims([Claim(text=claim_text, evidence_ids=list(evidence_ids))], s.items)
        return s, ok, bad

    def comp(self, s, ok, bad, objs, conflicts=(), status=()):
        return run_compliance(self.plan, ok, bad, s.items, objs, list(status), list(conflicts), [], False)

    def obj(self, text):
        return self.Objection(issue=text, severity="high", evidence_ids=["E1"])

    def test_uncorroborated_objection_never_holds_a_strongly_verified_answer(self):
        s, ok, bad = self.build(THEFT, "Whoever commits theft shall be punished with imprisonment of either description for a term which may extend to three years")
        c = self.comp(s, ok, bad, [self.obj("The claim about theft imprisonment of three years is wrong and misleading")])
        self.assertFalse(c["requires_human_review"])
        self.assertTrue(any("Uncorroborated objection" in f for f in c["flags"]))

    def test_support_dispute_of_a_verified_claim_does_not_hold(self):
        s, ok, bad = self.build(THEFT, "Theft is punishable with imprisonment up to three years")
        self.assertFalse(self.comp(s, ok, bad, [self.obj("The claim on theft imprisonment up to three years is not supported by the evidence")])["requires_human_review"])

    def test_exception_objection_is_corroborated_when_the_evidence_has_the_exception_the_claim_omits(self):
        s, ok, bad = self.build(self.PROVISO, "Theft is punishable with imprisonment up to three years")
        c = self.comp(s, ok, bad, [self.obj("The theft imprisonment claim ignores the exception for good faith")])
        self.assertTrue(c["requires_human_review"])

    def test_exception_objection_is_not_corroborated_when_the_evidence_has_no_exception(self):
        s, ok, bad = self.build(THEFT, "Theft is punishable with imprisonment up to three years")
        c = self.comp(s, ok, bad, [self.obj("The theft imprisonment claim ignores the exception for repeat offenders")])
        self.assertFalse(c["requires_human_review"])

    def test_exception_objection_not_corroborated_when_the_claim_itself_carries_the_proviso(self):
        s, ok, bad = self.build(self.PROVISO, "Theft is punishable with imprisonment up to three years, provided that it is not done in good faith")
        c = self.comp(s, ok, bad, [self.obj("The theft imprisonment claim ignores the exception for good faith")])
        self.assertFalse(c["requires_human_review"])

    def test_weakly_verified_target_corroborates(self):
        s, ok, bad = self.build(THEFT, "Theft is dishonestly taking movable property and is punished by imprisonment of three years or fine perhaps")
        if ok and ok[0].coverage < 0.75 and "quote" not in ok[0].basis:
            self.assertTrue(self.comp(s, ok, bad, [self.obj("The theft imprisonment dishonestly taking property claim is overstated")])["requires_human_review"])

    def test_claim_held_back_as_needs_check_corroborates(self):
        s = store(bns(THEFT))
        good, _ = verify_claims([Claim(text="Theft is punishable with imprisonment up to three years", evidence_ids=["E1"])], s.items)
        _, held = verify_claims([Claim(text="Theft is not punishable with imprisonment of either description", evidence_ids=["E1"])], s.items)
        self.assertEqual(held[0].status, "needs_check")
        c = run_compliance(self.plan, good, held, s.items, [self.obj("Theft not punishable with imprisonment of either description is contradicted")], [], [], [], False)
        self.assertTrue(c["requires_human_review"])

    def test_conflicts_or_repealed_law_corroborate(self):
        s, ok, bad = self.build(THEFT, "Theft is punishable with imprisonment up to three years")
        o = self.obj("A vague high severity concern about the answer")
        self.assertTrue(self.comp(s, ok, bad, [o], conflicts=["Two different texts were retrieved for X"])["requires_human_review"])
        self.assertTrue(self.comp(s, ok, bad, [o], status=["E1 is repealed"])["requires_human_review"])

    def test_duplicate_objections_count_once_and_objection_to_other_evidence_is_ignored(self):
        s, ok, bad = self.build(self.PROVISO, "Theft is punishable with imprisonment up to three years")
        o = self.obj("The theft imprisonment claim ignores the exception for good faith")
        c = self.comp(s, ok, bad, [o, o, o])
        self.assertEqual(sum(r.startswith("Unresolved") for r in c["review_reasons"]), 1)
        other = self.Objection(issue="The theft imprisonment claim ignores the exception for good faith", severity="high", evidence_ids=["E9"])
        self.assertFalse(self.comp(s, ok, bad, [other])["requires_human_review"])

    def test_mandatory_reviews_are_unchanged(self):
        s, ok, bad = self.build(THEFT, "Theft is punishable with imprisonment up to three years")
        self.plan["personal_advice"] = True
        self.assertTrue(self.comp(s, ok, bad, [])["requires_human_review"])
        self.plan.update(personal_advice=False, old_law=True)
        s.items[0].title = "Bharatiya Nyaya Sanhita, 2023"
        self.assertTrue(self.comp(s, ok, bad, [])["requires_human_review"])
'''
open(L, 'w', encoding='utf-8').write(s)
print("done")
