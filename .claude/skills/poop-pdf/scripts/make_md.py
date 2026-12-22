#!/usr/bin/env python3
"""
make_md: write a book PDF's text layer as a page-by-page .md with real paragraphs.

Needs: pip install pymupdf

usage: make_md.py IN.pdf OUT.md [--title 書名] [--keep-heads]

Lines that end only because the printed line was full are joined into one paragraph. Paragraph and section
breaks, headings, bylines, lists and verse keep their own lines. Horizontal and vertical (竪排) pages both work.
Every page starts with '## PDF page N'. A paragraph that runs over a page break has no blank line around that
heading; anywhere else there is one.

Page numbers and running heads are left out and listed on screen (--keep-heads keeps them). Before writing, the
script checks that no other character was lost, added or changed, and stops if one was. The PDF is not touched.
"""
import argparse, collections, difflib, re, statistics as st, sys
import pymupdf as fitz

LATIN = r'[A-Za-z0-9À-ɏ]'
CJK = r'[㐀-鿿]'
NUMBER = re.compile(r'[\s\-–—·•.|]*(\d{1,3}|[ivxlc]{1,7})[\s\-–—·•.|]*', re.I)
CJK_NUMBER = re.compile(r'[\s·•.]*[〇○零一二三四五六七八九十百]{1,5}[\s·•.]*')
LIST_ITEM = re.compile(r'\s*([（(]?[0-9一二三四五六七八九十]{1,3}[)）.、．]|P\.?\d{1,3}(?!\d)|[•●■◆▪※*]|[-–] )')
SENTENCE_END = re.compile(r'[。！？!?.：:；;…」』）)”"’\']$')
PAGE_END = re.compile(r'[。！？!?.…」』）)”"]$')

def key(t): return re.sub(r'[\W\d_]', '', t)
def squeeze(t): return re.sub(r'\s', '', t)

class Line:
    """One text line. (x0, y0)-(x1, y1) is where it sits in reading direction: on a vertical page x runs down
    the column and y runs from the right edge to the left, so both kinds of page read alike."""
    def __init__(self, text, box, vertical, W, H):
        x0, y0, x1, y1 = box
        self.t, self.v = text, vertical
        if vertical:
            self.x0, self.y0, self.x1, self.y1 = y0, W - x1, y1, W - x0
            self.edge = self.low = x1 < .12 * W or x0 > .88 * W
        else:
            self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
            self.edge = y1 < .16 * H or y0 > .88 * H        # where a running head can be
            self.low = self.edge or y0 > .82 * H            # where a page number can be
        self.h = self.y1 - self.y0

def read_pages(doc):
    pages = []
    for p in doc:
        W, H, lines = p.rect.width, p.rect.height, []
        for b in p.get_text('dict')['blocks']:
            for l in b.get('lines', []):
                t = ''.join(s['text'] for s in l['spans']).strip()
                if not t: continue
                x0, y0, x1, y1 = l['bbox']
                v = abs(l['dir'][1]) > .5 or (y1 - y0 > 2.5 * (x1 - x0) and len(t) > 2)
                lines.append(Line(t, l['bbox'], v, W, H))
        pages.append(lines)
    return pages

def drop_heads(pages, body_h):
    """Take page numbers and running heads off every page. Returns what was dropped, with counts."""
    dropped = collections.Counter()
    # A running head is the outermost line at an edge, and comes back at the same place on three or more pages.
    outer = []
    for i, lines in enumerate(pages):
        for v in (False, True):
            text = [l for l in lines if l.v == v and not NUMBER.fullmatch(l.t)]
            if not text: continue
            top, bottom = min(l.y0 for l in text), max(l.y1 for l in text)
            outer += [(i, l) for l in text if l.edge and len(key(l.t)) > 1 and (l.y0 <= top + 3 or l.y1 >= bottom - 3)]
    seen_at = collections.defaultdict(list)
    for i, l in outer: seen_at[key(l.t)].append((i, l))
    def alike(a, b):                                       # the same head with an OCR slip or two
        if a == b: return True
        if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 2: return False
        m = difflib.SequenceMatcher(None, a, b)
        return m.quick_ratio() >= .7 and m.ratio() >= .7
    for k, found in seen_at.items():
        same = [x for k2, f2 in seen_at.items() if alike(k, k2) for x in f2]
        for n, (i, l) in enumerate(found):
            near = {j for j, m in same if m.v == l.v and (abs(m.x0 - l.x0) if l.v else abs(m.y0 - l.y0)) < 20}
            if len(near) >= 3 and (l.h < body_h * 1.35 or n):    # large print: the first one may be the chapter title
                pages[i].remove(l); dropped[re.sub(r'\d', '', l.t).strip()] += 1
    # A page number is a lone number beyond all other text, or one that follows the book's own numbering.
    shift = collections.Counter(int(m[1]) - i for i, lines in enumerate(pages) for l in lines
                                if l.low and (m := NUMBER.fullmatch(l.t)) and m[1].isdigit())
    shift = {s for s, n in shift.items() if n >= 3}
    for i, lines in enumerate(pages):
        vertical = is_vertical(lines)
        numbers = [l for l in lines if l.low and l.h < body_h * 1.8 and (NUMBER.fullmatch(l.t) or vertical and CJK_NUMBER.fullmatch(l.t))]
        for l in numbers:
            m = NUMBER.fullmatch(l.t)
            rest = [q for q in lines if q not in numbers and q.v == l.v]
            outside = not rest or l.y1 <= min(q.y0 for q in rest) + 2 or l.y0 >= max(q.y1 for q in rest) - 2
            if outside or m and m[1].isdigit() and int(m[1]) - i in shift:
                lines.remove(l); dropped['(page number)'] += 1
    return dropped

def is_vertical(lines):
    v = sum(len(l.t) for l in lines if l.v)
    return v > sum(len(l.t) for l in lines) / 2

def merge_pieces(lines):
    """OCR sometimes cuts one printed line into two boxes with hardly any gap: make them one line again."""
    lines, out = list(lines), []
    for j in range(len(lines) - 1):                        # right piece listed first
        a, b = lines[j], lines[j + 1]
        if abs(a.y0 - b.y0) < a.h * .4 and b.x1 <= a.x0 + a.h * .3: lines[j], lines[j + 1] = b, a
    for l in lines:
        p = out[-1] if out else None
        if p and p.v == l.v and abs(l.y0 - p.y0) < p.h * .4 and abs(l.h - p.h) < p.h * .4 and -.3 * p.h < l.x0 - p.x1 < p.h:
            label = not re.search(CJK, p.t) and l.x0 - p.x1 > p.h * .3      # '1 - 10  人生如戲'
            p.t = p.t + ' ' + l.t if label else glue(p.t, l.t); p.x1 = l.x1; p.y1 = max(p.y1, l.y1)
        else: out.append(l)
    return out

def split_columns(lines, body_h):
    """Side-by-side columns (or, on a vertical page, bands one above the other), in reading order. Lines that run
    across the gutter, such as a headline, stay between what is above and what is below them."""
    lo, hi, best = min(l.x0 for l in lines), max(l.x1 for l in lines), None
    width = lambda c: st.median(l.x1 - l.x0 for l in c)
    for x in range(int(lo), int(hi), 2) if len(lines) >= 6 else ():
        a = [l for l in lines if l.x1 <= x + 1]; b = [l for l in lines if l.x0 >= x - 1]
        cross = len(lines) - len(a) - len(b)
        if len(a) < 3 or len(b) < 3 or cross > .4 * len(lines) or best and cross >= best[0]: continue
        if min(width(a), width(b)) < 1.8 * body_h: continue
        if any(sum(not key(l.t) for l in c) > len(c) / 3 for c in (a, b)): continue    # page numbers in a contents list
        a0, a1, b0, b1 = min(l.y0 for l in a), max(l.y1 for l in a), min(l.y0 for l in b), max(l.y1 for l in b)
        if min(a1, b1) - max(a0, b0) <= 3 * body_h: continue
        if sum(b0 < l.y0 < b1 for l in a) < 3 or sum(a0 < l.y0 < a1 for l in b) < 3: continue
        best = (cross, x)
    if not best: return [lines]
    x, cols, a, b, over = best[1], [], [], [], []
    def flush():
        sides = [c for c in (a, b) if c]
        if len(sides) == 2 and abs(st.median(l.h for l in a) - st.median(l.h for l in b)) > .12 * body_h:
            sides.sort(key=lambda c: abs(st.median(l.h for l in c) - body_h))      # the body before a side note
        for c in sides: cols.extend(split_columns(list(c), body_h))
        a.clear(); b.clear()
    for l in sorted(lines, key=lambda l: l.y0):
        side = a if l.x1 <= x + 1 else b if l.x0 >= x - 1 else None
        if side is None:
            if a or b: flush()
            over.append(l)
        else:
            if over: cols.append(over); over = []
            side.append(l)
    flush()
    return cols + ([over] if over else [])

def few_lines(col, body_h, measure):
    """Groups for a page with too little text to show its own margins: a line is joined to the next only when it
    is as long as the book's full lines."""
    groups = []
    for l in col:
        p = groups[-1][-1] if groups else None
        if (p and p.x1 - p.x0 >= measure - body_h * 1.6 and l.h < body_h * 1.35 and p.h < body_h * 1.35
                and 0 < l.y0 - p.y0 < body_h * 2.5 and l.x0 < p.x0 + body_h * .8 and not LIST_ITEM.match(l.t)): groups[-1].append(l)
        else: groups.append([l])
    return groups

def paragraphs(col, body_h, measure):
    """Group one column's lines into paragraphs. Returns (groups, (first line starts flush, last line is full))."""
    body = [l for l in col if l.h < body_h * 1.5 and l.x1 - l.x0 > 6 * body_h]
    if len(body) < 3:                                      # a narrow side note, when its lines share a left edge
        narrow = [l for l in col if l.h < body_h * 1.35 and len(l.t) >= 5]
        if len(narrow) >= 4:
            if collections.Counter(round(l.x0 / 4) for l in narrow).most_common(1)[0][1] >= .6 * len(narrow): body = narrow
    if len(body) < 3:                                      # title page, contents, captions, end of a chapter
        full = [l.x1 - l.x0 >= measure - body_h * 1.6 and l.h < body_h * 1.35 for l in (col[0], col[-1])]
        return few_lines(col, body_h, measure), (full[0], full[1] and not PAGE_END.search(col[-1].t))
    h = st.median(l.h for l in body)
    left = collections.Counter(round(l.x0 / 3) for l in body).most_common(1)[0][0] * 3
    left = min([l.x0 for l in body if abs(l.x0 - left) <= 4] or [left])
    right = sorted(l.x1 for l in body)[-max(1, len(body) // 4)]
    pitch = sorted(b.y0 - a.y0 for a, b in zip(body, body[1:]) if 0 < b.y0 - a.y0 < 4 * h)
    pitch = pitch[len(pitch) // 3] if pitch else h * 1.5
    def right_edge(j):                                     # nearer than `right` for text beside a picture
        a = b = j
        near = lambda p, q: abs(p.x0 - col[j].x0) < h * .5 and 0 < q < pitch * 1.32
        while a > 0 and near(col[a - 1], col[a].y0 - col[a - 1].y0): a -= 1
        while b < len(col) - 1 and near(col[b + 1], col[b + 1].y0 - col[b].y0): b += 1
        first = col[a - 1] if a > 0 else None              # the block's own indented first line
        if first and 1.2 * h < first.x0 - col[a].x0 < 2.8 * h and 0 < col[a].y0 - first.y0 < pitch * 1.32 and len(re.findall(CJK, first.t)) >= 8 and len(first.t) >= 10:
            return min(right, max(l.x1 for l in col[a - 1:b + 1]))
        run = sorted(l.x1 for l in col[a:b + 1] if len(l.t) >= 5)
        if len(run) < 3: return right
        return run[-2] if sum(x > run[-2] - h * 1.3 for x in run) >= max(3, .6 * len(run)) else right
    groups, cur, prev = [], None, None
    for j, l in enumerate(col):
        big = l.h > h * 1.35
        new = cur is None or big
        if not new:
            gap, ended = l.y0 - prev.y0, bool(SENTENCE_END.search(prev.t))
            full = prev.x1 >= min(right, right_edge(j - 1), right_edge(j)) - h * 1.6
            if gap > pitch * (1.2 if ended else 1.4) or gap < -h or not full: new = True
            elif not ended and gap > 0: new = False        # a full line that stops in mid-sentence
            else:
                indented = l.x0 > left + h * .8
                hanging = abs(l.x0 - prev.x0) < h * .5 and len(cur) > 1 or len(cur) == 1 and LIST_ITEM.match(cur[0].t)
                outdented = prev.x0 >= left - h * .5 and l.x0 < left - h
                new = outdented or bool(LIST_ITEM.match(l.t)) or indented and not hanging
        if new: cur = [l]; groups.append(cur)
        else: cur.append(l)
        prev = l
        if big: cur = prev = None
    a, z = col[0], col[-1]
    return groups, (a.x0 <= left + h * .8 and a.h <= h * 1.35, z.x1 >= right - h * 1.6 and not PAGE_END.search(z.t))

def glue(s, t):
    """Join two printed lines: a space between Latin words, nothing between CJK characters."""
    space = re.match(LATIN + r'|["“‘(&]', t) and re.search(LATIN + r'$|[,.;:!?)"”’&]$', s)
    return s + (' ' if space else '') + t

class Hyphens:
    """Decides whether a hyphen at the end of an English line belongs to the word."""
    KEEP = re.compile(r'(?i)\b(self|non|well|half|socio|anti|semi)-$')
    def __init__(self, pages):
        try: self.dictionary = {w.strip().lower() for w in open('/usr/share/dict/words')}
        except OSError: self.dictionary = set()
        text = [l.t for lines in pages for l in lines]
        self.words = {w.lower() for t in text for w in re.findall(r'[A-Za-z]+(?![A-Za-z]*-)', t)[1:-1]}
        self.compounds = {w.lower() for t in text for w in re.findall(r'[A-Za-z]+-[A-Za-z]+', t)}
        self.joined, self.kept = [], []
    def known(self, w):
        if w in self.words or w in self.dictionary: return True
        ends = (('s', ''), ('es', ''), ('ed', ''), ('ed', 'e'), ('ing', ''), ('ing', 'e'), ('ies', 'y'), ('ied', 'y'), ('ly', ''), ('ness', ''))
        return any(w.endswith(a) and len(w) > len(a) + 2 and w[:-len(a)] + b in self.dictionary for a, b in ends)
    def join(self, s, t):
        a, b = re.search(r'[A-Za-z]+-$', s), re.match(r'[a-z]+', t)
        if not (a and b): return None
        whole, compound = (a[0][:-1] + b[0]).lower(), (a[0] + b[0]).lower()
        if compound in self.compounds or re.search(r'-[A-Za-z]+-$|/\S*$', s): drop = False
        elif self.known(whole): drop = True
        else: drop = not self.dictionary and not self.KEEP.search(a[0])
        (self.joined if drop else self.kept).append(a[0] + b[0])
        return (s[:-1] if drop else s) + t

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src'); ap.add_argument('dst')
    ap.add_argument('--title', help="default: the PDF's title")
    ap.add_argument('--keep-heads', action='store_true', help='keep running heads and page numbers')
    A = ap.parse_args()
    doc = fitz.open(A.src)
    pages = read_pages(doc)
    heights = [l.h for lines in pages for l in lines if len(l.t) >= 12]
    body_h = st.median(heights) if heights else 12
    widths = {}                                             # length of a full line, horizontal and vertical
    for v in (False, True):
        w = sorted(l.x1 - l.x0 for lines in pages for l in lines if l.v == v and len(l.t) >= 12 and l.h < body_h * 1.35)
        widths[v] = w[len(w) * 3 // 4] if w else 1e9
    dropped = {} if A.keep_heads else drop_heads(pages, body_h)
    hyphens = Hyphens(pages)
    def text(group):
        s = group[0].t
        for l in group[1:]: s = hyphens.join(s, l.t) or glue(s, l.t)
        return s

    out, before, running = [f'# {A.title or doc.metadata.get("title") or ""}', ''], [], False
    for i, lines in enumerate(pages):
        before += [l.t for l in lines]
        vertical = is_vertical(lines)
        main_lines = [l for l in lines if l.v == vertical]
        others = [l for l in lines if l.v != vertical]     # e.g. a caption printed the other way
        cols = [merge_pieces(c) for c in split_columns(main_lines, body_h)] if main_lines else []
        groups, starts_flush, runs_on = [], False, False
        for n, col in enumerate(cols):
            g, (flush, full) = paragraphs(col, body_h, widths[vertical])
            if n == 0: starts_flush = flush
            elif runs_on and flush and abs(g[0][0].h - groups[-1][-1].h) < body_h * .12: groups[-1] += g.pop(0)    # the paragraph goes on in the next column
            groups += g; runs_on = full
        if running and starts_flush: out.pop(); gap = []    # the paragraph goes on over the page break
        else: gap = ['']
        out += [f'## PDF page {i + 1}'] + gap
        for g in groups + [[l] for l in others]: out += [text(g), '']
        if not groups and not others and not gap: out.append('')
        running = runs_on and not others

    md = '\n'.join(out).rstrip() + '\n'
    body = ''.join(x for x in out[2:] if not re.fullmatch(r'## PDF page \d+', x))
    want, got = (collections.Counter(squeeze(x)) for x in (''.join(before), body))
    want['-'] -= len(hyphens.joined)
    if +want != +got: sys.exit(f'characters lost or added, nothing written: {(+want) - (+got)} / {(+got) - (+want)}')
    open(A.dst, 'w', encoding='utf-8').write(md)
    print(f'{A.dst}: {len(pages)} pages, {len(before)} printed lines -> {sum(bool(x) for x in out[2:]) - len(pages)} paragraphs')
    print('left out:', ', '.join(f'{k} x{n}' for k, n in dropped.most_common()) if dropped else 'nothing')
    if hyphens.joined: print(f'line-end hyphens removed: {len(hyphens.joined)}, e.g.', ' '.join(hyphens.joined[:12]))
    if hyphens.kept: print('line-end hyphens kept:', ' '.join(hyphens.kept))

if __name__ == '__main__':
    main()
