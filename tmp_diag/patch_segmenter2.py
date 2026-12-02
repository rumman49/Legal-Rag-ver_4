def sub(p, a, b, cnt=1):
    s = open(p, encoding='utf-8').read()
    assert a in s, (p, a[:70])
    open(p, 'w', encoding='utf-8').write(s.replace(a, b, cnt))


S = 'backend/app/corpus_build/segmenter.py'
sub(S, '''        header = "\\n".join(lines[:starts[0][0]]).strip()
        if header:
            out.append(Provision(kind="header", heading="Case header", text=header, extra={"role": "header"}))
        for k, (li, no) in enumerate(starts):
            end = starts[k + 1][0] if k + 1 < len(starts) else len(lines)
            body = "\\n".join(lines[li:end]).strip()
            out.append(Provision(kind="para", number=str(no), text=body))''', '''        header = "\\n".join(lines[:starts[0][0]]).strip()
        if len(header) > 3500:
            # Numbering only starts late (or restarts per opinion): most of the text sits before the first numbered
            # paragraph. Keep the opening as the header and cut the rest into sentence-bounded segments ("S<n>"), which
            # are machine segments, not the court's paragraph numbers.
            flat = re.sub(r"\\s+", " ", header)
            cut = flat.find(". ", 600)
            cut = cut + 1 if 0 < cut < 1800 else 900
            out.append(Provision(kind="header", heading="Case header", text=flat[:cut], extra={"role": "header"}))
            for j, piece in enumerate(_sentence_blocks(flat[cut:]), 1):
                out.append(Provision(kind="para", number=f"S{j}", text=piece))
        elif header:
            out.append(Provision(kind="header", heading="Case header", text=header, extra={"role": "header"}))
        for k, (li, no) in enumerate(starts):
            end = starts[k + 1][0] if k + 1 < len(starts) else len(lines)
            body = "\\n".join(lines[li:end]).strip()
            if len(body) > 20000:                     # a "paragraph" this long (modern ones are chunked by the chunker) is several: keep its number on the first piece
                for j, piece in enumerate(_sentence_blocks(body), 1):
                    out.append(Provision(kind="para", number=str(no) if j == 1 else f"{no}.S{j}", text=piece))
            else:
                out.append(Provision(kind="para", number=str(no), text=body))''')
print("ok")
