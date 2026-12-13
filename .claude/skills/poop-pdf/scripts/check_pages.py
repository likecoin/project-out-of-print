#!/usr/bin/env python3
"""Check a cleaned book PDF for missing pages, pages out of order, and pages too poor
to read; optionally write a reordered copy.

usage: check_pages.py BOOK.pdf [--lang chi_tra] [--jobs N] [--skip 1,2]
       check_pages.py BOOK.pdf --apply-order 1-20,22,21,23-180 OUT.pdf
Page order: the printed page number is read from the top and bottom bands of every page
(digits-only OCR). Body pages normally sit at a constant offset (PDF page - printed page).
A lasting change in the offset means printed pages are missing or repeated; a page whose
number belongs a few places away is misplaced. Unnumbered pages (part openers, blank
versos, front matter) are listed for a visual check. Legibility: per-page OCR confidence
and stroke sharpness; outliers are listed for a visual check.
"""
import argparse, collections, csv, io, re, subprocess, tempfile
from concurrent.futures import ThreadPoolExecutor
import numpy as np, cv2, pymupdf as fitz

ap = argparse.ArgumentParser()
ap.add_argument('pdf'); ap.add_argument('--lang', default='chi_tra')
ap.add_argument('--jobs', type=int, default=2)
ap.add_argument('--skip', default='', help='1-based pages to leave out of the legibility check, e.g. the cover pages')
ap.add_argument('--apply-order', nargs=2, metavar=('ORDER', 'OUT'),
                help='1-based page list such as 1-20,22,21,23-180, and the output PDF')
A = ap.parse_args()
d = fitz.open(A.pdf)

if A.apply_order:
    order = []
    for part in A.apply_order[0].split(','):
        a, _, b = part.partition('-'); order += list(range(int(a), int(b or a) + 1))
    if sorted(order) != list(range(1, len(d) + 1)):
        raise SystemExit(f'order must list every page 1-{len(d)} exactly once')
    d.select([n - 1 for n in order]); d.save(A.apply_order[1], garbage=3, deflate=True)
    print('saved', A.apply_order[1]); raise SystemExit

T = tempfile.mkdtemp()
def footer(i):
    p = d[i]; r = p.rect; nums = []
    for k, clip in enumerate((fitz.Rect(0, r.height * .86, r.width, r.height), fitz.Rect(0, 0, r.width, r.height * .11))):
        fn = f'{T}/f{i}_{k}.png'; p.get_pixmap(dpi=400, clip=clip, colorspace=fitz.csGRAY).save(fn)
        o = subprocess.run(['tesseract', fn, '-', '--psm', '11', '-c', 'tessedit_char_whitelist=0123456789'],
                           capture_output=True, text=True).stdout
        nums += [int(x) for x in re.findall(r'\d+', o) if len(x) <= 3]
    return nums
def legib(i):
    pix = d[i].get_pixmap(dpi=300, colorspace=fitz.csGRAY)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w); fn = f'{T}/p{i}.png'; cv2.imwrite(fn, a)
    g = np.hypot(cv2.Sobel(a, cv2.CV_32F, 1, 0), cv2.Sobel(a, cv2.CV_32F, 0, 1)); edge = g > 40
    o = subprocess.run(['tesseract', fn, '-', '-l', A.lang, '--psm', '3', 'tsv'], capture_output=True, text=True).stdout
    c = [float(r['conf']) for r in csv.DictReader(io.StringIO(o), delimiter='\t', quoting=csv.QUOTE_NONE)
         if r['level'] == '5' and (r.get('text') or '').strip() and float(r['conf']) >= 0]
    # scanner streaks: long horizontal grey bars smeared across the text
    h, w = a.shape; inner = (a[int(h * .05):int(h * .85), int(w * .05):int(w * .95)] < 238).astype(np.uint8)
    bars = cv2.morphologyEx(inner, cv2.MORPH_OPEN, np.ones((1, int(w * .2)), np.uint8))
    return dict(words=len(c), conf=float(np.mean(c)) if c else 0.0,
                sharp=float(g[edge].mean()) if edge.any() else 0.0, ink=float((a < 128).mean()),
                streak=int((bars.sum(1) > 0).sum() * 100 / pix.height))
import json, os
cache = A.pdf + '.check.json'   # OCR results are kept, so a rerun of the analysis is instant
if os.path.exists(cache) and os.path.getmtime(cache) > os.path.getmtime(A.pdf):
    F, L = json.load(open(cache))
else:
    with ThreadPoolExecutor(A.jobs) as ex:
        F = list(ex.map(footer, range(len(d)))); L = list(ex.map(legib, range(len(d))))
    json.dump([F, L], open(cache, 'w'))

# --- page order ---
# Read a printed number on a page only when at least two pages within 3 either side
# agree with it (same PDF-page minus printed-page offset), so OCR slips are ignored.
# Pages in agreeing runs get their printed number; pages between runs that carry a
# readable number fitting the printed gap they sit in get that number (single pages
# out of place); unnumbered pages stay attached to the page before them. Sorting by
# printed number gives the order; gaps in the numbers are missing pages.
n = len(d)
SKIP = {int(x) - 1 for x in A.skip.split(',') if x.strip()}
cand = [{x for x in set(ns) if 0 < x < 1000} if i not in SKIP else set() for i, ns in enumerate(F)]
num = [None] * n
for i in range(n):
    sup = {x: sum(1 for j in range(max(0, i - 3), min(n, i + 4)) if j != i and x + (j - i) in cand[j]) for x in cand[i]}
    good = [x for x, k in sup.items() if k >= 2]
    if good: num[i] = max(good, key=lambda x: sup[x])
# keep only runs: at least 3 pages with the same offset, each within 3 pages of the
# next (a contents page lists page numbers too; those never form such a run)
byoff = collections.defaultdict(list)
for i in range(n):
    if num[i] is not None: byoff[i - num[i]].append(i)
for o, idx in byoff.items():
    run = [idx[0]]
    for a_, b_ in zip(idx, idx[1:] + [None]):
        if b_ is not None and b_ - a_ <= 3: run.append(b_); continue
        if len(run) < 3:
            for j in run: num[j] = None
        run = [b_] if b_ is not None else []
known = [i for i in range(n) if num[i] is not None]
for i in range(n):   # single pages out of place: a number that fits the gap between known neighbours
    if num[i] is not None or not cand[i]: continue
    prev = max([j for j in known if j < i], default=None); nxt = min([j for j in known if j > i], default=None)
    if prev is None or nxt is None: continue   # front and back matter: no numbers to trust
    lo_, hi_ = num[prev], num[nxt]
    # the gap may be a misplaced block: allow numbers between the surrounding printed numbers
    fit = [x for x in cand[i] if min(lo_, hi_) < x < max(lo_, hi_) and x not in num]
    if len(fit) == 1: num[i] = fit[0]
first = next((i for i in range(n) if num[i] is not None), n)
key = [None] * n
for i in range(n):
    if i in SKIP: continue
    if num[i] is not None: key[i] = num[i]
    elif i < first: key[i] = -1000 + i           # front matter keeps its place
    else:
        j = max(j for j in range(i) if key[j] is not None)
        key[i] = key[j] + .001                    # unnumbered page follows the page before it
front_skip = [i for i in sorted(SKIP) if i < n // 2]; back_skip = [i for i in sorted(SKIP) if i >= n // 2]
order = [i + 1 for i in front_skip] + [i + 1 for i in sorted((i for i in range(n) if key[i] is not None), key=lambda i: key[i])] + [i + 1 for i in back_skip]
nums_in_order = [(p, num[p - 1]) for p in order if num[p - 1] is not None]
offsets = collections.Counter(p - x for p, x in nums_in_order)
print(f'most pages: PDF page = printed page {offsets.most_common(1)[0][0]:+d}' if offsets else 'no page numbers read')
moved = [p for k, p in enumerate(order) if p != k + 1]
if moved:
    runs, s0 = [], None
    for k, p in enumerate(order):
        if s0 is None: s0 = p
        if k + 1 == len(order) or order[k + 1] != p + 1: runs.append(f'{s0}-{p}' if p != s0 else f'{s0}'); s0 = None
    print(f'MISPLACED: {len(moved)} pages out of order. suggested order (look, then pass to --apply-order): ' + ','.join(runs))
pos = {p: k for k, p in enumerate(order)}
unread_all = [i + 1 for i in range(n) if num[i] is None and i not in SKIP]
for (p1, x1), (p2, x2) in zip(nums_in_order, nums_in_order[1:]):
    between = pos[p2] - pos[p1] - 1            # unnumbered pages sitting between them
    if x2 - x1 - 1 > between:
        near = [q for q in unread_all if min(abs(q - p1), abs(q - p2)) <= 3 and q not in (p1, p2)]
        print(f'MISSING? printed {x1 + 1}' + (f'-{x2 - 1}' if x2 - x1 > 2 else '') + f' not found (between PDF pages {p1} and {p2}).'
              + (f' Unnumbered pages near there: {" ".join(map(str, near))}; look whether they are these pages before asking for a rescan.' if near else ' No unnumbered pages near there: they are missing.'))
    elif x2 <= x1:
        print(f'EXTRA: printed {x2} appears again after {x1} (PDF page {p2})')
unread = [i + 1 for i in range(n) if num[i] is None and i not in SKIP]
print('pages with no usable page number (front matter, part openers, blank versos; check by eye): ' + ' '.join(map(str, unread)))
print(f'last printed page found: {max((x for x in num if x), default=0)}; check it against the contents and the last chapter')

# --- legibility ---
text = [i for i in range(n) if L[i]['words'] >= 30 and i not in SKIP]
conf = np.array([L[i]['conf'] for i in text]); sharp = np.array([L[i]['sharp'] for i in text])
print(f'OCR confidence on {len(text)} text pages: median {np.median(conf):.1f}, 5th pct {np.percentile(conf, 5):.1f}')
weak = [i for i in text if L[i]['conf'] < min(75, np.median(conf) - 15) or L[i]['sharp'] < .6 * np.median(sharp)]
print('possibly unreadable (check by eye; tables and non-Chinese text also score low): ' +
      (' '.join(f"{i+1}(conf {L[i]['conf']:.0f}, sharp {L[i]['sharp']:.0f})" for i in weak) or 'none'))
streaky = [i for i in range(n) if L[i].get('streak', 0) > 8 // 3 and i not in SKIP]
print('scanner streaks (look: if they cross text, ask for a rescan): ' +
      (' '.join(f"{i+1}({L[i]['streak']})" for i in streaky) or 'none'))
sparse = [i for i in range(n) if L[i]['words'] < 30 and i not in SKIP]
print('near-empty pages (blank versos, openers, photos, or a washed-out scan; check by eye): ' +
      ' '.join(f"{i+1}(ink {L[i]['ink']:.3f})" for i in sparse))
