import pdfplumber
import re
import json
import os
import shutil
import http.server
import threading
import time
import webview
import sys
import platform
import ctypes
import tempfile
import math
from collections import defaultdict
import google.generativeai as genai
import fitz
import base64
import urllib.request

try:
    from rapidocr_onnxruntime import RapidOCR
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False

if getattr(sys, 'frozen', False):
    application_path = sys._MEIPASS
else:
    application_path = os.path.dirname(os.path.abspath(__file__))

if platform.system() == "Windows":
    base_data_dir = os.path.join(os.environ.get('APPDATA', application_path), "DijitalOptikPro")
else:
    base_data_dir = os.path.join(os.path.expanduser("~"), ".dijital_optik_pro")

os.makedirs(base_data_dir, exist_ok=True)

def get_gemini_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    secret_path = os.path.join(base_data_dir, "gemini_key.txt")
    if os.path.exists(secret_path):
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                k = f.read().strip()
                if k:
                    return k
        except Exception:
            pass
    return None

LIB_DIR = os.path.join(base_data_dir, "kayitli_testler")
ANS_DIR = os.path.join(base_data_dir, "cevaplar")
CURRENT_PDF_PATH = os.path.join(base_data_dir, "current.pdf")
os.makedirs(LIB_DIR, exist_ok=True)
os.makedirs(ANS_DIR, exist_ok=True)

current_port = None
OCR_DPI = 300

OCR_DEBUG = []
OCR_DEBUG_ACTIVE = [False]
OCR_DEBUG_LAST = [0.0]

def dbg(line=""):
    if OCR_DEBUG_ACTIVE[0]:
        OCR_DEBUG.append(str(line))

def dbg_flush():
    try:
        with open(os.path.join(base_data_dir, "ocr_debug.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(OCR_DEBUG))
    except Exception:
        pass

def sanitize_filename(name):
    name = os.path.basename(name)
    name = name.replace('\\', '').replace('/', '')
    return re.sub(r'[^\w\-_\. ]', '_', name)

CHOICE_CHAR_MAP = {
    'A': 'A', 'B': 'B', 'C': 'C', 'D': 'D', 'E': 'E',
    'a': 'A', 'b': 'B', 'c': 'C', 'd': 'D', 'e': 'E',
    'Ç': 'C', 'ç': 'C', 'G': 'C', 'g': 'C',
    '(': 'C', '‹': 'C', '[': 'C'
}
PUNCT = ').:）．：'

def merge_split_tokens(tokens):
    punct = [t for t in tokens if t['text'].strip() and t['text'].strip()[0] in PUNCT]
    used, out = set(), []
    for t in tokens:
        txt = t['text'].strip()
        if len(txt) == 1 and txt[0] in CHOICE_CHAR_MAP:
            best = None
            for p in punct:
                if id(p) in used:
                    continue
                if abs(p['top'] - t['top']) < 5 and -2 <= (p['x0'] - t['x1']) < 6:
                    best = p
                    break
            if best:
                used.add(id(best))
                nt = dict(t)
                nt['text'] = txt + best['text'].strip()
                nt['x1'] = max(t['x1'], best['x1'])
                out.append(nt)
                continue
        out.append(t)
    return out

def watermark_columns(tokens):
    singles = []
    for t in tokens:
        txt = t['text'].strip()
        if len(txt) == 1 and txt.isalpha():
            singles.append((float(t['x0']), txt.upper()))
    singles.sort(key=lambda s: s[0])
    clusters = []
    for x, ch in singles:
        if clusters and x - clusters[-1][1] <= 6:
            clusters[-1][1] = x
            clusters[-1][2].append(ch)
        else:
            clusters.append([x, x, [ch]])
    bad = []
    for lo, hi, chars in clusters:
        if len(chars) >= 3 and (any(c not in 'ABCDE' for c in chars) or len(set(chars)) < len(chars)):
            dbg(f"  LOGO SÜTUNU TESPİT: x {lo:.0f}-{hi:.0f} harfler={''.join(chars)}")
            bad.append((lo, hi))
    return bad

def in_logo(x, bad):
    return any(lo - 2 <= x <= hi + 2 for lo, hi in bad)

def build_options(tokens, keep_candidates=False):
    tokens = merge_split_tokens(tokens)
    bad = watermark_columns(tokens)
    options, candidates = [], []
    for t in tokens:
        txt = t['text'].strip()
        if not txt:
            continue
        first = CHOICE_CHAR_MAP.get(txt[0])
        w = t['x1'] - t['x0']; h = t['bottom'] - t['top']
        small = (w <= 30 and h <= 20)
        score = t.get('score', 1.0)
        if not first:
            if keep_candidates and small and score < 0.5:
                candidates.append({"x": t['x0'], "y": t['top'], "w": w, "h": h, "used": False})
            continue
        ch = None; bare = False
        if len(txt) == 1:
            if in_logo(t['x0'], bad):
                dbg(f"  RED (logo): '{txt}'")
            else:
                ch = first; bare = True
        elif txt[1] in PUNCT or txt[1].isspace():
            ch = first
        if ch:
            options.append({"char": ch, "x": float(t['x0']), "y": float(t['top']),
                            "w": w, "h": h, "bare": bare})
        else:
            if keep_candidates and small:
                candidates.append({"x": t['x0'], "y": t['top'], "w": w, "h": h, "used": False})
    return options, candidates

def cluster_rows(opts, tol=8):
    by_y = sorted(opts, key=lambda o: o['y'])
    rows = []
    for o in by_y:
        if rows and abs(rows[-1][0]['y'] - o['y']) < tol:
            rows[-1].append(o)
        else:
            rows.append([o])
    return rows

def reading_order(opts):
    out = []
    for r in cluster_rows(opts):
        out.extend(sorted(r, key=lambda o: o['x']))
    return out

def compute_split_x(options, page_width):
    fallback = float(page_width) / 2
    a_opts = sorted([o for o in options if o['char'] == 'A'], key=lambda o: o['x'])
    if len(a_opts) < 2:
        return fallback
    xs = [round(a['x']) for a in a_opts]
    best, ai = 0, -1
    for i in range(len(xs) - 1):
        gap = xs[i + 1] - xs[i]
        if gap > best:
            best, ai = gap, i
    if ai == -1 or best < page_width * 0.2:
        return fallback
    lo, hi = xs[ai], xs[ai + 1]
    allx = sorted(set(round(o['x']) for o in options))
    bounds = [lo] + [x for x in allx if lo < x < hi] + [hi]
    bgap, bmid = 0, (lo + hi) / 2
    for i in range(len(bounds) - 1):
        g = bounds[i + 1] - bounds[i]
        if g > bgap:
            bgap, bmid = g, (bounds[i] + bounds[i + 1]) / 2
    return bmid

def synthesize_missing(g):
    chars = set(o['char'] for o in g)
    missing = [c for c in 'ABCDE' if c not in chars]
    if len(missing) != 1 or len(g) < 3:
        return None
    m = missing[0]
    rows = cluster_rows(g)
    xs = [o['x'] for o in g]
    if max(xs) - min(xs) <= 8:
        ys = sorted(o['y'] for o in g)
        gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
        sp = min(gaps)
        xort = sum(xs) / len(xs)
        for i in range(len(ys) - 1):
            if ys[i + 1] - ys[i] > 1.7 * sp:
                return {'char': m, 'x': xort, 'y': (ys[i] + ys[i + 1]) / 2, 'w': 12, 'h': 12, 'estimated': True}
        if m == 'E':
            return {'char': m, 'x': xort, 'y': ys[-1] + sp, 'w': 12, 'h': 12, 'estimated': True}
        return None
    r1 = sorted(rows[0], key=lambda o: o['x'])
    r2 = sorted(rows[1], key=lambda o: o['x']) if len(rows) > 1 else []
    c1 = [o['char'] for o in r1]; c2 = [o['char'] for o in r2]
    spx = (r1[-1]['x'] - r1[0]['x']) / max(1, len(r1) - 1) if len(r1) > 1 else 70
    if m == 'C' and c1 == ['A', 'B'] and c2 == ['D', 'E']:
        return {'char': m, 'x': r1[1]['x'] + spx, 'y': r1[0]['y'], 'w': 12, 'h': 12, 'estimated': True}
    if m == 'C' and c1 == ['A', 'B'] and c2 == ['D'] and len(rows) == 3:
        return {'char': m, 'x': r1[0]['x'], 'y': r2[0]['y'], 'w': 12, 'h': 12, 'estimated': True}
    if m == 'E' and c1 == ['A', 'B', 'C'] and c2 == ['D']:
        return {'char': m, 'x': r2[0]['x'] + spx, 'y': r2[0]['y'], 'w': 12, 'h': 12, 'estimated': True}
    if m == 'E' and c1 == ['A', 'B'] and c2 == ['C', 'D']:
        spy = r2[0]['y'] - r1[0]['y']
        return {'char': m, 'x': (r2[0]['x'] + r2[1]['x']) / 2, 'y': r2[0]['y'] + spy, 'w': 12, 'h': 12, 'estimated': True}
    return None

def group_options_into_questions(options, page_width):
    if not options:
        return []
    split_x = compute_split_x(options, page_width)
    left_side = [o for o in options if o['x'] < split_x]
    right_side = [o for o in options if o['x'] >= split_x]

    def process_column(opts, label):
        if not opts:
            return []
        reading = reading_order(opts)
        groups, current, last = [], [], None
        for o in reading:
            if o['char'] == 'A':
                if current:
                    groups.append(current)
                current = [o]
            elif not current:
                current = [o]
            elif o['char'] > last:
                current.append(o)
            elif o['char'] == last:
                pass
            else:
                if current:
                    groups.append(current)
                current = [o]
            last = o['char']
        if current:
            groups.append(current)
        res = []
        for g in groups:
            unique_q, seen = [], set()
            for o in sorted(g, key=lambda o: o['char']):
                if o['char'] not in seen:
                    unique_q.append(o)
                    seen.add(o['char'])
            if len(unique_q) >= 3:
                res.append(unique_q)
        return res

    groups = process_column(left_side, "SOL") + process_column(right_side, "SAĞ")
    for g in groups:
        syn = synthesize_missing(g)
        if syn:
            g.append(syn)
    return groups

def repair_groups(groups, candidates):
    gaps = []
    for g in groups:
        for r in cluster_rows(g):
            xs = sorted(o['x'] for o in r)
            gaps += [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
    med = sorted(gaps)[len(gaps) // 2] if gaps else 60.0
    for g in groups:
        slots = reading_order(g)
        chars = [s['char'] for s in slots]
        if len(slots) == 5 and sorted(chars) == list('ABCDE'):
            for i, s in enumerate(slots):
                if s['char'] != 'ABCDE'[i]:
                    s['char'] = 'ABCDE'[i]
            continue
        missing = [c for c in 'ABCDE' if c not in set(chars)]
        if not missing or len(slots) >= 5:
            continue
        for r in cluster_rows(g):
            rs = sorted(r, key=lambda o: o['x'])
            for i in range(len(rs) - 1):
                a, b = rs[i], rs[i + 1]
                if (b['x'] - a['x']) > 1.6 * med and len(missing) == 1:
                    ia, ib = 'ABCDE'.index(a['char']), 'ABCDE'.index(b['char'])
                    if ib - ia == 2 and missing[0] == 'ABCDE'[ia + 1]:
                        nx = (a['x'] + b['x']) / 2
                        g.append({'char': missing[0], 'x': nx, 'y': (a['y'] + b['y']) / 2,
                                  'w': a['w'], 'h': a['h'], 'estimated': True})
                        missing = []
        if missing and candidates:
            gx0 = min(o['x'] for o in g) - 10; gx1 = max(o['x'] for o in g) + 40
            gy0 = min(o['y'] for o in g) - 10; gy1 = max(o['y'] for o in g) + 30
            avail = [c for c in candidates if not c['used'] and
                     gx0 <= c['x'] <= gx1 and gy0 <= c['y'] <= gy1]
            if len(avail) == len(missing):
                for c, letter in zip(reading_order(avail), missing):
                    g.append({'char': letter, 'x': c['x'], 'y': c['y'],
                              'w': c['w'], 'h': c['h'], 'estimated': True})
                    c['used'] = True
    return groups

def extract_question_numbers(tokens, groups):
    num_tokens = []
    for t in tokens:
        txt = t['text'].strip()
        normalized = txt.replace('l', '1').replace('I', '1').replace('O', '0')
        if re.match(r'^\d{1,3}$', normalized):
            num_tokens.append({'num': int(normalized), 'x': (t['x0'] + t['x1']) / 2, 'y': (t['top'] + t['bottom']) / 2})
    for g in groups:
        a_opt = next((o for o in g if o['char'] == 'A'), g[0])
        best, best_dist = None, float('inf')
        for nt in num_tokens:
            dx = a_opt['x'] - nt['x']
            dy = a_opt['y'] - nt['y']
            if dx >= -10:
                dist = abs(dx) + abs(dy) * 2
                if dist < best_dist:
                    best_dist = dist
                    best = nt
        g['_book_q'] = best['num'] if best and best_dist < 80 else None

def detect_test_boundaries(all_groups):
    tests = []
    current_test = {'no': 1, 'name': 'Test 1', 'groups': []}
    prev_q = 0
    for g in all_groups:
        book_q = g.get('_book_q')
        if book_q is not None:
            if book_q <= prev_q and prev_q > 0:
                if current_test['groups']:
                    tests.append(current_test)
                current_test = {'no': len(tests) + 1, 'name': f'Test {len(tests) + 1}', 'groups': []}
            prev_q = book_q
        current_test['groups'].append(g)
    if current_test['groups']:
        tests.append(current_test)
    return tests

def find_test_headers(tokens, tests):
    HEADER_KEYWORDS = ['DENEME', 'TEST', 'BÖLÜM', 'FASEL', 'SINAV', 'PROVA']
    for test in tests:
        if not test['groups']:
            continue
        first_group = test['groups'][0]
        a_opt = next((o for o in first_group if o['char'] == 'A'), first_group[0])
        header_y_min = a_opt['y'] - 150
        header_y_max = a_opt['y'] - 10
        candidates = []
        for t in tokens:
            if header_y_min <= t['top'] <= header_y_max:
                txt = t['text'].strip().upper()
                if any(kw in txt for kw in HEADER_KEYWORDS):
                    candidates.append(t)
        if candidates:
            candidates.sort(key=lambda t: t['x0'])
            test['name'] = ' '.join(t['text'].strip() for t in candidates)

ocr_engine = None
def get_ocr_engine():
    global ocr_engine
    if not OCR_AVAILABLE:
        return None
    if ocr_engine is None:
        ocr_engine = RapidOCR()
    return ocr_engine

def ocr_extract_options(fitz_doc, page_index):
    engine = get_ocr_engine()
    if engine is None:
        return [], []
    page = fitz_doc.load_page(page_index)
    pix = page.get_pixmap(dpi=OCR_DPI)
    tmp_path = os.path.join(tempfile.gettempdir(), "ocr_page.png")
    pix.save(tmp_path)
    result, _ = engine(tmp_path)
    scale = 72.0 / OCR_DPI
    tokens = []
    if result:
        for box, text, score in result:
            txt = text or ""
            xs = [p[0] for p in box]; ys = [p[1] for p in box]
            x0, top = min(xs) * scale, min(ys) * scale
            x1, bottom = max(xs) * scale, max(ys) * scale
            if score and score > 0.35:
                tokens.append({"text": txt, "x0": x0, "x1": x1, "top": top, "bottom": bottom, "score": score})
    return build_options(tokens, keep_candidates=True)

def start_server():
    global current_port
    class CustomHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=application_path, **kwargs)
        def log_message(self, format, *args):
            pass
        def do_GET(self):
            if self.path.startswith('/current.pdf'):
                if os.path.exists(CURRENT_PDF_PATH):
                    self.send_response(200)
                    self.send_header('Content-type', 'application/pdf')
                    self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
                    self.end_headers()
                    with open(CURRENT_PDF_PATH, 'rb') as f:
                        shutil.copyfileobj(f, self.wfile)
                    return
                else:
                    self.send_error(404, "PDF not found")
                    return
            super().do_GET()
    httpd = http.server.HTTPServer(("127.0.0.1", 0), CustomHandler)
    current_port = httpd.server_port
    httpd.serve_forever()

OLLAMA_MODEL = "llava-phi3"

def ollama_extract(img_bytes, prompt):
    try:
        payload = json.dumps({
            "model": OLLAMA_MODEL, "prompt": prompt,
            "images": [base64.b64encode(img_bytes).decode('utf-8')],
            "stream": False, "format": "json",
            "options": {"temperature": 0.1}
        }).encode('utf-8')
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate",
                                     data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=240) as r:
            return json.loads(r.read().decode('utf-8')).get("response", "")
    except Exception:
        return None


class Api:
    def __init__(self):
        self.window = None
        self._test_blocks_cache = []

    def get_ocr_status(self):
        return {"available": OCR_AVAILABLE}

    def get_library(self):
        try:
            files = [f.replace(".json", "") for f in os.listdir(LIB_DIR) if f.endswith(".json")]
            return {"success": True, "library": files}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def select_and_parse_pdf(self):
        file_types = ('PDF Dosyaları (*.pdf)',)
        try:
            dialog_const = webview.FileDialog.OPEN
        except AttributeError:
            dialog_const = webview.OPEN_DIALOG
        result = self.window.create_file_dialog(dialog_const, allow_multiple=False, file_types=file_types)
        if not result:
            return {"success": False, "error": "Dosya seçimi iptal edildi."}
        pdf_path = result[0]
        base_name = sanitize_filename(os.path.basename(pdf_path).replace(".pdf", "").replace(".PDF", ""))
        try:
            shutil.copy(pdf_path, os.path.join(LIB_DIR, f"{base_name}.pdf"))
            shutil.copy(pdf_path, CURRENT_PDF_PATH)
            all_page_data = []
            all_groups_flat = []
            with pdfplumber.open(pdf_path) as pdf:
                for page_idx, page in enumerate(pdf.pages):
                    tokens_raw = [{"text": w['text'], "x0": w['x0'], "x1": w['x1'],
                                   "top": w['top'], "bottom": w['bottom']}
                                  for w in page.extract_words()]
                    options, _ = build_options(tokens_raw)
                    if not options:
                        all_page_data.append({"page": page_idx + 1, "tokens": tokens_raw,
                                              "groups": [], "width": float(page.width)})
                        continue
                    groups = repair_groups(group_options_into_questions(options, page.width), [])
                    all_page_data.append({"page": page_idx + 1, "tokens": tokens_raw,
                                          "groups": groups, "width": float(page.width)})
                    all_groups_flat.extend(groups)

            for pd in all_page_data:
                if pd['groups']:
                    extract_question_numbers(pd['tokens'], pd['groups'])
            tests = detect_test_boundaries(all_groups_flat)
            for pd in all_page_data:
                find_test_headers(pd['tokens'], tests)

            global_q = 1
            test_lookup = {}
            for test in tests:
                for local_idx, g in enumerate(test['groups']):
                    for opt in g:
                        opt['parent_question'] = global_q
                        opt['test_no'] = test['no']
                        opt['test_name'] = test['name']
                        opt['local_q'] = local_idx + 1
                    test_lookup[str(global_q)] = {
                        'test_no': test['no'], 'test_name': test['name'],
                        'local_q': local_idx + 1, 'book_q': g.get('_book_q')
                    }
                    global_q += 1

            data = []
            for pd in all_page_data:
                page_data = {"page": pd['page'], "width": pd['width'], "choices": []}
                for g in pd['groups']:
                    page_data['choices'].extend(g)
                data.append(page_data)

            clean_tests = [{"no": t["no"], "name": t["name"], "total_questions": len(t["groups"])} for t in tests]
            package = {"jsonData": data, "answerKey": {}, "userAnswers": {},
                       "tests": clean_tests, "testLookup": test_lookup}
            with open(os.path.join(LIB_DIR, f"{base_name}.json"), "w", encoding="utf-8") as f:
                json.dump(package, f, indent=4, ensure_ascii=False)
            empty_pages = sum(1 for d in data if not d["choices"])
            return {"success": True, "bookName": base_name, "ocrAvailable": OCR_AVAILABLE, "emptyPages": empty_pages}
        except Exception as e:
            return {"success": False, "error": f"PDF işlenirken hata: {str(e)}"}

    def ocr_parse_page(self, page_num, start_q):
        try:
            if not OCR_AVAILABLE:
                return {"success": False, "error": "RapidOCR kurulu değil."}
            page_num, start_q = int(page_num), int(start_q)
            now = time.time()
            if now - OCR_DEBUG_LAST[0] > 120:
                OCR_DEBUG.clear()
            OCR_DEBUG_LAST[0] = now
            OCR_DEBUG_ACTIVE[0] = True
            if get_ocr_engine() is None:
                return {"success": False, "error": "OCR motoru başlatılamadı."}
            doc = fitz.open(CURRENT_PDF_PATH)
            if page_num < 1 or page_num > doc.page_count:
                return {"success": False, "error": f"Geçersiz sayfa."}
            options, candidates = ocr_extract_options(doc, page_num - 1)
            width = doc.load_page(page_num - 1).rect.width
            doc.close()
            if options:
                bare_count = sum(1 for o in options if o.get('bare'))
                if bare_count / len(options) > 0.6:
                    options = []
            groups = repair_groups(group_options_into_questions(options, width), candidates)
            choices, q = [], start_q
            for g in groups:
                for opt in g:
                    opt['parent_question'] = q
                    choices.append(opt)
                q += 1
            OCR_DEBUG_ACTIVE[0] = False
            dbg_flush()
            return {"success": True, "choices": choices, "next_q": q, "questions": len(groups)}
        except Exception as e:
            OCR_DEBUG_ACTIVE[0] = False
            dbg_flush()
            return {"success": False, "error": str(e)}

    def load_book_data(self, book_name):
        try:
            book_name = sanitize_filename(book_name)
            pdf_source = os.path.join(LIB_DIR, f"{book_name}.pdf")
            if os.path.exists(pdf_source):
                shutil.copy(pdf_source, CURRENT_PDF_PATH)
            with open(os.path.join(LIB_DIR, f"{book_name}.json"), "r", encoding="utf-8") as f:
                content = json.load(f)
            return {"success": True, "data": content}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def save_book_data(self, book_name, data_string):
        try:
            book_name = sanitize_filename(book_name)
            parsed = json.loads(data_string)
            if not isinstance(parsed, dict) or 'jsonData' not in parsed:
                return {"success": False, "error": "Geçersiz veri formatı."}
            with open(os.path.join(LIB_DIR, f"{book_name}.json"), "w", encoding="utf-8") as f:
                json.dump(parsed, f, indent=4, ensure_ascii=False)
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def export_txt(self, book_name, content):
        try:
            book_name = sanitize_filename(book_name)
            file_path = os.path.join(ANS_DIR, f"{book_name}_cevaplar.txt")
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(content)
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def extract_key_with_ai(self, page_num):
        try:
            page_num = int(page_num)
            if not os.path.exists(CURRENT_PDF_PATH):
                return {"success": False, "error": "Açık bir PDF bulunamadı."}
            GEMINI_API_KEY = get_gemini_key()
            if not GEMINI_API_KEY:
                return {"success": False, "error": "API anahtarı bulunamadı!"}
            genai.configure(api_key=GEMINI_API_KEY)
            doc = fitz.open(CURRENT_PDF_PATH)
            if page_num < 1 or page_num > doc.page_count:
                return {"success": False, "error": f"Geçersiz sayfa."}
            page = doc.load_page(page_num - 1)
            pix = page.get_pixmap(dpi=120)
            img_bytes = pix.tobytes("png")
            doc.close()

            prompt_gemini = """Bu görsel bir sınav kitabı cevap anahtarı sayfasıdır.
            Sayfada birden fazla blok olabilir (DENEME 1, DENEME 2, Test 1...).
            Her blok numaralandırmaya 1'den başlar.

            ÇOK ÖNEMLİ: ZİNCİRLEME YAPMA! Her bloğu BAĞIMSIZ oku.
            Her bloğun kendi 1-27 (veya 1-40) numaralandırması vardır.

            SADECE geçerli JSON döndür. Markdown blokları kullanma.
            Beklenen format:
            {"test_blocks": [{"name": "DENEME 1", "answers": {"1":"A","2":"B","27":"C"}}, {"name": "DENEME 2", "answers": {"1":"E","2":"B","27":"A"}}]}"""

            prompt_ollama = """Bu görseldeki cevap anahtarını oku.
            Her test bloğunu bağımsız oku. JSON olarak döndür:
            {"test_blocks": [{"name": "DENEME 1", "answers": {"1":"A","2":"B"}}]}"""

            motor = "Gemini"
            gemini_hata = None

            def _gemini_call(model, payload, box):
                try:
                    box['r'] = model.generate_content(payload)
                except Exception as e:
                    box['e'] = e

            MODELLER = ['gemini-4-hydrogen', 'gemini-3.8-flash', 'gemini-3.5-flash-lite']
            raw_text, son_hata = None, None
            payload = [prompt_gemini, {"mime_type": "image/png", "data": img_bytes}]
            for model_adi in MODELLER:
                try:
                    model = genai.GenerativeModel(model_adi)
                    box = {}
                    t = threading.Thread(target=_gemini_call, args=(model, payload, box), daemon=True)
                    t.start()
                    t.join(timeout=40)
                    if t.is_alive():
                        son_hata = f"{model_adi}: zaman aşımı"
                        continue
                    if 'e' in box:
                        son_hata = str(box['e'])
                        continue
                    raw_text = box['r'].text
                    break
                except Exception as e:
                    son_hata = str(e)
                    continue

            if raw_text is None:
                gemini_hata = son_hata
                try:
                    raw_text = ollama_extract(img_bytes, prompt_ollama)
                    motor = "Ollama"
                except Exception:
                    raw_text = None
                if raw_text is None:
                    return {"success": False, "error": f"Gemini: {gemini_hata} | Ollama: erişilemedi"}

            try:
                with open(os.path.join(base_data_dir, "ai_debug.txt"), "w", encoding="utf-8") as dbg_f:
                    dbg_f.write(f"Sayfa: {page_num}\nMOTOR: {motor}\n--- AI HAM YANIT ---\n{raw_text}\n")
            except Exception:
                pass

            match = re.search(r'\{.*\}', raw_text, re.DOTALL)
            if not match:
                return {"success": False, "error": "AI cevap anahtarı bulamadı."}
            parsed = json.loads(match.group(0))

            test_blocks = parsed.get('test_blocks', [])
            cleaned_blocks = []
            for tb in test_blocks:
                if not isinstance(tb, dict) or 'answers' not in tb:
                    continue
                answers = {}
                for k, v in tb['answers'].items():
                    if not isinstance(v, str):
                        continue
                    letters = [ch for ch in v.upper() if ch in "ABCDE"]
                    k_num = re.search(r'\d+', str(k))
                    if letters and k_num:
                        answers[k_num.group(0)] = letters[-1]
                if answers:
                    cleaned_blocks.append({'name': str(tb.get('name', 'Test')), 'answers': answers})

            for cb in cleaned_blocks:
                exists = any(c['name'] == cb['name'] for c in self._test_blocks_cache)
                if not exists:
                    self._test_blocks_cache.append(cb)

            if not cleaned_blocks:
                return {"success": False, "error": "AI geçerli cevap çıkaramadı."}

            return {"success": True, "test_blocks": cleaned_blocks,
                    "cached_blocks": len(self._test_blocks_cache), "motor": motor}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def apply_test_structure(self, book_name):
        """AI'dan gelen test_blocks bilgisini kitap JSON'una uygular.
        testLookup olmasa bile çalışır — sıralı dağıtım yapar."""
        try:
            book_name = sanitize_filename(book_name)
            if not self._test_blocks_cache:
                return {"success": False, "error": "Henüz AI'dan test bilgisi alınmadı. Önce cevap anahtarını okutun."}

            json_path = os.path.join(LIB_DIR, f"{book_name}.json")
            if not os.path.exists(json_path):
                return {"success": False, "error": "Kitap bulunamadı."}

            with open(json_path, "r", encoding="utf-8") as f:
                book_data = json.load(f)

            test_blocks = self._test_blocks_cache

            # Toplam soru sayısını bul (tüm choice'lardan)
            all_questions = set()
            for page in book_data.get("jsonData", []):
                for ch in page.get("choices", []):
                    pq = ch.get("parent_question")
                    if pq is not None:
                        all_questions.add(int(pq))

            total_questions = max(all_questions) if all_questions else 0
            if total_questions == 0:
                return {"success": False, "error": "Kitapta soru bulunamadı."}

            # Her test bloğunu sırayla global_q aralığına ata
            answer_key = {}
            tests_meta = []
            cursor = 1  # global_q başlangıcı

            for block in test_blocks:
                block_name = block.get('name', f'Test {len(tests_meta)+1}')
                block_answers = block.get('answers', {})
                block_size = len(block_answers)

                if block_size == 0:
                    continue

                test_no = len(tests_meta) + 1
                start_q = cursor
                end_q = cursor + block_size - 1

                # Cevapları global_q'ya eşleştir
                for local_q_str, letter in block_answers.items():
                    local_q = int(local_q_str)
                    global_q = start_q + local_q - 1
                    answer_key[str(global_q)] = letter

                tests_meta.append({
                    "no": test_no,
                    "name": block_name,
                    "start_q": start_q,
                    "end_q": end_q,
                    "total_questions": block_size,
                    "ai_verified": True
                })

                cursor = end_q + 1

            # Kitap verisini güncelle
            book_data['answerKey'] = answer_key
            book_data['tests'] = tests_meta

            # testLookup oluştur
            test_lookup = {}
            for t in tests_meta:
                for gq in range(t['start_q'], t['end_q'] + 1):
                    test_lookup[str(gq)] = {
                        "test_no": t["no"],
                        "test_name": t["name"],
                        "local_q": gq - t["start_q"] + 1
                    }
            book_data['testLookup'] = test_lookup

            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(book_data, f, indent=4, ensure_ascii=False)

            # Cache'i temizle
            self._test_blocks_cache = []

            return {
                "success": True,
                "assigned": len(answer_key),
                "tests_count": len(tests_meta),
                "tests": [{"name": t["name"], "total": t["total_questions"]} for t in tests_meta]
            }
        except Exception as e:
            return {"success": False, "error": str(e)}


if __name__ == '__main__':
    print(">>> Dijital Optik v9 — Test Bazlı AI Motoru AKTİF")
    threading.Thread(target=start_server, daemon=True).start()
    while current_port is None:
        time.sleep(0.1)
    window_width, window_height = 1300, 850
    center_x, center_y = None, None
    if platform.system() == "Windows":
        try:
            user32 = ctypes.windll.user32
            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
            rect = RECT()
            user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
            work_width = rect.right - rect.left
            work_height = rect.bottom - rect.top
            center_x = int(rect.left + (work_width / 2) - (window_width / 2))
            center_y = int(rect.top + (work_height / 2) - (window_height / 2))
            if center_y < rect.top:
                center_y = rect.top + 10
        except Exception:
            pass
    api = Api()
    window = webview.create_window(
        'Dijital Optik - Akıllı Kütüphane PRO',
        f'http://127.0.0.1:{current_port}/index.html',
        width=window_width, height=window_height, x=center_x, y=center_y)
    api.window = window
    window.expose(
        api.get_library, api.select_and_parse_pdf, api.load_book_data,
        api.save_book_data, api.export_txt, api.extract_key_with_ai,
        api.ocr_parse_page, api.get_ocr_status, api.apply_test_structure)
    webview.start(debug=False)
    if os.path.exists(CURRENT_PDF_PATH):
        try:
            os.remove(CURRENT_PDF_PATH)
        except Exception:
            pass