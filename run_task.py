import os
import time
import hmac
import hashlib
import base64
import requests
from playwright.sync_api import sync_playwright

def sign_callback(secret: str, job_id: str, user_id: str, ts: int) -> str:
    msg = f"callback:{job_id}.{user_id}.{ts}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()

def normalize_url(site: str) -> str:
    s = (site or "").strip()
    if not s:
        return "https://example.com"
    if not s.startswith(("http://", "https://")):
        return "https://" + s
    return s

def run():
    job_id = os.getenv("JOB_ID", "manual-test")
    user_id = os.getenv("USER_ID", "")
    platform = os.getenv("PLATFORM", "telegram")
    url = normalize_url(os.getenv("TASK_SITE", "https://example.com"))
    callback_url = os.getenv("CALLBACK_URL", "")
    secret = os.getenv("BROWSER_AGENT_SECRET", "")

    status = "completed"
    text = ""
    error = ""
    screenshot_b64 = ""

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 720})
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)

            title = page.title()
            body_text = page.inner_text("body")[:2500].strip()
            # JPEG بجودة 70 عشان يفضل أصغر من حد 512KB في الـ callback
            jpg_bytes = page.screenshot(type="jpeg", quality=70)
            screenshot_b64 = base64.b64encode(jpg_bytes).decode("utf-8")

            text = f"العنوان: {title}\nالرابط: {page.url}\n\nملخص المحتوى:\n{body_text[:900]}"
            browser.close()
    except Exception as e:
        status = "failed"
        error = f"{type(e).__name__}: {str(e)[:200]}"
        text = f"❌ فشل فتح الموقع: {type(e).__name__}"

    if callback_url and secret and user_id:
        ts = int(time.time())
        token = sign_callback(secret, job_id, user_id, ts)
        payload = {
            "job_id": job_id,
            "user_id": user_id,
            "platform": platform,
            "ts": ts,
            "token": token,
            "status": status,
            "text": text,
            "screenshot_b64": screenshot_b64 if len(screenshot_b64) < 420_000 else "",
        }
        if error:
            payload["error"] = error
        res = requests.post(callback_url, json=payload, timeout=20)
        print("Callback HTTP:", res.status_code)
    else:
        print("Finished (no callback configured):", status)

if __name__ == "__main__":
    run()
