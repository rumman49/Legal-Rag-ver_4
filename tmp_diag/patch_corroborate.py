def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


R = 'backend/app/agents/reasoning.py'
sub(R, '''    def _still_contests_answer(o: Objection) -> bool:
        """An objection aimed at a draft claim the verifier already rejected is resolved by that rejection.
        With no rejection, or when it still overlaps a verified claim (>= 50% of its content words), it stands."""
        ow = _content_words(o.issue)
        overlaps = any(ow and (len(ow & _content_words(v.claim.text)) >= 3
                               or len(ow & _content_words(v.claim.text)) / len(ow) >= 0.5) for v in verified)
        if _SUPPORT_DISPUTE.search(o.issue) and overlaps:
            return False        # "not supported by the evidence": that is exactly what the deterministic checker decides
        if not rejected:
            return True
        return overlaps''', '''    def _overlap(o: Objection, text: str) -> bool:
        ow, cw = _content_words(o.issue), _content_words(text)
        return bool(ow) and (len(ow & cw) >= 3 or len(ow & cw) / len(ow) >= 0.5)

    def _still_contests_answer(o: Objection) -> bool:
        """CORROBORATED-OBJECTION RULE. A model's "high" objection holds the answer for a lawyer only when a deterministic
        check backs it; otherwise it is recorded as a flag. Corroboration means one of:
          1. conflicting or mixed authorities were detected;
          2. the answer rests on law recorded as repealed/historical;
          3. the objection targets a claim the checker could only verify weakly (no quote match and coverage < 75%),
             or a claim it held back as needing further verification;
          4. it is about an exception/proviso/limitation AND the evidence really contains such language that the
             targeted claim does not carry.
        'Not supported by the evidence' disputes of a strongly verified claim are the checker's job and never hold."""
        if conflicts or status_notes:
            return True
        if any(v.status == "needs_check" and _overlap(o, v.claim.text) for v in rejected):
            return True
        targets = [v for v in verified if _overlap(o, v.claim.text)]
        if any("quote" not in v.basis and v.coverage < 0.75 for v in targets):
            return True
        if _EXCEPTION_OBJ.search(o.issue) and any(
                _EXCEPTION_TEXT.search(e.text) and not _EXCEPTION_TEXT.search(v.claim.text)
                for e in used for v in targets):
            return True
        return False''')
sub(R, '''_SUPPORT_DISPUTE = re.compile(''', '''_EXCEPTION_OBJ = re.compile(r"\\b(exception|exceptions|proviso|provisos|unless|except|limitation|limitations|condition|conditions|"
                            r"qualif\\w+|does not account|ignores?|omit\\w*)\\b", re.I)
_EXCEPTION_TEXT = re.compile(r"\\b(provided that|provided further|except|unless|exception|notwithstanding|subject to)\\b", re.I)
_SUPPORT_DISPUTE = re.compile(''')
sub(R, '''        elif o.severity == "high" and used_ids & set(o.evidence_ids):
            flags.append(f"Opposing counsel disputed support for a claim; the citation checker verified it against the "
                         f"source text: {o.issue[:120]}")''', '''        elif o.severity == "high" and used_ids & set(o.evidence_ids):
            flags.append(f"Uncorroborated objection (no deterministic check backs it, so it does not hold the answer): "
                         f"{o.issue[:120]}")''')
print("ok")
