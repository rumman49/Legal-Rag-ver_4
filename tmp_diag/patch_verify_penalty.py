def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:80])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


V = 'backend/app/agents/verify.py'
# 1. penalty words are identifiers: a claim may not name a punishment the evidence does not contain
sub(V, '''def _identifier_problems(claim: Claim, full: str) -> List[str]:''', '''_PENALTY_ROOTS = ("death", "life", "imprison", "fine", "rigorous", "transportation", "whipping", "forfeit", "confiscat", "compensation")


def _penalty_problems(claim_text: str, evidence_text: str) -> List[str]:
    """Punishment terms are operative facts, like numbers. 'Punishable with death' cannot rest on a text that never says death,
    however many of the claim's other words the text shares."""
    c, e = claim_text.lower(), evidence_text.lower()
    return [f"penalty term '{r}' is not in the cited evidence" for r in _PENALTY_ROOTS if r in c and r not in e]


def _identifier_problems(claim: Claim, full: str) -> List[str]:''')
sub(V, '''    missing_dur = durations(claim.text) - durations(full)''', '''    out += _penalty_problems(claim.text, full)
    missing_dur = durations(claim.text) - durations(full)''')

# 2. a judgment may legitimately mention a provision: accept it when the judgment's own text names it together with the same Act
sub(V, '''        same_act = [e for e in evidence if needle in e.title.lower()]
        ok = any(str(e.meta.get(kind) or "").lower() == num.lower() for e in same_act) or any(
            re.search(rf"\\b(?:sections?|articles?|s\\.)\\s*{re.escape(num)}\\b", e.text, re.I) for e in same_act)''', '''        same_act = [e for e in evidence if needle in e.title.lower()]
        ok = any(str(e.meta.get(kind) or "").lower() == num.lower() for e in same_act) or any(
            re.search(rf"\\b(?:sections?|articles?|s\\.)\\s*{re.escape(num)}\\b", e.text, re.I) for e in same_act)
        if not ok:
            # a judgment restating "Article 21 of the Constitution" / "section 406 of the IPC": the judgment's own words must pair the
            # provision with the SAME Act (its name, a key word of it, or its initials), so IPC 406 still cannot pass as BNS 406
            words = [w for w in re.findall(r"[a-z]{4,}", needle) if w not in ("code", "india", "indian", "act")]
            initials = "".join(w[0] for w in needle.split() if w not in ("of", "the"))
            alts = "|".join(map(re.escape, words + ([initials] if len(initials) >= 3 else [])))
            ok = any(e.kind == "judgment" and re.search(
                rf"\\b(?:sections?|articles?|s\\.)\\s*{re.escape(num)}\\b[^.]{{0,100}}?\b(?:{alts})\b", e.text, re.I) for e in evidence)''')
print("ok")
