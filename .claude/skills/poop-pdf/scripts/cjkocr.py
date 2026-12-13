#!/usr/bin/env python3
"""
cjkocr — add a searchable Chinese text layer to a scanned PDF, with no spaces between CJK characters.

Needs: pip install paddlepaddle paddleocr opencc pymupdf numpy (models download on first run, ~100 MB).

usage: cjkocr IN.pdf OUT.pdf [--fast] [--engine paddle|vision] [--dpi 300] [--pages 1-10] [--keep-text] [--simplified]

  (default)        PaddleOCR PP-OCRv6 medium models. Most accurate, ~25 s/page on the M4 (200 pages ≈ 80 min).
  --fast           PaddleOCR PP-OCRv6 small models. ~8 s/page (200 pages ≈ 27 min); as good on clean print, a little
                   weaker on rough or old vertical pages.
  --engine vision  Apple Vision (built into macOS). ~0.5 s/page, fine on clean print, weak on rough
                   copies, and it reads nothing at all on vertical (竪排) pages.
  --keep-text      Keep any text layer the PDF already has (default: replace it with fresh OCR).
  --simplified     The book is in Simplified Chinese: skip the Simplified-to-Traditional fix.

Horizontal and vertical (竪排, right-to-left columns) text are both handled automatically.
Simplified characters the model sometimes outputs (没, 们, 经...) are turned into their Traditional
forms, but only characters that do not exist in Big5, so real Traditional text is never changed.

The page images are untouched: only an invisible text layer is added, one string per line, stretched to the
line's box so selecting and searching work.
"""
import argparse, json, os, re, sys, time
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK', 'True')
import numpy as np, pymupdf as fitz

CJK = r'⺀-鿿豈-﫿　-〿＀-￯'
def tidy(s):
    s = re.sub(rf'(?<=[{CJK}])\s+(?=[{CJK}])', '', s)          # no spaces between CJK characters
    s = re.sub(rf'(?<=[{CJK}])\s+(?=[0-9A-Za-z])|(?<=[0-9A-Za-z])\s+(?=[{CJK}])', '', s)
    return s.strip()

def parse_pages(spec, n):
    if not spec: return list(range(n))
    out = []
    for part in spec.split(','):
        a, _, b = part.partition('-')
        out += range(int(a) - 1, int(b or a))
    return [i for i in out if 0 <= i < n]

def _s2t_map():
    """Simplified-only characters (not in Big5) -> HK Traditional. Built once with OpenCC, then cached."""
    cache = os.path.expanduser('~/.cache/cjkocr/s2t_chars.json')
    if os.path.exists(cache): return json.load(open(cache, encoding='utf-8'))
    import opencc
    hk, st, t2s = opencc.OpenCC('s2hk'), opencc.OpenCC('s2t'), opencc.OpenCC('t2s')
    def big5(c):
        try: c.encode('cp950'); return True
        except UnicodeEncodeError: return False
    m = {}
    for cp in range(0x4e00, 0xa000):
        c = chr(cp)
        if big5(c) or t2s.convert(c) != c: continue
        for t in (hk.convert(c), st.convert(c)):
            if t != c and len(t) == 1 and big5(t): m[c] = t; break
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    json.dump(m, open(cache, 'w', encoding='utf-8'), ensure_ascii=False)
    return m
S2T = _s2t_map()
def to_trad(s): return ''.join(S2T.get(c, c) for c in s)
COMMON = set('的一是不了在人有我他這个們中來上大為和國地到以說時要就出會可也你對生能而子那得於著下自之年過發後作裡用道行所然家種事成方多經麼去法學如都同現當沒動面起看定天分還進好小部其些主樣理心她本前開但因只從想實日軍者意無力它與長把機十民第公此已工使情明性知全三又關點正業外將兩高間由問很最重並物手應戰向頭文體政美相見被利什二等產或新己制身果加西斯月話合回特代內信表化老給世位次度門任常先海通教兒原東聲提立及比員解水名真論處走義各入幾口認條平系氣題活爾更別打女變四神總何電數安少報才結反受目太量再感建務做接必場件計管期市直德資命山金指克許統區保至隊形社便空決治展馬科司五基眼書非則聽白卻界達光放強即像難且權思王象完設式色路記南品住告類求據程北邊死張該交規萬取拉格望覺術領共確傳師觀清今切院讓識候帶導爭運笑飛風步改收根干造言聯持組每濟車親極林服快辦議往元英士證近失轉夫令準布始怎呢存未遠叫台單影具羅字愛擊流備兵連調深商算質團集百需價花黨華城石級整府離況亞請技際約示復病息究線似官火斷精滿支視消越器容照須九增研寫稱企八功嗎包片史委乎查輕易早曾除農找裝廣顯吧阿李標談吃圖念六引歷首醫局突專費號盡另周較注語僅考落青隨選列武紅響雖推勢參希古眾構房半節土投某案黑維革劃敵致陳律足態護七興派孩驗責營星夠章音跟志底站嚴巴例防族供效續施留講型料終答緊黃絕奇察母京段依批群項故按河米圍江織害斗雙境客紀采舉殺攻父蘇密低朝友訴止細願千值仍男錢破網熱助倒育屬坐帝限船臉職速刻樂否剛威毛狀率甚獨球般普怕彈校苦創假久錯承印晚蘭試股拿腦預誰益陽若哪微尼繼送急血驚傷素藥適波夜省初喜衛源食險待述陸習置居勞財環排福納歡雷警獲模充負雲停木游龍樹疑層冷洲衝射略範竟句室異激漢村哈策演簡卡罪判擔州靜退既衣您宗積餘痛檢差富靈協角佔配征修皮揮勝降階審沉堅善媽劉讀啊超免壓銀買皇養伊懷執副亂抗犯追幫宣佛歲航優怪香著田鐵控稅左右份穿藝背陣草腳概惡塊頓敢守酒島托央戶烈洋哥索胡款靠評版寶座釋景顧弟登貨互付伯慢歐換聞危忙核暗姐介壞討麗良序升監臨亮露永呼味野架域沙掉括艦魚雜誤湖鮮彩訂吳的一是不了在人有我他这个们中来上大为和国地到以说时要就出会可也你对生能而子那得于着下自之年过发后作里用道行所然家种事成方多经么去法学如都同现当没动面起看定天分还进好小部其些主样理心她本前开但因只从想实日军者意无力它与长把机十民第公此已工使情明性知全三又关点正业外将两高间由问很最重并物手应战向头文体政美相见被利什二等产或新己制身果加西斯月话合回特代内信表化老给世位次度门任常先海通教儿原东声提立及比员解水名真论处走义各入几口认条平系气题活尔更别打女变四神总何电数安少报才结反受目太量再感建务做接必场件计管期市直德资命山金指克许统区保至队形社便空决治展马科司五基眼书非则听白却界达光放强即像难且权思王象完设式色路记南品住告类求据程北边死张该交规万取拉格望觉术领共确传师观清今切院让识候带导争运笑飞风步改收根干造言联持组每济车亲极林服快办议往元英士证近失转夫令准布始怎呢存未远叫台单影具罗字爱击流备兵连调深商算质团集百需价花党华城石级整府离况亚请技际约示复病息究线似官火断精满支视消越器容照须九增研写称企八功吗包片史委乎查轻易早曾除农找装广显吧阿李标谈吃图念六引历首医局突专费号尽另周较注语仅考落青随选列武红响虽推势参希古众构房半节土投某案黑维革划敌致陈律足态护七兴派孩验责营星够章音跟志底站严巴例防族供效续施留讲型料终答紧黄绝奇察母京段依批群项故按河米围江织害斗双境客纪采举杀攻父苏密低朝友诉止细愿千值仍男钱破网热助倒育属坐帝限船脸职速刻乐否刚威毛状率甚独球般普怕弹校苦创假久错承印晚兰试股拿脑预谁益阳若哪微尼继送急血惊伤素药适波夜省初喜卫源食险待述陆习置居劳财环排福纳欢雷警获模充负云停木游龙树疑层冷洲冲射略范竟句室异激汉村哈策演简卡罪判担州静退既衣您宗积余痛检差富灵协角占配征修皮挥胜降阶审沉坚善妈刘读啊超免压银买皇养伊怀执副乱抗犯追帮宣佛岁航优怪香著田铁控税左右份穿艺背阵草脚概恶块顿敢守酒岛托央户烈洋哥索胡款靠评版宝座释景顾弟登货互付伯慢欧换闻危忙核暗姐介坏讨丽良序升监临亮露永呼味野架域沙掉括舰鱼杂误湖鲜彩订吴')
def common_share(lines):
    # share of very common Chinese characters: real text ~0.78-0.96, upside-down or garbled pages < 0.72
    chars = re.findall(r'[\u4e00-\u9fff]', ''.join(to_trad(t) for t, _, _ in lines))
    return (sum(c in COMMON for c in chars) / len(chars), len(chars)) if chars else (1.0, 0)

class Paddle:
    def __init__(self, fast):
        import logging; logging.disable(logging.WARNING)
        from paddleocr import PaddleOCR
        size = 'small' if fast else 'medium'
        self.ocr = PaddleOCR(text_detection_model_name=f'PP-OCRv6_{size}_det',
                             text_recognition_model_name=f'PP-OCRv6_{size}_rec',
                             use_doc_orientation_classify=False, use_doc_unwarping=False,
                             use_textline_orientation=False)
    def __call__(self, img):                     # img: HxWx3 uint8 RGB
        r = self.ocr.predict(img[:, :, ::-1].copy())[0]   # paddle expects BGR
        out = []
        for t, p, s in zip(r['rec_texts'], r['rec_polys'], r['rec_scores']):
            p = np.asarray(p, float)
            out.append((t, float(s), (p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max())))
        return out

class AppleVision:
    def __init__(self, fast):
        import Vision, Quartz
        self.V, self.Q = Vision, Quartz
    def __call__(self, img):
        V, Q = self.V, self.Q
        h, w = img.shape[:2]
        rgba = np.dstack([img, np.full((h, w), 255, np.uint8)]).tobytes()
        prov = Q.CGDataProviderCreateWithData(None, rgba, len(rgba), None)
        cg = Q.CGImageCreate(w, h, 8, 32, w * 4, Q.CGColorSpaceCreateDeviceRGB(),
                             Q.kCGImageAlphaNoneSkipLast, prov, None, False, Q.kCGRenderingIntentDefault)
        req = V.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(V.VNRequestTextRecognitionLevelAccurate)
        req.setRecognitionLanguages_(['zh-Hant', 'en-US'])
        req.setUsesLanguageCorrection_(True)
        V.VNImageRequestHandler.alloc().initWithCGImage_options_(cg, None).performRequests_error_([req], None)
        out = []
        for o in req.results() or []:
            c = o.topCandidates_(1)[0]; b = o.boundingBox()
            x0, x1 = b.origin.x * w, (b.origin.x + b.size.width) * w
            y0, y1 = (1 - b.origin.y - b.size.height) * h, (1 - b.origin.y) * h
            out.append((str(c.string()), float(c.confidence()), (x0, y0, x1, y1)))
        return out

def is_col(text, b): return (b[3] - b[1]) > (b[2] - b[0]) * 1.5 and len(text) > 1

def add_text(page, lines, scale, font):
    cols = sum(is_col(t, b) for t, _, b in lines)
    vertical = cols > len(lines) / 2                       # most lines are columns: a 竪排 page
    if vertical:                                          # bands of columns top to bottom, each right to left
        bands = []
        for l in sorted(lines, key=lambda l: l[2][1]):
            for b in bands:
                if l[2][1] < b['y1'] - 5: b['items'].append(l); b['y1'] = max(b['y1'], l[2][3]); break
            else: bands.append({'y1': l[2][3], 'items': [l]})
        lines = [l for b in bands for l in sorted(b['items'], key=lambda l: -l[2][2])]
    else:        lines = sorted(lines, key=lambda l: (round(l[2][1] / 40), l[2][0]))
    for text, conf, (x0, y0, x1, y1) in lines:
        text = to_trad(tidy(text))
        if not text: continue
        X0, Y0, X1, Y1 = x0 / scale, y0 / scale, x1 / scale, y1 / scale
        bw, bh = X1 - X0, Y1 - Y0
        if bw <= 0 or bh <= 0: continue
        tw = fitz.TextWriter(page.rect)
        if is_col(text, (X0, Y0, X1, Y1)):                 # column: one string running top to bottom
            fs = bw * 0.9
            length = font.text_length(text, fontsize=fs)
            if length <= 0: continue
            base = fitz.Point(X1 - bw * 0.12, Y0)          # glyph tops face left, baseline near the right edge
            tw.append(base, text, font=font, fontsize=fs)
            tw.write_text(page, render_mode=3, morph=(base, fitz.Matrix(bh / length, 1) * fitz.Matrix(-90)))
        else:                                               # line: one string stretched to the box width
            fs = bh * 0.9
            length = font.text_length(text, fontsize=fs)
            if length <= 0: continue
            base = fitz.Point(X0, Y1 - bh * 0.12)
            tw.append(base, text, font=font, fontsize=fs)
            tw.write_text(page, render_mode=3, morph=(base, fitz.Matrix(bw / length, 1)))

_ENG = None
def _init(engine, fast):
    global _ENG
    _ENG = (Paddle if engine == 'paddle' else AppleVision)(fast)
def _ocr(img): return _ENG(img)

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src'); ap.add_argument('dst')
    ap.add_argument('--engine', choices=['paddle', 'vision'], default='paddle')
    ap.add_argument('--fast', action='store_true')
    ap.add_argument('--dpi', type=int, default=300)
    ap.add_argument('--pages')
    ap.add_argument('--keep-text', action='store_true')
    ap.add_argument('--simplified', action='store_true')
    A = ap.parse_args()
    if A.simplified: S2T.clear()
    doc = fitz.open(A.src)
    # OCR runs in a worker process that is replaced every 15 pages: PaddleOCR on the CPU slowly grows in
    # memory and gets slower over a long book, and a fresh process keeps both flat.
    import multiprocessing as mp
    pool = mp.get_context('spawn').Pool(1, initializer=_init, initargs=(A.engine, A.fast), maxtasksperchild=15)
    font = fitz.Font('china-t')
    pages = parse_pages(A.pages, len(doc)); t0 = time.time(); garbled = []
    for n, i in enumerate(pages, 1):
        page = doc[i]
        if not A.keep_text and page.get_text().strip():   # drop the old text layer, keep images and drawings
            page.add_redact_annot(page.rect)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
        # render without rotation so OCR coordinates match the unrotated page space
        rot = page.rotation; page.set_rotation(0)
        pix = page.get_pixmap(dpi=A.dpi, colorspace=fitz.csRGB, annots=False)
        img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)
        scale = pix.w / page.rect.width
        lines = pool.apply(_ocr, (img,))
        add_text(page, lines, scale, font)
        ratio, nch = common_share(lines)
        frag = len(lines) >= 15 and nch / len(lines) < 2      # mostly 1-character lines: upside down or noise
        if (nch >= 40 and ratio < .72) or frag: garbled.append(f'{i+1}({ratio:.2f}{", fragmented" if frag else ""})')
        page.set_rotation(rot)
        el = time.time() - t0
        print(f'page {i+1}: {len(lines)} lines  [{n}/{len(pages)}, {el/n:.1f} s/page, ~{el/n*(len(pages)-n)/60:.0f} min left]', flush=True)
    pool.close(); pool.join()
    print(f'pages whose OCR looks garbled: {" ".join(garbled) or "none"}', flush=True)
    doc.save(A.dst, garbage=3, deflate=True)
    print('saved', A.dst)

if __name__ == '__main__':
    main()
