# 🎯 Dijital Optik — Akıllı Test Kütüphanesi PRO

PDF tabanlı test kitaplarını **akıllı dijital optik forma** dönüştüren masaüstü
uygulama. Kitabı yüklersin; sistem şıkları kendi bulur, sen işaretlersin,
yapay zeka cevap anahtarını okur, netin anında hesaplanır.

---

## ✨ Özellikler

- 📚 **Kütüphane:** Kitaplar bir kez eklenir, sonsuza kadar kalıcı (APPDATA).
- 🔍 **Otomatik şık tespiti:** Dijital PDF'lerde pdfplumber, taramalarda RapidOCR.
- 🛡️ **Tamir Motoru (v8):** Eksik/kayıp şıkları geometriden sentezler (kesikli kutu = tahmini).
- 🤖 **Yapay zeka cevap anahtarı:** Gemini Vision; liste, tablo, "Cevap A" açıklamalı
  formatların hepsini okur; çoklu sayfa (örn. `5-7` veya `5,6,7`) destekler.
- ⏳ **Sınav simülasyonu:** Süre sayacı, duraklat/bitir, otomatik değerlendirme.
- 🔄 **Odak Modu:** Yanlışlar dışındaki her şey kilitlenir, sadece hatalarınla baş başa kalırsın.
- 🎤 **Sesli cevap girişi:** "5 Adana 7 Bursa" → 5.A 7.B (Türkçe şehir kodları).
- 🛠️ **Tanrı Modu:** Şık ekle/sil/kaydır — son güvenlik kemeri.
- 💾 **Otomatik kayıt + TXT yedek** alma/verme.

---

## 🧠 Sistemin Mantığı (Algılama Hattı)

### 1) Belirteç Avcısı

OCR/pdfplumber ham kelimeleri üretir. `CHOICE_CHAR_MAP` ile OCR çöpleri
normalize edilir (`Ç)→C`, `G)→C`, `(→C`), tam genişlik `）` tanınır,
`merge_split_tokens` ayrı düşen `E` + `)` parçalarını evlendirir.

### 2) Logo Kalkanı

Aynı x hizasında alt alta dizilmiş tek harfler içinde **A-E dışında harf**
varsa (PEGEM, AKADEMİ gibi) o sütun logo ilan edilir ve reddedilir.

### 3) Beyaz Kanal Sütun Dedektörü

Sütun çizgisi, A bantları arasındaki pencerede **şıkların gerçek boşluğuna**
konur — böylece sol sorunun kendi C şıkkı sağ sütuna "göç edemez".

### 4) Okuma Sırası Yürüyüşü (v2)

Şıklar satır↓ / sol→sağ gezilir; her `A` yeni soru, dizi gerilerse
(E'den sonra B) yeni soru başlar. Evrensel kural: **okuma sırası = A→E**.

### 5) Tamir Motoru (v8)

Tek eksik harfli gruplarda yerleşim imzasından koordinat sentezlenir:
dikey delik, 3-2'de kayıp C/E, 2-2-1'de kayıp C/E. Sentezlenen kutular
`estimated` bayrağıyla **kesikli** çizilir (dürüstlük ilkesi).

---

## 🤖 Yapay Zeka Cevap Anahtarı

- Sayfa 120 DPI'da resme çevrilir → Gemini'ye gönderilir.
- Model fallback: `2.5-flash → 2.5-flash-lite → flash-latest` (40 sn sigortalı).
- Çoklu sayfada numara **çakışması yoksa** birleştirilir, **varsa** zincirlenir
  (her sayfa kendi testini 1'den numaralandırıyorsa otomatik ofset).
- Anahtar **kodda değil**, `AppData/DijitalOptikPro/gemini_key.txt`'dedir
  → GitHub'a sızmaz.
- Teşhis için `ai_debug.txt` (AI ham yanıtı) ve `ocr_debug.txt` (OCR karakutusu).

---

## 🗂️ Veri Mimarisi

| Konum                                              | İçerik                         |
| -------------------------------------------------- | ------------------------------ |
| `AppData/Roaming/DijitalOptikPro/kayitli_testler/` | Kitap PDF + JSON koordinatları |
| `.../cevaplar/`                                    | TXT yedekler                   |
| `.../gemini_key.txt`                               | API anahtarı (kasa)            |
| `.../ocr_debug.txt` / `ai_debug.txt`               | Karakutular                    |

> Kod `Program Files`'ta bile çökmez: tüm yazma işlemleri APPDATA'dadır.
> `sanitize_filename` ile `../` sızıntıları engellenir.

---

## ⚙️ Kurulum

```bash
pip install pywebview pdfplumber pymupdf google-generativeai
pip install rapidocr-onnxruntime   # opsiyonel yerel OCR
python app.py
```

🏁 Sürüm Tarihi (Milestones)
Sürüm
Kazanım
v1.0
Güvenlik + APPDATA mimarisi + temel optik
v1.1
Doğru PDF.js (3.11.174 UMD)
v1.2
AI cevap anahtarı sahada doğrulandı
v1.3
RapidOCR hibrit + 📡 butonu
v1.4
Beyaz kanal dedektörü (C hırsızlığı bitti)
v1.5
Logo kalkanı + tam genişlik ） desteği
v1.6
Karakutu altyapısı (ocr_debug)
v1.7
Şablonsuz tamir: okuma sırası sözleşmesi
v1.8
İmza tabanlı sentez (v8) → %99 doğruluk

Bu proje bir yapay zeka ile insanın satır satır dedektiflik yaparak
inşa ettiği bir el sanatıdır. ️‍️❤️
