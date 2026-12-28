import os
import base64
import requests
from playwright.sync_api import sync_playwright

def run():
    url = os.getenv("TASK_URL", "https://example.com")
    prompt = os.getenv("TASK_PROMPT", "")
    chat_id = os.getenv("CHAT_ID", "")
    platform = os.getenv("PLATFORM", "telegram")
    callback_url = os.getenv("CALLBACK_URL", "")
    secret = os.getenv("BROWSER_AGENT_SECRET", "")

    result_text = ""
    screenshot_b64 = ""
    status = "success"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 720})
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)

            # هنا تقدر تنادي منطق kairo_browser_agent بتاعك (LangGraph / LLM)
            title = page.title()
            body_text = page.inner_text("body")[:3000]
            png_bytes = page.screenshot(type="png")
            screenshot_b64 = base64.b64encode(png_bytes).decode("utf-8")

            result_text = f"العنوان: {title}\n\nمقتطف من الصفحة:\n{body_text[:800]}"
            browser.close()
    except Exception as e:
        status = "error"
        result_text = f"حصل خطأ أثناء فتح الصفحة: {type(e).__name__}"

    if callback_url:
        requests.post(
            callback_url,
            headers={
                "Content-Type": "application/json",
                "x-kairo-secret": secret,
            },
            json={
                "status": status,
                "chat_id": chat_id,
                "platform": platform,
                "result": result_text,
                "screenshot_b64": screenshot_b64,
            },
            timeout=20,
        )

    print(f"Task finished with status: {status}")

if __name__ == "__main__":
    run()
