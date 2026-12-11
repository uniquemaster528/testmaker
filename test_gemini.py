import google.generativeai as genai
import os

api_key = os.environ.get("GEMINI_API_KEY", "").strip()
if not api_key:
    secret_path = os.path.join(os.environ.get('APPDATA', ''), "DijitalOptikPro", "gemini_key.txt")
    if os.path.exists(secret_path):
        with open(secret_path, "r") as f:
            api_key = f.read().strip()

genai.configure(api_key=api_key)

print("=== HESABINIZDA AKTİF OLAN MODELLER ===")
for m in genai.list_models():
    if 'generateContent' in m.supported_generation_methods:
        print(f"  • {m.name}")