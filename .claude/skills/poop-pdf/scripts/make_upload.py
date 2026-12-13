#!/usr/bin/env python3
"""Write a one-row bookstore bulk-upload CSV for a cleaned book PDF, plus its cover image.

usage: make_upload.py BOOK.pdf FIELDS.json OUT_DIR [--template TEMPLATE.csv]
FIELDS.json holds the book's values keyed by template column (book_title, author_name,
book_description_full, ...). Store defaults below are filled in unless FIELDS.json sets
them. The front cover (page 1) is saved as '<book_title>-cover.jpg' and both file names
are written into the CSV, so the CSV, cover and PDF can be uploaded together.
"""
import argparse, csv, json, os, re, shutil, pymupdf as fitz

COLUMNS = ('book_title,book_description,book_description_full,author_name,author_description,'
           'publisher,publisher_description,isbn,publish_date,list_price,list_price_hkd,'
           'list_price_twd,tags,cover_image_filename,pdf_filename,epub_filename,edition_name,'
           'edition_description,auto_deliver,auto_memo,enable_drm,enable_tts,tts_library_only,'
           'enable_library,enable_preview,preview_percentage,is_liker_land_art,is_public_domain,'
           'has_ai_generated_content,language').split(',')
DEFAULTS = {'list_price': '4.99', 'edition_name': '電子版', 'enable_drm': 'false',
            'enable_tts': 'false', 'enable_preview': 'true', 'preview_percentage': '10',   # read-aloud off: OCR errors make it sound terrible
            'language': 'zh-Hant'}

def isbn13(raw):
    """Accept ISBN-10 or -13 (with or without hyphens); return ISBN-13, checking digits."""
    d = re.sub(r'[^0-9Xx]', '', raw).upper()
    if len(d) == 10:
        s = sum((10 - i) * (10 if c == 'X' else int(c)) for i, c in enumerate(d))
        if s % 11: raise SystemExit(f'ISBN-10 {raw} fails its check digit: re-read it from the page image')
        core = '978' + d[:9]
    elif len(d) == 13:
        core = d[:12]
    else:
        raise SystemExit(f'not an ISBN: {raw}')
    chk = (10 - sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(core)) % 10) % 10
    if len(d) == 13 and int(d[12]) != chk: raise SystemExit(f'ISBN-13 {raw} fails its check digit')
    groups = raw.strip().split('-')   # keep the printed hyphen grouping when there is one
    if len(d) == 10 and len(groups) == 4: return '-'.join(['978'] + groups[:3] + [str(chk)])
    if len(d) == 13 and len(groups) == 5: return '-'.join(groups[:4] + [str(chk)])
    return core + str(chk)

ap = argparse.ArgumentParser()
ap.add_argument('pdf'); ap.add_argument('fields'); ap.add_argument('out_dir')
ap.add_argument('--template', help="the store's template CSV; its header row is used as is")
A = ap.parse_args()
cols = COLUMNS
if A.template:
    with open(A.template, encoding='utf-8-sig') as fh: cols = next(csv.reader(fh))
F = json.load(open(A.fields, encoding='utf-8'))
row = {c: '' for c in cols}; row.update(DEFAULTS); row.update(F)
if row.get('isbn'): row['isbn'] = isbn13(row['isbn'])
os.makedirs(A.out_dir, exist_ok=True)
title = row['book_title']
cover = f'{title}-cover.jpg'
row['cover_image_filename'] = cover
row['pdf_filename'] = os.path.basename(A.pdf)
d = fitz.open(A.pdf)
d[0].get_pixmap(dpi=300).save(os.path.join(A.out_dir, cover), jpg_quality=90)
if os.path.abspath(os.path.dirname(A.pdf)) != os.path.abspath(A.out_dir):
    shutil.copy(A.pdf, os.path.join(A.out_dir, row['pdf_filename']))
unknown = set(row) - set(cols)
if unknown: raise SystemExit(f'not template columns: {sorted(unknown)}')
out = os.path.join(A.out_dir, f'{title}-bulk-upload.csv')
with open(out, 'w', encoding='utf-8-sig', newline='') as fh:   # BOM so Excel shows Chinese
    w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerow(row)
back = next(csv.DictReader(open(out, encoding='utf-8-sig')))
for k in ('cover_image_filename', 'pdf_filename'):
    assert os.path.exists(os.path.join(A.out_dir, back[k])), f'{k} {back[k]} missing'
print(out); print({k: (v if len(v) < 40 else v[:40] + '…') for k, v in back.items() if v})
