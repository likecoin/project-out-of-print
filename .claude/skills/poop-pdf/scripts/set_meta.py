#!/usr/bin/env python3
"""Replace all metadata of a PDF with title / author / publisher / keywords.

usage: set_meta.py IN.pdf OUT.pdf --title T --author A [--publisher P] [--keywords K]
Clears the Info dictionary (creator, producer, dates) and any XMP first. PDF Info has no
standard publisher field, so the publisher goes in XMP dc:publisher (what e-book and
library software reads) and in a custom /Publisher Info entry.
"""
import argparse, html, pymupdf as fitz
ap = argparse.ArgumentParser()
ap.add_argument('src'); ap.add_argument('dst')
ap.add_argument('--title', default=''); ap.add_argument('--author', default='')
ap.add_argument('--publisher', default=''); ap.add_argument('--keywords', default='')
A = ap.parse_args()
d = fitz.open(A.src)
d.set_metadata({}); d.del_xml_metadata()
info = {k: v for k, v in (('title', A.title), ('author', A.author), ('keywords', A.keywords)) if v}
d.set_metadata(info)
x = int(d.xref_get_key(-1, 'Info')[1].split()[0])
if A.publisher: d.xref_set_key(x, 'Publisher', fitz.get_pdf_str(A.publisher))
# drop the empty placeholders (Creator, Producer, dates) entirely
keep = [l.strip() for l in d.xref_object(x, compressed=False).splitlines()
        if l.strip().startswith('/') and not l.strip().endswith('null')]
d.update_object(x, '<<' + ' '.join(keep) + '>>')
e = html.escape
li = lambda tag, kind, v: f'   <dc:{tag}><rdf:{kind}><rdf:li>{e(v)}</rdf:li></rdf:{kind}></dc:{tag}>\n' if v else ''
xmp = ('<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>\n<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
       ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
       '  <rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:pdf="http://ns.adobe.com/pdf/1.3/">\n'
       + (f'   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{e(A.title)}</rdf:li></rdf:Alt></dc:title>\n' if A.title else '')
       + li('creator', 'Seq', A.author) + li('publisher', 'Bag', A.publisher) + li('subject', 'Bag', A.keywords)
       + (f'   <pdf:Keywords>{e(A.keywords)}</pdf:Keywords>\n' if A.keywords else '')
       + '  </rdf:Description>\n </rdf:RDF>\n</x:xmpmeta>\n<?xpacket end="w"?>')
d.set_xml_metadata(xmp)
d.save(A.dst, garbage=4, deflate=True, use_objstms=1)
d = fitz.open(A.dst)
print('Info:', d.xref_object(int(d.xref_get_key(-1, 'Info')[1].split()[0]), compressed=False).replace('\n', ' '))
print({k: v for k, v in d.metadata.items() if v})
