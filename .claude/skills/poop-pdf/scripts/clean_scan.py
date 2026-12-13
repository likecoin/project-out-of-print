#!/usr/bin/env python3
"""Clean a scanned-book PDF: split spreads into single pages, deskew, whiten dark
scan edges / gutter shadows, normalize tone, make all pages one size, and add an
invisible OCR text layer with no spaces between CJK characters. Pages scanned
sideways or upside down are turned upright first (Tesseract OSD).

usage: clean_scan.py INPUT.pdf OUTPUT.pdf [--lang chi_tra] [--dpi 300]
                     [--no-split] [--no-ocr] [--quality 72] [--jobs N]
                     [--crop-to-image] [--no-orient] [--raw 1,2] [--covers 1,2] [--rtl]
                     [--alt-lang chi_tra] [--align-text] [--rotate 1:90,2:90]
Vertical text (竪排): use --lang chi_tra_vert --rtl. Vertical lines get a vertical text layer.
"""
import argparse, io, os, re, csv, subprocess, tempfile, sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import numpy as np, cv2, pymupdf as fitz
from PIL import Image

ap = argparse.ArgumentParser()
ap.add_argument('src'); ap.add_argument('dst')
ap.add_argument('--lang', default='chi_tra')
ap.add_argument('--dpi', type=int, default=300)
ap.add_argument('--quality', type=int, default=72)
ap.add_argument('--no-split', action='store_true')
ap.add_argument('--no-ocr', action='store_true')
ap.add_argument('--jobs', type=int, default=os.cpu_count() or 2)
ap.add_argument('--crop-to-image', action='store_true',
                help='render only the scan image when it sits inside a larger white page')
ap.add_argument('--no-orient', action='store_true', help='skip upright detection')
ap.add_argument('--raw', default='',
                help='1-based input pages to only orient + resize (e.g. full-bleed covers)')
ap.add_argument('--covers', default='',
                help='1-based input pages holding the cover scans: OUTSIDE[,INSIDE] spread '
                     '(back|spine|front, and inside-front|spine|inside-back)')
ap.add_argument('--rtl', action='store_true', help='right-to-left book (vertical text): the right page of a spread comes first, and the front cover is on the left of the outside spread')
ap.add_argument('--rotate', default='',
                help='force the turn of input pages, e.g. 1:90,2:90 (degrees clockwise); for covers or art whose text OSD cannot read')
ap.add_argument('--align-text', action='store_true',
                help='line up the text block across pages scanned in different ways (different scan sizes, rotations or spreads mixed with single pages)')
ap.add_argument('--alt-lang', default='', help='second OCR language, tried on pages whose text looks garbled (e.g. horizontal pages in a vertical book)')
A = ap.parse_args()
RAW = {int(x) - 1 for x in A.raw.split(',') if x.strip()}
COVERS = [int(x) - 1 for x in A.covers.split(',') if x.strip()]
FORCE = {int(k) - 1: int(v) for k, v in (x.split(':') for x in A.rotate.split(',') if x.strip())}
OSD_TMP = tempfile.mkdtemp()

def gray(a): return a if a.ndim == 2 else cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)

def render(p, dpi=None):
    imgs = p.get_images(full=True)
    onebit = dpi is None and len(imgs) == 1 and imgs[0][4] == 1   # a black-and-white (1-bit) scan
    clip = None
    if A.crop_to_image:
        info = p.get_image_info()
        if len(info) == 1: clip = fitz.Rect(info[0]['bbox']) & p.rect
    if clip is not None and dpi is None:
        # render the scan at its own resolution: scans placed at different sizes on
        # their pages would otherwise come out at different scales
        iw, ih = p.get_images(full=True)[0][2:4]
        z = max(iw, ih) / max(clip.width, clip.height)
        pix = p.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, clip=clip)
    elif onebit:
        # render a 1-bit scan at its own resolution too, so its pixels are not resampled
        b = fitz.Rect(p.get_image_info()[0]['bbox'])
        z = max(imgs[0][2:4]) / max(b.width, b.height)
        pix = p.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB)
    else:
        pix = p.get_pixmap(dpi=dpi or A.dpi, colorspace=fitz.csRGB, clip=clip)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3).copy()
    if onebit:
        # a scan placed off the pixel grid (e.g. hanging past the page edge) renders with
        # grey edge pixels; back to pure black and white, so it stays 1-bit and small
        return np.where(a[:, :, 0] < 128, 0, 255).astype(np.uint8), False
    small = cv2.resize(a, (200, int(200 * a.shape[0] / a.shape[1])))
    chroma = np.abs(small.astype(int) - small.mean(2, keepdims=True)).mean()
    return (a, True) if chroma > 3 else (a[:, :, 0].copy(), False)

def osd(fn):
    """Tesseract OSD. 'Rotate: R' means the image is turned R degrees counter-
    clockwise. Returns R, or None when there is no confident reading (blank
    pages, photos, very little text)."""
    r = subprocess.run(['tesseract', fn, '-', '--psm', '0'], capture_output=True, text=True)
    m = re.search(r'Rotate: (\d+)', r.stdout); c = re.search(r'Orientation confidence: ([\d.]+)', r.stdout)
    return int(m.group(1)) if m and c and float(c.group(1)) >= 2.0 else None

def turn(a, rot):   # undo an OSD rotation: turn R degrees clockwise
    return np.ascontiguousarray(np.rot90(a, k=-(rot // 90))) if rot else a

def upright(a, tag):
    if A.no_orient: return a, 0
    g = gray(a); s = min(1.0, 2000 / max(g.shape))
    fn = os.path.join(OSD_TMP, f'{tag}.png')
    cv2.imwrite(fn, cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else g)
    rot = osd(fn) or 0
    return turn(a, rot), rot

def cover_panels(a):
    """Split a flat cover scan into its two panels, without scanner margin or spine.
    The cover is found from the printed area (columns/rows with ink), because the
    scanner background and the white inside of a cover are the same brightness.
    The spine is the strongest pair of vertical colour edges around the middle."""
    g = gray(a); H, W = g.shape
    ink = g < 235
    col = ink.mean(0); cs = np.where(col > .25 * col.max())[0]; x0, x1 = cs[0], cs[-1] + 1
    row = ink[:, x0:x1].mean(1); ref = np.median(row[H//4:3*H//4])
    rs = np.where(row > .5 * ref)[0]; y0, y1 = rs[0], rs[-1] + 1
    # the top/bottom board edge is a brightness step across most of the width (a
    # shadow line, then scanner background); cut just inside the innermost one
    gi = g.astype(int); step = (np.abs(gi[6:] - gi[:-6])[:, x0:x1] > 15).mean(1)
    band = int(H * .04)
    bot = [y + 3 for y in range(max(0, y1 - band), min(len(step), y1)) if step[y] > .6]
    top = [y + 3 for y in range(y0, min(len(step), y0 + band)) if step[y] > .6]
    if bot: y1 = bot[0] - 8
    if top: y0 = top[-1] + 8
    # pull in 1% where scanner background was found at the sides: the board edge casts a shadow
    ix = int(W * .01)
    if x0 > 2: x0 += ix
    if x1 < W - 2: x1 -= ix
    c3 = a if a.ndim == 3 else a[..., None]
    m = c3.astype(float)[y0 + (y1-y0)//10: y1 - (y1-y0)//10, x0:x1].mean(0)
    grad = np.abs(np.diff(m, axis=0)).sum(-1); w = x1 - x0
    c = w // 2; t = max(3, w // 60); best = (-1, c, c)
    for d in range(w // 200, w // 12):
        L = c - d - t + int(np.argmax(grad[c-d-t:c-d+t])); R = c + d - t + int(np.argmax(grad[c+d-t:c+d+t]))
        if R - L < w // 100: continue
        if grad[L] + grad[R] > best[0]: best = (grad[L] + grad[R], L, R)
    _, L, R = best; e = int(w * .005)
    # a glued or torn spine on an inside cover is rough while the paper beside it is
    # smooth: widen the cut over that rough band (printed outside covers are rough
    # everywhere, so nothing changes there)
    gm = g[y0 + (y1-y0)//10: y1 - (y1-y0)//10, x0:x1].astype(float)
    tex = np.convolve(np.abs(np.diff(gm, axis=0)).mean(0), np.ones(31) / 31, 'same')
    thr = 2 * np.percentile(tex, 10) + .1   # relative to the smoothest paper on the spread
    lim = w // 12
    while L > c - lim and tex[L - 1] > thr: L -= 1
    while R < c + lim and tex[R + 1] > thr: R += 1
    print(f'  cover crop x {x0}-{x1}, y {y0}-{y1}, spine {x0+L}-{x0+R}', flush=True)
    return trim_edges(a[y0:y1, x0:x0 + L - e]), trim_edges(a[y0:y1, x0 + R + 1 + e:x1])

def trim_edges(p):
    """Cut a thin band at any edge that does not look like the cover just inside it
    (board edge, scanner background or shadow left after cropping), up to 3% per side."""
    g = gray(p).astype(float); h, w = g.shape; cut = [0, 0, 0, 0]   # left, right, top, bottom
    for side in range(4):
        prof = g.mean(0) if side < 2 else g.mean(1)
        if side % 2: prof = prof[::-1]
        n = len(prof); lim = max(3, int(n * .03)); ref = np.median(prof[lim:lim * 2])
        k = 0
        for j in range(lim):
            if abs(prof[j] - ref) > 25: k = j + 1
        cut[side] = k + (2 if k else 0)
    print(f'  cover edge trim l/r/t/b: {cut}', flush=True)
    return p[cut[2]:h - cut[3], cut[0]:w - cut[1]]

def inkbox(g):
    """Bounding box of the printed text block (ignores a thin border and specks)."""
    h, w = g.shape; m = int(min(h, w) * .02)
    b = (g < 140).astype(np.uint8); b[:m] = 0; b[-m:] = 0; b[:, :m] = 0; b[:, -m:] = 0
    b = cv2.morphologyEx(b, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    ys, xs = np.where(b)
    if len(xs) < 300: return None
    return tuple(float(v) for v in (np.percentile(xs, .2), np.percentile(ys, .2), np.percentile(xs, 99.8), np.percentile(ys, 99.8)))

def spread_gutter(g):
    """x of the gutter if g holds two pages side by side, else None. Clearly wide scans
    (over 1.25:1) are spreads. Between 1.1:1 and 1.25:1 it may be ONE sideways page
    with big scan margins: split only when text spans most of the width with a wide
    empty band (a gutter, not the narrow gap between two text columns) near the middle."""
    h, w = g.shape
    if w <= h * 1.1: return None
    ink = (g[int(h * .1):int(h * .9)] < 140).mean(0)
    win = max(15, int(w * .04)); ink = np.convolve(ink, np.ones(win) / win, 'same')
    lo, hi = int(w * .33), int(w * .67)
    left, right = ink[:lo].mean(), ink[hi:].mean()
    best, bs = 0, 0
    if left > .003 and right > .003:
        empty = ink[lo:hi] < .25 * min(left, right) + 1e-4
        run = 0
        for k, e in enumerate(empty):
            run = run + 1 if e else 0
            if run > best: best, bs = run, k - run + 1
    gut = lo + bs + best // 2 if best >= w * .02 else None
    if w > h * 1.25: return gut or find_gutter(g)
    cols = np.where(ink > .01)[0]
    return gut if gut and len(cols) and cols[-1] - cols[0] > .6 * w else None
def is_spread(g): return spread_gutter(g) is not None

def find_gutter(g):
    h, w = g.shape
    lo, hi = int(w * .44), int(w * .56)
    col = g[int(h*.1):int(h*.9), lo:hi].astype(float).mean(0)
    col = cv2.GaussianBlur(col.reshape(1, -1), (1, 31), 0).ravel()
    return lo + int(np.argmin(col))

def skew_angle(g):
    s = 1000 / max(g.shape)
    sm = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    h, w = sm.shape; m = int(min(h, w) * .06)
    sm = sm[m:h-m, m:w-m]
    b = cv2.adaptiveThreshold(sm, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    if b.mean() < 1.0: return 0.0
    best, ba = -1, 0.0
    for rng in (np.arange(-2.5, 2.51, .25), None):
        if rng is None: rng = np.arange(ba - .25, ba + .26, .05)
        for a in rng:
            M = cv2.getRotationMatrix2D((b.shape[1]/2, b.shape[0]/2), a, 1)
            sc = np.var(cv2.warpAffine(b, M, b.shape[::-1]).sum(1).astype(float))
            if sc > best: best, ba = sc, a
    # large angles are usually collages of pasted clippings -> leave as is
    return 0.0 if abs(ba) > 2.0 else float(ba)

def rotate(a, ang):
    if abs(ang) < 0.05: return a
    h, w = a.shape[:2]
    M = cv2.getRotationMatrix2D((w/2, h/2), ang, 1)
    fill = 255 if a.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(a, M, (w, h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=fill)

def levels(a):
    g = gray(a)
    paper = 128 + int(np.argmax(np.bincount(g.ravel(), minlength=256)[128:]))
    black = min(70, int(np.percentile(g, 0.5)))
    # no light paper (full-bleed cover, dark photo page): leave tone alone
    # (a page printed on grey peaks around 170; scanned paper is 200+)
    if paper <= 180 or (np.abs(g.astype(int) - paper) < 15).mean() < .25:
        return a
    def lut(white):
        white = max(150, white - 6)
        return (np.clip((np.arange(256) - black) / (white - black), 0, 1) ** 1.1 * 255).astype(np.uint8)
    if a.ndim == 3:
        return np.dstack([cv2.LUT(a[:, :, c], lut(128 + int(np.argmax(
            np.bincount(a[:, :, c].ravel(), minlength=256)[128:])))) for c in range(3)])
    return cv2.LUT(a, lut(paper))

def clean_edges(a):
    g = gray(a); h, w = g.shape
    bw, bh = int(w * .05), int(h * .035)
    # a page printed on a grey or dark background (or a dark flap covering much of the
    # scan) is not scanner shadow: whitening its edges would wipe the page, text included
    if (g[bh:h-bh, bw:w-bw] < 175).mean() > .4: return a
    band = np.zeros((h, w), bool)
    band[:, :bw] = band[:, -bw:] = True; band[:bh] = band[-bh:] = True
    dark = ((cv2.GaussianBlur(g, (7, 7), 0) < 175) & band).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(dark, 8)
    keep = np.zeros((h, w), np.uint8)
    for k in range(1, n):
        x, y, cw, ch, ar = st[k]
        if ar < 150: continue
        L, R, T, B = x == 0, x + cw >= w, y == 0, y + ch >= h
        if not (L or R or T or B): continue
        probes = []   # photo bleeding off the page edge? then leave it alone
        if L and x + cw >= bw - 2: probes.append(g[y:y+ch, bw:bw+25])
        if R and x <= w - bw + 1: probes.append(g[y:y+ch, w-bw-25:w-bw])
        if T and y + ch >= bh - 2: probes.append(g[bh:bh+25, x:x+cw])
        if B and y <= h - bh + 1: probes.append(g[h-bh-25:h-bh, x:x+cw])
        side_len = ch / h if (L or R) else cw / w
        if side_len < .6 and any(p.size and (p < 175).mean() > .35 for p in probes): continue
        keep[lab == k] = 1
    keep = cv2.dilate(keep, np.ones((11, 11), np.uint8)).astype(bool)
    out = a.copy(); out[keep] = 255
    return out

src = fitz.open(A.src)
# 0. orientation of every whole page, before splitting (a sideways spread must be
#    turned first). Scanners often flip alternate pages, so a page with no confident
#    reading takes the rotation of the nearest confident page of the same parity.
rots = [0] * len(src)
if not A.no_orient:
    fns = []
    for i, p in enumerate(src):
        fn = os.path.join(OSD_TMP, f'w{i}.png'); cv2.imwrite(fn, gray(render(p, 150)[0])); fns.append(fn)
    with ThreadPoolExecutor(A.jobs) as ex: found = list(ex.map(osd, fns))
    sure = [i for i, r in enumerate(found) if r is not None and i not in RAW and i not in COVERS] or \
           [i for i, r in enumerate(found) if r is not None]   # covers are often scanned differently
    for i, r in FORCE.items(): found[i] = r   # forced turns count as confident readings
    nread = sum(r is not None for r in found)
    guessed = []
    # both cover sheets are scanned the same way: an unreadable cover sheet follows the
    # other one (inside pages are often turned the other way, so they are no guide)
    if len(COVERS) > 1:
        a_, b_ = COVERS[0], COVERS[1]
        if found[b_] is None and found[a_] is not None:
            found[b_] = found[a_]; guessed.append(f'{b_+1}:{found[a_]} (from the other cover)')
        elif found[a_] is None and found[b_] is not None:
            found[a_] = found[b_]; guessed.append(f'{a_+1}:{found[b_]} (from the other cover)')
    for i, r in enumerate(found):
        if r is None and sure:
            same = [j for j in sure if j % 2 == i % 2] or sure
            r = found[min(same, key=lambda j: abs(j - i))]; guessed.append(f'{i+1}:{r}')
        rots[i] = r or 0
    print(f'orientation: {nread}/{len(src)} pages read; guessed from neighbours: {" ".join(guessed) or "none"}', flush=True)

# 1. turn / split / deskew / normalize / clean
pages = []
flipped = []
cover = {}   # front, inside_front, inside_back, back -> (image, side of spine)
for i, p in enumerate(src):
    a, rgb = render(p)
    rot = rots[i]; a = turn(a, rot)
    if rot: flipped.append(f'{i+1}:{rot}')
    if i in COVERS:
        if a.shape[1] < a.shape[0]: a = np.ascontiguousarray(np.rot90(a, -1))   # spread must lie landscape
        left, right = cover_panels(a)
        left, right = (left, 'L'), (right, 'R')   # remember which side of the spine each panel was on
        if COVERS.index(i) == 0: cover['back'], cover['front'] = (right, left) if A.rtl else (left, right)
        else: cover['inside_front'], cover['inside_back'] = (right, left) if A.rtl else (left, right)
        print(f'page {i+1}/{len(src)}: cover spread, rotated {rot}', flush=True); continue
    if i in RAW:
        pages.append((a, 'fillC', None)); print(f'page {i+1}/{len(src)}: raw, rotated {rot}', flush=True); continue
    h, w = a.shape[:2]
    parts = [a]
    x = None if A.no_split else spread_gutter(gray(a))
    if x:
        parts = [a[:, :x], a[:, x:]]
        if A.rtl: parts = parts[::-1]   # right-to-left book: the right page comes first
        fixed = []
        for k, part in enumerate(parts):   # each half again: one half of a spread can be upside down
            part, r2 = upright(part, f'{i}_{k}')
            if r2: flipped.append(f'{i+1}{"RL"[k] if A.rtl else "LR"[k]}:{r2}')
            fixed.append(part)
        parts = fixed
    g0 = gray(a)
    bilevel = a.ndim == 2 and ((g0 > 20) & (g0 < 235)).mean() < 0.01
    angs = []
    for k, part in enumerate(parts):
        ang = skew_angle(gray(part)); angs.append(round(ang, 2))
        # pages scanned the same way (scan size, rotation, which half, odd/even) share a layout
        key = (round(w / 100), round(h / 100), rot, k if len(parts) > 1 else 'p' + str(i % 2), len(parts))
        pages.append((clean_edges(levels(rotate(part, ang))), bilevel, key))
    print(f'page {i+1}/{len(src)}: {len(parts)} part(s), rotated {rot}, deskew {angs}', flush=True)
print(f'turned upright ({len(flipped)}): {" ".join(flipped) or "none"}', flush=True)

# 2. uniform size. With --align-text the canvas is built around the text block: every
#    layout group (same scan shape / rotation / half / parity) is shifted so its full
#    text pages sit at one common position, so the text does not jump from page to page
#    even when parts of the book were scanned differently. Otherwise every page is
#    fitted and centred on the median page size. Cover panels fill the page edge to edge,
#    overflow trimmed from the spine side.
if A.align_text:
    boxes = [inkbox(gray(p[0])) if p[2] is not None else None for p in pages]
    hs = [b[3] - b[1] for b in boxes if b]; ws_ = [b[2] - b[0] for b in boxes if b]
    BH, BW = np.median(sorted(hs)[len(hs) // 2:]), np.median(sorted(ws_)[len(ws_) // 2:])
    full = lambda b: b and b[3] - b[1] > .85 * BH and b[2] - b[0] > .7 * BW
    # margins from pages that already look like one tightly scanned page (portrait shape)
    tight = [(b, p[0].shape) for p, b in zip(pages, boxes) if full(b) and .5 < p[0].shape[1] / p[0].shape[0] < .8]
    if tight:
        mx = np.median([min(b[0], s_[1] - b[2]) for b, s_ in tight]); mt = np.median([b[1] for b, s_ in tight])
        mb = np.median([s_[0] - b[3] for b, s_ in tight])
    else:
        mx, mt, mb = .17 * BW, .2 * BH, .15 * BH
    TW, TH = int(BW + 2 * mx), int(BH + mt + mb)
    groups = defaultdict(list)
    for p, b in zip(pages, boxes):
        if full(b): groups[p[2]].append(b)
    # a group needs 3 full text pages to be trusted: a lone title page or flap with scanner
    # lines across it gives a false text block and would be shoved off the page
    shift = {k: (TW / 2 - np.median([(b[0] + b[2]) / 2 for b in v]), mt - np.median([b[1] for b in v]))
             for k, v in groups.items() if len(v) >= 3}
    print('layout groups (pages, shift x,y): ' + '; '.join(f'{len(v)}, {shift[k][0]:+.0f},{shift[k][1]:+.0f}' if k in shift else f'{len(v)}, centred' for k, v in groups.items()), flush=True)
    placed = []
    for (a, bilevel, key), b in zip(pages, boxes):
        if key is None: placed.append((a, bilevel)); continue
        dx, dy = shift.get(key, (None, None))
        if dx is None:   # no trusted group (openers, flaps, odd scans): centre the whole scan
            dx, dy = (TW - a.shape[1]) / 2, (TH - a.shape[0]) / 2
        dx, dy = int(round(dx)), int(round(dy))
        c = np.full((TH, TW) + a.shape[2:], 255, np.uint8); h, w = a.shape[:2]
        xs0, ys0, xd0, yd0 = max(0, -dx), max(0, -dy), max(0, dx), max(0, dy)
        ww, hh = min(w - xs0, TW - xd0), min(h - ys0, TH - yd0)
        if ww > 0 and hh > 0: c[yd0:yd0+hh, xd0:xd0+ww] = a[ys0:ys0+hh, xs0:xs0+ww]
        placed.append((c, bilevel))
    pages = placed
else:
    pages = [(p[0], p[1]) for p in pages]
    TW = int(np.median([p[0].shape[1] for p in pages])); TH = int(np.median([p[0].shape[0] for p in pages]))
# the cover shows the book's real shape: page scans cropped close to the text come out
# narrower, and filling such a page with the cover would cut its sides off. Widen instead.
fills = [p[0] for p in pages if isinstance(p[1], str)] + [v[0] for v in cover.values()]
if fills:
    asp = float(np.median([f_.shape[1] / f_.shape[0] for f_ in fills]))
    if TW / TH < asp * .97:
        print(f'pages ({TW}x{TH}) are narrower than the cover ({asp:.3f}): widening to {int(round(TH * asp))} px so the cover stays whole', flush=True)
        TW = int(round(TH * asp))
pages = ([(cover[k][0], 'fill' + cover[k][1]) for k in ('front', 'inside_front') if k in cover] + pages +
         [(cover[k][0], 'fill' + cover[k][1]) for k in ('inside_back', 'back') if k in cover])
PW, PH = TW * 72 / A.dpi, TH * 72 / A.dpi
tmp = tempfile.mkdtemp()
out = fitz.open()
names = []
for i, (a, bilevel) in enumerate(pages):
    h, w = a.shape[:2]
    if isinstance(bilevel, str):   # cover panel / --raw page: fill the page; trim overflow from the spine side (centred for --raw), keep the outer edge
        s = max(TW / w, TH / h); nw, nh = max(TW, round(w * s)), max(TH, round(h * s))
        r = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        y0 = (nh - TH) // 2
        x0 = 0 if bilevel == 'fillL' else (nw - TW) // 2 if bilevel == 'fillC' else nw - TW
        c = np.ascontiguousarray(r[y0:y0+TH, x0:x0+TW]); bilevel = False
    else:
        s = min(TW / w, TH / h)
        nw, nh = round(w * s), round(h * s)
        r = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
        c = np.full((TH, TW) + a.shape[2:], 255, np.uint8)
        y0, x0 = (TH - nh) // 2, (TW - nw) // 2
        c[y0:y0+nh, x0:x0+nw] = r
    if bilevel:   # keep black-and-white scans 1-bit (small, sharp)
        fn = os.path.join(tmp, f'{i:04d}.png')
        Image.fromarray(c).point(lambda v: 255 if v > 127 else 0).convert('1').save(fn, optimize=True)
    else:
        fn = os.path.join(tmp, f'{i:04d}.jpg')
        Image.fromarray(c).save(fn, 'JPEG', quality=A.quality, optimize=True, dpi=(A.dpi, A.dpi))
    names.append(fn)
    pg = out.new_page(width=PW, height=PH)
    pg.insert_image(pg.rect, filename=fn)
del pages
print(f'{len(out)} pages, {PW:.1f} x {PH:.1f} pt', flush=True)

# 3. OCR -> invisible text layer, CJK joined without spaces
if not A.no_ocr:
    def ocr(i, lang, tag=''):
        base = os.path.join(tmp, f'{i:04d}{tag}')
        subprocess.run(['tesseract', names[i], base, '-l', lang, '--psm', '3',
                        '-c', 'preserve_interword_spaces=1', 'tsv'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return i
    with ThreadPoolExecutor(A.jobs) as ex:
        for i in ex.map(lambda i: ocr(i, A.lang), range(len(out))):
            if i % 10 == 0: print(f'ocr {i+1}/{len(out)}', flush=True)
    font = fitz.Font('china-t' if 'tra' in A.lang else 'china-s')
    ascii_ = re.compile(r'[A-Za-z0-9]')
    def join(words):
        s = ''
        for t in words:
            if s and ascii_.match(s[-1]) and ascii_.match(t[0]): s += ' '
            s += t
        return s
    # OCR of a page that is still upside down or sideways, or read with the wrong
    # language/direction, looks like Chinese but is nonsense. Score each page by the
    # share of very common characters.
    COMMON = set('的一是不了在人有我他這个們中來上大為和國地到以說時要就出會可也你對生能而子那得於著下自之年過發後作裡用道行所然家種事成方多經麼去法學如都同現當沒動面起看定天分還進好小部其些主樣理心她本前開但因只從想實日軍者意無力它與長把機十民第公此已工使情明性知全三又關點正業外將兩高間由問很最重並物手應戰向頭文體政美相見被利什二等產或新己制身果加西斯月話合回特代內信表化老給世位次度門任常先海通教兒原東聲提立及比員解水名真論處走義各入幾口認條平系氣題活爾更別打女變四神總何電數安少報才結反受目太量再感建務做接必場件計管期市直德資命山金指克許統區保至隊形社便空決治展馬科司五基眼書非則聽白卻界達光放強即像難且權思王象完設式色路記南品住告類求據程北邊死張該交規萬取拉格望覺術領共確傳師觀清今切院讓識候帶導爭運笑飛風步改收根干造言聯持組每濟車親極林服快辦議往元英士證近失轉夫令準布始怎呢存未遠叫台單影具羅字愛擊流備兵連調深商算質團集百需價花黨華城石級整府離況亞請技際約示復病息究線似官火斷精滿支視消越器容照須九增研寫稱企八功嗎包片史委乎查輕易早曾除農找裝廣顯吧阿李標談吃圖念六引歷首醫局突專費號盡另周較注語僅考落青隨選列武紅響雖推勢參希古眾構房半節土投某案黑維革劃敵致陳律足態護七興派孩驗責營星夠章音跟志底站嚴巴例防族供效續施留講型料終答緊黃絕奇察母京段依批群項故按河米圍江織害斗雙境客紀采舉殺攻父蘇密低朝友訴止細願千值仍男錢破網熱助倒育屬坐帝限船臉職速刻樂否剛威毛狀率甚獨球般普怕彈校苦創假久錯承印晚蘭試股拿腦預誰益陽若哪微尼繼送急血驚傷素藥適波夜省初喜衛源食險待述陸習置居勞財環排福納歡雷警獲模充負雲停木游龍樹疑層冷洲衝射略範竟句室異激漢村哈策演簡卡罪判擔州靜退既衣您宗積餘痛檢差富靈協角佔配征修皮揮勝降階審沉堅善媽劉讀啊超免壓銀買皇養伊懷執副亂抗犯追幫宣佛歲航優怪香著田鐵控稅左右份穿藝背陣草腳概惡塊頓敢守酒島托央戶烈洋哥索胡款靠評版寶座釋景顧弟登貨互付伯慢歐換聞危忙核暗姐介壞討麗良序升監臨亮露永呼味野架域沙掉括艦魚雜誤湖鮮彩訂吳')
    COMMON |= set('的一是不了在人有我他这个们中来上大为和国地到以说时要就出会可也你对生能而子那得于着下自之年过发后作里用道行所然家种事成方多经么去法学如都同现当没动面起看定天分还进好小部其些主样理心她本前开但因只从想实日军者意无力它与长把机十民第公此已工使情明性知全三又关点正业外将两高间由问很最重并物手应战向头文体政美相见被利什二等产或新己制身果加西斯月话合回特代内信表化老给世位次度门任常先海通教儿原东声提立及比员解水名真论处走义各入几口认条平系气题活尔更别打女变四神总何电数安少报才结反受目太量再感建务做接必场件计管期市直德资命山金指克许统区保至队形社便空决治展马科司五基眼书非则听白却界达光放强即像难且权思王象完设式色路记南品住告类求据程北边死张该交规万取拉格望觉术领共确传师观清今切院让识候带导争运笑飞风步改收根干造言联持组每济车亲极林服快办议往元英士证近失转夫令准布始怎呢存未远叫台单影具罗字爱击流备兵连调深商算质团集百需价花党华城石级整府离况亚请技际约示复病息究线似官火断精满支视消越器容照须九增研写称企八功吗包片史委乎查轻易早曾除农找装广显吧阿李标谈吃图念六引历首医局突专费号尽另周较注语仅考落青随选列武红响虽推势参希古众构房半节土投某案黑维革划敌致陈律足态护七兴派孩验责营星够章音跟志底站严巴例防族供效续施留讲型料终答紧黄绝奇察母京段依批群项故按河米围江织害斗双境客纪采举杀攻父苏密低朝友诉止细愿千值仍男钱破网热助倒育属坐帝限船脸职速刻乐否刚威毛状率甚独球般普怕弹校苦创假久错承印晚兰试股拿脑预谁益阳若哪微尼继送急血惊伤素药适波夜省初喜卫源食险待述陆习置居劳财环排福纳欢雷警获模充负云停木游龙树疑层冷洲冲射略范竟句室异激汉村哈策演简卡罪判担州静退既衣您宗积余痛检差富灵协角占配征修皮挥胜降阶审沉坚善妈刘读啊超免压银买皇养伊怀执副乱抗犯追帮宣佛岁航优怪香著田铁控税左右份穿艺背阵草脚概恶块顿敢守酒岛托央户烈洋哥索胡款靠评版宝座释景顾弟登货互付伯慢欧换闻危忙核暗姐介坏讨丽良序升监临亮露永呼味野架域沙掉括舰鱼杂误湖鲜彩订吴')
    cjk = re.compile(r'[一-鿿]')
    def read_tsv(i, tag=''):
        lines = defaultdict(list)
        with open(os.path.join(tmp, f'{i:04d}{tag}.tsv'), encoding='utf-8') as f:
            for r in csv.DictReader(f, delimiter='\t', quoting=csv.QUOTE_NONE):
                t = (r.get('text') or '').strip()
                if r['level'] != '5' or not t or float(r['conf']) < 0: continue
                lines[(r['block_num'], r['par_num'], r['line_num'])].append(
                    (int(r['left']), int(r['top']), int(r['width']), int(r['height']), t))
        return lines
    def score(lines):
        chars = cjk.findall(''.join(w[4] for ws in lines.values() for w in ws))
        return (sum(c in COMMON for c in chars) / len(chars), len(chars)) if chars else (1.0, 0)
    sx = PW / TW; sy = PH / TH
    garbled, alt_used = [], []
    for i, page in enumerate(out):
        lines = read_tsv(i)
        if A.lang.startswith('chi'):
            ratio, nch = score(lines)
            if nch >= 40 and ratio < .72 and A.alt_lang:   # try the other language / direction
                ocr(i, A.alt_lang, 'b'); alt = read_tsv(i, 'b'); r2, n2 = score(alt)
                if r2 > ratio: lines, ratio = alt, r2; alt_used.append(i + 1)
            if nch >= 40 and ratio < .72: garbled.append(f'{i+1}({ratio:.2f})')
        for ws in lines.values():
            X0 = min(w[0] for w in ws) * sx; X1 = max(w[0] + w[2] for w in ws) * sx
            Y0 = min(w[1] for w in ws) * sy; Y1 = max(w[1] + w[3] for w in ws) * sy
            # a column of vertical text is much taller than wide (a single character is not)
            vertical = (Y1 - Y0) > 1.5 * (X1 - X0) and (len(ws) > 1 or len(ws[0][4]) > 1)
            ws.sort(key=(lambda w: w[1]) if vertical else (lambda w: w[0]))
            text = join([w[4] for w in ws])
            tw = fitz.TextWriter(page.rect)
            if vertical:   # write downward, stretched to the column
                fs = max(2, X1 - X0)
                length = font.text_length(text, fontsize=fs)
                if length <= 0: continue
                base = fitz.Point(X1 - fs * 0.12, Y0)   # glyph tops face left: the baseline runs near the right edge
                tw.append(base, text, font=font, fontsize=fs)
                tw.write_text(page, render_mode=3, morph=(base, fitz.Matrix((Y1 - Y0) / length, 1) * fitz.Matrix(-90)))
            else:
                fs = max(2, Y1 - Y0)
                length = font.text_length(text, fontsize=fs)
                if length <= 0: continue
                base = fitz.Point(X0, Y1 - fs * 0.12)
                tw.append(base, text, font=font, fontsize=fs)
                tw.write_text(page, render_mode=3, morph=(base, fitz.Matrix((X1 - X0) / length, 1)))
    if alt_used: print(f'pages read with --alt-lang {A.alt_lang}: {" ".join(map(str, alt_used))}', flush=True)
    print(f'pages whose OCR looks garbled: {" ".join(garbled) or "none"}', flush=True)
out.save(A.dst, garbage=3, deflate=True, use_objstms=1)
print('saved', A.dst)
