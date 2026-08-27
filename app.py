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
import google.generativeai as genai
import fitz  # PyMuPDF

# RapidOCR: OPSİYONEL motor (kurulu değilse program dijital PDF'lerle çalışmaya devam eder)
try:
    from rapidocr_onnxruntime import RapidOCR
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False

# ==========================================
# MİMARİ: KULLANICI VERİ DİZİNİ (APPDATA)
# ==========================================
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
    """Anahtarı önce ortam değişkeninden, sonra AppData'daki gizli dosyadan okur.
    Bu dosya proje klasöründe olmadığı için GitHub'a SIZMAZ."""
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
OCR_DPI = 200

def sanitize_filename(name):
    """Güvenlik: Directory Traversal (../) ve geçersiz karakterleri temizler."""
    name = os.path.basename(name)
    name = name.replace('\\', '').replace('/', '')
    return re.sub(r'[^\w\-_\. ]', '_', name)

# ==========================================
# ORTAK GRUPAMA MOTORU (Dijital + OCR aynı beyni kullanır)
# ==========================================
def compute_split_x(options, page_width):
    """Sütunlar arasındaki gerçek beyaz kanalı bulur; bulamazsa A'ların aralığına bakar."""
    fallback = float(page_width) / 2
    xs = sorted(set(round(o['x']) for o in options))
    if len(xs) < 4:
        return fallback
    gaps = [(xs[i + 1] - xs[i], xs[i]) for i in range(len(xs) - 1)]
    largest_gap, gap_start = max(gaps, key=lambda g: g[0])
    median_gap = sorted(g[0] for g in gaps)[len(gaps) // 2]
    # Kanal, tipik şık aralığının en az 2 katı ve en az 50 punto ise ona güven
    if largest_gap > max(50, 2 * median_gap):
        return gap_start + largest_gap / 2
    # Yedek: eski A-mesafe mantığı
    a_opts = sorted([o for o in options if o['char'] == 'A'], key=lambda o: o['x'])
    best, split = 0, fallback
    for i in range(len(a_opts) - 1):
        gap = a_opts[i + 1]['x'] - a_opts[i]['x']
        if gap > best:
            best, split = gap, a_opts[i]['x'] + gap / 2
    return split


def group_options_into_questions(options, page_width):
    """A-E şık koordinatlarını alır, sütunlara ayırıp soru grupları döndürür."""
    if not options:
        return []
    split_x = compute_split_x(options, page_width)
    left_side = [o for o in options if o['x'] < split_x]
    right_side = [o for o in options if o['x'] >= split_x]

    def process_column(opts):
        if not opts: return []
        a_opts = sorted([o for o in opts if o['char'] == 'A'], key=lambda o: o['y'])
        if not a_opts: return [opts]
        groups = {id(a): [] for a in a_opts}
        for opt in opts:
            valid_as = [a for a in a_opts if a['y'] <= opt['y'] + 5]
            parent_a = max(valid_as, key=lambda a: a['y']) if valid_as else a_opts[0]
            groups[id(parent_a)].append(opt)
        res = []
        for a in a_opts:
            q_group = sorted(groups[id(a)], key=lambda o: o['char'])
            unique_q, seen = [], set()
            for o in q_group:
                if o['char'] not in seen:
                    unique_q.append(o)
                    seen.add(o['char'])
            res.append(unique_q)
        return res

    return process_column(left_side) + process_column(right_side)

# ==========================================
# YEREL OCR MOTORU (RapidOCR)
# ==========================================
ocr_engine = None
def get_ocr_engine():
    global ocr_engine
    if not OCR_AVAILABLE:
        return None
    if ocr_engine is None:
        ocr_engine = RapidOCR()  # Modeller ilk çağrıda yüklenir
    return ocr_engine

def ocr_extract_options(fitz_doc, page_index):
    """Tarama sayfasını OCR'dan geçirir, A-E şık koordinatlarını PDF noktasına çevirir."""
    engine = get_ocr_engine()
    if engine is None:
        return []
    page = fitz_doc.load_page(page_index)
    pix = page.get_pixmap(dpi=OCR_DPI)
    tmp_path = os.path.join(tempfile.gettempdir(), "ocr_page.png")
    pix.save(tmp_path)

    result, _ = engine(tmp_path)
    scale = 72.0 / OCR_DPI  # piksel -> PDF noktası
    options = []
    pattern = re.compile(r'^[A-E]([\)\.\s:]|$)')
    if result:
        for box, text, score in result:
            txt = (text or '').strip()
            if score and score > 0.5 and pattern.match(txt):
                xs = [p[0] for p in box]; ys = [p[1] for p in box]
                x0, top = min(xs) * scale, min(ys) * scale
                x1, bottom = max(xs) * scale, max(ys) * scale
                options.append({"char": txt[0].upper(), "x": x0, "y": top, "w": x1 - x0, "h": bottom - top})
    return options

def start_server():
    global current_port
    class CustomHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=application_path, **kwargs)
        def log_message(self, format, *args): pass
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

class Api:
    def __init__(self):
        self.window = None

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
        result = self.window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=file_types)
        if not result:
            return {"success": False, "error": "Dosya seçimi iptal edildi."}
        
        pdf_path = result[0]
        base_name = sanitize_filename(os.path.basename(pdf_path).replace(".pdf", "").replace(".PDF", ""))
        
        try:
            shutil.copy(pdf_path, os.path.join(LIB_DIR, f"{base_name}.pdf"))
            shutil.copy(pdf_path, CURRENT_PDF_PATH)
            
            opt_pattern = re.compile(r'^[A-E][\)\.\s]')
            data = []
            global_q = 1  

            with pdfplumber.open(pdf_path) as pdf:
                fitz_doc = fitz.open(pdf_path)
                for page_idx, page in enumerate(pdf.pages):
                    page_data = {"page": page_idx + 1, "width": float(page.width), "height": float(page.height), "choices": []}
                    words = page.extract_words()
                    options = []

                    for w in words:
                        txt = w['text'].strip()
                        if opt_pattern.match(txt):
                            options.append({
                                "char": txt[0].upper(),
                                "x": float(w['x0']), "y": float(w['top']),
                                "w": float(w['x1'] - w['x0']), "h": float(w['bottom'] - w['top'])
                            })

                    
                    if not options:
                        data.append(page_data)
                        continue

                    all_questions = group_options_into_questions(options, page.width)
                    for q_group in all_questions:
                        for opt in q_group:
                            opt['parent_question'] = global_q
                            page_data['choices'].append(opt)
                        global_q += 1
                    data.append(page_data)
                fitz_doc.close()

            package = {"jsonData": data, "answerKey": {}, "userAnswers": {}}
            with open(os.path.join(LIB_DIR, f"{base_name}.json"), "w", encoding="utf-8") as f:
                json.dump(package, f, indent=4, ensure_ascii=False)
            
            empty_pages = sum(1 for d in data if not d["choices"])
            return {"success": True, "bookName": base_name, "ocrAvailable": OCR_AVAILABLE, "emptyPages": empty_pages}
        except Exception as e:
            return {"success": False, "error": f"PDF işlenirken hata: {str(e)}"}

    def ocr_parse_page(self, page_num, start_q):
        """Sonradan tarama: tek sayfayı OCR ile işler, start_q'dan itibaren numaralandırır."""
        try:
            if not OCR_AVAILABLE:
                return {"success": False, "error": "RapidOCR kurulu değil. Terminal: pip install rapidocr-onnxruntime"}
            page_num, start_q = int(page_num), int(start_q)
            if get_ocr_engine() is None:
                return {"success": False, "error": "OCR motoru başlatılamadı."}
            doc = fitz.open(CURRENT_PDF_PATH)
            if page_num < 1 or page_num > doc.page_count:
                return {"success": False, "error": f"Geçersiz sayfa. (Toplam {doc.page_count})"}
            options = ocr_extract_options(doc, page_num - 1)
            width = doc.load_page(page_num - 1).rect.width
            doc.close()
            groups = group_options_into_questions(options, width)
            choices, q = [], start_q
            for g in groups:
                for opt in g:
                    opt['parent_question'] = q
                    choices.append(opt)
                q += 1
            return {"success": True, "choices": choices, "next_q": q, "questions": len(groups)}
        except Exception as e:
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
                return {"success": False, "error": "API anahtarı bulunamadı! AppData/DijitalOptikPro içine gemini_key.txt ekle."}

            genai.configure(api_key=GEMINI_API_KEY)

            doc = fitz.open(CURRENT_PDF_PATH)
            if page_num < 1 or page_num > doc.page_count:
                return {"success": False, "error": f"Geçersiz sayfa. (PDF toplam {doc.page_count} sayfa)"}
            page = doc.load_page(page_num - 1)
            pix = page.get_pixmap(dpi=150)
            img_bytes = pix.tobytes("png")

            prompt = """Bu görsel bir sınav kitabı sayfasıdır; soru açıklamaları ve/veya cevap anahtarı içerebilir.
            Görseldeki HER soru numarası için doğru cevap harfini (A-E) bul ve numarayla eşleştir.
            Cevaplar şu biçimlerden HERHANGİ BİRİNDE olabilir:
            1) Liste: "1.A 2.B 3.C" veya alt alta "1.A" satırları
            2) Tablo: sütun/satır halinde numaralar ve harfler
            3) Açıklamalı: cevaplar bölümünde "Cevap A", "Cevap: A", "Yanıt B", "Doğru Cevap: D" şeklinde
            4) Birden fazla test bloğu: numaralandırmayı test başına sıfırlama, ZİNCİRLEME devam ettir
               (Test 1, 17. soruda bittiyse Test 2'nin ilk cevabı 18 olur).
            Görselde hiç cevap harfi yoksa boş nesne döndür: {}
            Yanıt olarak SADECE geçerli bir JSON nesnesi döndür.
            Başka hiçbir açıklama yazma ve ```json gibi markdown blokları kullanma.
            Beklenen format: {"1":"A", "2":"B", "18":"C"}"""

            import threading
            def _gemini_call(model, payload, box):
                try:
                    box['r'] = model.generate_content(payload)
                except Exception as e:
                    box['e'] = e

            MODELLER = ['gemini-2.5-flash', 'gemini-2.5-flash-lite', 'gemini-flash-latest']
            raw_text, son_hata = None, None
            payload = [prompt, {"mime_type": "image/png", "data": img_bytes}]
            for model_adi in MODELLER:
                try:
                    model = genai.GenerativeModel(model_adi)
                    box = {}
                    t = threading.Thread(target=_gemini_call, args=(model, payload, box), daemon=True)
                    t.start()
                    t.join(timeout=40)  # 40 sn sigortası: takılırsa sonraki modele geç
                    if t.is_alive():
                        son_hata = f"{model_adi}: zaman aşımı (40 sn)"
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
                return {"success": False, "error": f"Tüm modeller denendi ama başarısız: {son_hata}"}

            # KARAKUTU: AI'nın ham yanıtını kaydet (teşhis için)
            try:
                with open(os.path.join(base_data_dir, "ai_debug.txt"), "w", encoding="utf-8") as dbg:
                    dbg.write(f"Sayfa: {page_num}\n--- AI HAM YANIT ---\n{raw_text}\n")
            except Exception:
                pass

            match = re.search(r'\{.*\}', raw_text, re.DOTALL)
            if not match:
                return {"success": False, "error": "Yapay zeka bu sayfada cevap anahtarı bulamadı."}
            parsed_key = json.loads(match.group(0))

            # ESNEK TEMİZLİK: "A)", "Cevap A", "a" gibi değerleri de yakala
            cleaned_key = {}
            for k, v in parsed_key.items():
                if not isinstance(v, str):
                    continue
                letters = [ch for ch in v.upper() if ch in "ABCDE"]
                k_num = re.search(r'\d+', str(k))
                if letters and k_num:
                    cleaned_key[k_num.group(0)] = letters[-1]

            if not cleaned_key:
                return {"success": False, "error": "Yapay zeka geçerli cevap harfleri (A-E) çıkaramadı."}
            return {"success": True, "key": cleaned_key}
        except Exception as e:
            return {"success": False, "error": str(e)}

if __name__ == '__main__':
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
            if center_y < rect.top: center_y = rect.top + 10
        except Exception as e:
            print(f"Windows pencere konumlandırma hatası: {e}")
    
    api = Api()
    window = webview.create_window(
        'Dijital Optik - Akıllı Kütüphane PRO', 
        f'http://127.0.0.1:{current_port}/index.html', 
        width=window_width, height=window_height, x=center_x, y=center_y
    )
    api.window = window
    window.expose(
        api.get_library,
        api.select_and_parse_pdf,
        api.load_book_data,
        api.save_book_data,
        api.export_txt,
        api.extract_key_with_ai,
        api.ocr_parse_page,
        api.get_ocr_status
    )
    
    webview.start(debug=False)
    
    if os.path.exists(CURRENT_PDF_PATH):
        try:
            os.remove(CURRENT_PDF_PATH)
        except Exception as e:
            print(f"Geçici current.pdf temizlenemedi: {e}")