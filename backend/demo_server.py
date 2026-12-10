"""python -m backend.demo_server: yalnızca yerel, dış ağ erişimi kapalı demo."""
import os
import uvicorn

if __name__ == "__main__":
    os.environ["SEO_EXAMPLE_MODE"] = "1"
    os.environ["SEO_DISABLE_WORKER"] = "1"
    os.environ.setdefault("SEO_COOKIE_SECURE", "0")
    os.environ.setdefault("SEO_ORIGIN", "http://127.0.0.1:18614")
    print("EZAR.TR SEO Paneli: http://127.0.0.1:18614 — yerel örnek giriş: ezar / ezar-demo-password-2026")
    uvicorn.run("backend.app:app", host="127.0.0.1", port=18614)
