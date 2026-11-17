"""快速检查：Gemini 后端（Vertex / API Key）能否正常调用。用法: .venv/bin/python -m checks.check_api（在仓库根目录）"""
import os
from dotenv import load_dotenv
from gemini_client import make_client, model_name

load_dotenv()
client = make_client()
print("live model:", model_name()); print("backend:", os.getenv("GEMINI_BACKEND","vertex"), "| project:", os.getenv("GOOGLE_CLOUD_PROJECT"), "| location:", os.getenv("GOOGLE_CLOUD_LOCATION","us-central1"))
try:
    r = client.models.generate_content(
        model=os.getenv("CHECK_MODEL", "gemini-2.5-flash"),
        contents="Reply with exactly: READY",
    )
    print("✅ API OK ->", r.text.strip())
except Exception as e:
    print("❌ API 调用失败:", type(e).__name__, str(e)[:400])
