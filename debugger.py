import json, os, re
import pdfplumber

BASE = os.path.join(os.environ.get('APPDATA', '.'), "DijitalOptikPro")
LIB = os.path.join(BASE, "kayitli_testler")

CHOICE_CHAR_MAP = {
    'A':'A','B':'B','C':'C','D':'D','E':'E',
    'a':'A','b':'B','c':'C','d':'D','e':'E',
    'Ç':'C','ç':'C','G':'C','g':'C','(':'C','‹':'C','[':'C'
}

def match_choice_token(txt):
    if not txt: return None
    char = CHOICE_CHAR_MAP.get(txt[0])
    if not char: return None
    if len(txt) == 1: return None          # tek harf = logo → reddet
    if txt[1] in ').:' or txt[1].isspace(): return char
    return None

def merge_split_markers(words):
    punct = [w for w in words if w['text'].strip() and w['text'].strip()[0] in ').:']
    used, out = set(), []
    for w in words:
        txt = w['text'].strip()
        if len(txt) == 1 and txt[0] in CHOICE_CHAR_MAP:
            best = None
            for p in punct:
                if id(p) in used: continue
                if abs(p['top'] - w['top']) < 5 and -2 <= (p['x0'] - w['x1']) < 6:
                    best = p; break
            if best:
                used.add(id(best))
                nw = dict(w); nw['text'] = txt + best['text'].strip(); nw['x1'] = max(w['x1'], best['x1'])
                out.append(nw); continue
        out.append(w)
    return out

def compute_split_x(options, page_width):
    fallback = float(page_width) / 2
    a_opts = sorted([o for o in options if o['char'] == 'A'], key=lambda o: o['x'])
    if len(a_opts) < 2: return fallback
    xs = [round(a['x']) for a in a_opts]
    best, split = 0, fallback
    for i in range(len(xs) - 1):
        gap = xs[i+1] - xs[i]
        if gap > best: best, split = gap, xs[i] + gap / 2
    if best < page_width * 0.25: return fallback
    return split

def verbose_group(options, page_width):
    split_x = compute_split_x(options, page_width)
    print(f"\n=== 2) SÜTUN ÇİZGİSİ: x = {split_x:.1f} ===")
    def walk(opts, label):
        if not opts: return []
        by_y = sorted(opts, key=lambda o: o['y'])
        rows = []
        for o in by_y:
            if rows and abs(rows[-1][0]['y'] - o['y']) < 8: rows[-1].append(o)
            else: rows.append([o])
        reading = []
        for r in rows: reading.extend(sorted(r, key=lambda o: o['x']))
        print(f"\n--- {label} SÜTUN okuma yürüyüşü ---")
        groups, current, last = [], [], None
        for o in reading:
            if o['char'] == 'A':
                if current: groups.append(current)
                current = [o]; act = "YENİ SORU (A)"
            elif not current:
                current = [o]; act = "YENİ SORU (A'sız başlangıç)"
            elif o['char'] > last:
                current.append(o); act = "eklendi ✔"
            elif o['char'] == last:
                act = "KOPYA → yok sayıldı"
            else:
                if current: groups.append(current)
                current = [o]; act = "GERİLEME → YENİ SORU"
            last = o['char']
            print(f"  {o['char']}  x={o['x']:>6.0f} y={o['y']:>6.0f}  → {act}")
        if current: groups.append(current)
        return groups
    return walk([o for o in options if o['x'] < split_x], "SOL") + \
           walk([o for o in options if o['x'] >= split_x], "SAĞ")

dosya = input("Kitap adı (kütüphanedeki adı, uzantısız): ").strip()
sayfa = int(input("Sayfa no: "))

with pdfplumber.open(os.path.join(LIB, dosya + ".pdf")) as pdf:
    page = pdf.pages[sayfa - 1]
    raw_words = page.extract_words()
    words = merge_split_markers(raw_words)

    options = []
    for w in words:
        ch = match_choice_token(w['text'].strip())
        if ch:
            options.append({"char": ch, "x": float(w['x0']), "y": float(w['top']), "src": w['text']})

    print("\n=== 1) ALGILANAN ŞIK BELİRTEÇLERİ ===")
    for o in options:
        print(f"  {o['char']}  x={o['x']:>6.0f} y={o['y']:>6.0f}  kaynak='{o['src']}'")

    groups = verbose_group(options, page.width)

    print("\n=== 3) SON GRUPLAR ===")
    for i, g in enumerate(groups, 1):
        print(f"  Soru {i}: {''.join(o['char'] for o in g)}")

    # Uygulamanın gerçekten kaydettiğiyle karşılaştır
    jp = os.path.join(LIB, dosya + ".json")
    if os.path.exists(jp):
        with open(jp, encoding="utf-8") as f:
            data = json.load(f)
        pd = next((p for p in data['jsonData'] if p['page'] == sayfa), None)
        if pd:
            print("\n=== 4) UYGULAMANIN KAYDETTİĞİ (gerçek sonuç) ===")
            seen = {}
            for c in pd['choices']:
                seen.setdefault(str(c['parent_question']), []).append(c['char'])
            for q, chars in sorted(seen.items(), key=lambda kv: int(kv[0])):
                print(f"  Soru {q}: {''.join(sorted(chars))}")

    print("\n=== 5) EKSİK HARF BÖLGESİNDEKİ HAM KELİMELER ===")
    for i, g in enumerate(groups, 1):
        have = set(o['char'] for o in g)
        missing = [c for c in 'ABCDE' if c not in have]
        if missing and g:
            ymin = min(o['y'] for o in g); ymax = max(o['y'] for o in g)
            print(f"\n  Soru {i} eksik: {missing} → bölgedeki ham kelimeler:")
            for w in raw_words:
                if ymin - 6 <= w['top'] <= ymax + 30:
                    print(f"    '{w['text']}'  x={w['x0']:>6.0f} y={w['top']:>6.0f}")

input("\nÇıktıyı kopyala, Enter'a bas...")