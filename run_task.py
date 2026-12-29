import os
import re
import json
import time
import hmac
import hashlib
import base64
from urllib.parse import urlparse
import requests
from playwright.sync_api import sync_playwright

MAX_STEPS = 4
_CACHED_GROQ_MODELS = None
_CACHED_GEMINI_MODELS = None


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


def is_safe_url(raw_url: str) -> bool:
    try:
        u = urlparse(raw_url)
        if u.scheme not in ("http", "https"):
            return False
        host = (u.hostname or "").lower()
        if not host or host in ("localhost", "::1", "0.0.0.0") or host.endswith((".local", ".internal")):
            return False
        if re.match(r"^(127\.|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[0-1])\.)", host):
            return False
        return True
    except Exception:
        return False


def parse_json_loose(text: str):
    s = (text or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", s)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return None


def get_groq_models(groq_key: str):
    global _CACHED_GROQ_MODELS
    if _CACHED_GROQ_MODELS is not None:
        return _CACHED_GROQ_MODELS
    try:
        r = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {groq_key}"},
            timeout=10,
        )
        if not r.ok:
            print(f"LLM_ERR: Groq /models HTTP {r.status_code} {r.text[:120]}")
            _CACHED_GROQ_MODELS = []
            return []
        ids = [m.get("id", "") for m in r.json().get("data", []) if m.get("id")]
        skip = ("whisper", "guard", "tts", "playai", "orpheus", "safeguard", "compound", "embed")
        chat_ids = [i for i in ids if not any(s in i.lower() for s in skip)]
        preferred = [
            "meta-llama/llama-4-maverick-17b-128e-instruct",
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "qwen/qwen3-32b",
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
        ]
        ordered = [p for p in preferred if p in chat_ids]
        ordered += [i for i in chat_ids if i not in ordered]
        _CACHED_GROQ_MODELS = ordered[:4]
        print("Groq models:", _CACHED_GROQ_MODELS)
        return _CACHED_GROQ_MODELS
    except Exception as e:
        print(f"LLM_ERR: Groq /models {type(e).__name__}")
        _CACHED_GROQ_MODELS = []
        return []


def get_gemini_models(gemini_key: str):
    global _CACHED_GEMINI_MODELS
    if _CACHED_GEMINI_MODELS is not None:
        return _CACHED_GEMINI_MODELS
    try:
        r = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": gemini_key},
            timeout=10,
        )
        if not r.ok:
            print(f"LLM_ERR: Gemini /models HTTP {r.status_code} {r.text[:120]}")
            _CACHED_GEMINI_MODELS = []
            return []
        skip = ("embedding", "aqa", "imagen", "veo", "tts", "audio", "robotics", "computer-use", "image", "live")
        usable = []
        for m in r.json().get("models", []):
            name = (m.get("name") or "").replace("models/", "")
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" in methods and name and not any(s in name.lower() for s in skip):
                usable.append(name)
        flash = sorted([n for n in usable if "flash" in n.lower()], reverse=True)
        other = [n for n in usable if n not in flash]
        _CACHED_GEMINI_MODELS = (flash + other)[:4]
        print("Gemini models:", _CACHED_GEMINI_MODELS)
        return _CACHED_GEMINI_MODELS
    except Exception as e:
        print(f"LLM_ERR: Gemini /models {type(e).__name__}")
        _CACHED_GEMINI_MODELS = []
        return []


def ask_llm_json(system_prompt: str, user_prompt: str):
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not groq_key and not gemini_key:
        print("LLM_ERR: Both GROQ_API_KEY and GEMINI_API_KEY are empty!")
        return None

    if groq_key:
        for model in get_groq_models(groq_key):
            try:
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": 900,
                    "response_format": {"type": "json_object"},
                }
                r = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=20,
                )
                if r.status_code == 400:
                    payload.pop("response_format", None)
                    r = requests.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
                        json=payload,
                        timeout=20,
                    )
                if r.ok:
                    content = r.json()["choices"][0]["message"]["content"]
                    parsed = parse_json_loose(content)
                    if parsed:
                        return parsed
                    print(f"LLM_ERR: Groq/{model} invalid JSON")
                else:
                    print(f"LLM_ERR: Groq/{model} HTTP {r.status_code} {r.text[:120]}")
            except Exception as e:
                print(f"LLM_ERR: Groq/{model} {type(e).__name__}")

    if gemini_key:
        for model in get_gemini_models(gemini_key):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": gemini_key, "Content-Type": "application/json"},
                    json={
                        "systemInstruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                        "generationConfig": {
                            "temperature": 0.2,
                            "maxOutputTokens": 900,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=20,
                )
                if r.ok:
                    parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    txt = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                    parsed = parse_json_loose(txt)
                    if parsed:
                        return parsed
                    print(f"LLM_ERR: Gemini/{model} invalid JSON")
                else:
                    print(f"LLM_ERR: Gemini/{model} HTTP {r.status_code} {r.text[:120]}")
            except Exception as e:
                print(f"LLM_ERR: Gemini/{model} {type(e).__name__}")
    return None


def get_page_snapshot(page):
    return page.evaluate(r"""() => {
      document.querySelectorAll('[data-kairo-id]').forEach(el => el.removeAttribute('data-kairo-id'));
      const els = [];
      let idx = 0;
      const seen = new Set();
      const groups = [
        'input[type="search"], input[name*="search" i], input[aria-label*="search" i], input[type="text"], input:not([type]), textarea',
        'button, [role="button"], input[type="submit"]',
        'a[href], select'
      ];
      for (const sel of groups) {
        for (const el of document.querySelectorAll(sel)) {
          if (idx >= 60) break;
          if (seen.has(el)) continue;
          const tag = el.tagName.toLowerCase();
          const type = (el.getAttribute('type') || '').toLowerCase();
          if (tag === 'input' && ['hidden', 'checkbox', 'radio'].includes(type)) continue;
          const rect = el.getBoundingClientRect();
          if (rect.width < 8 || rect.height < 8) continue;
          const style = window.getComputedStyle(el);
          if (style.visibility === 'hidden' || style.display === 'none' || parseFloat(style.opacity) === 0) continue;
          seen.add(el);
          el.setAttribute('data-kairo-id', String(idx));
          const label = (el.innerText || el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('name') || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 60);
          const href = tag === 'a' ? (el.getAttribute('href') || '').slice(0, 80) : '';
          if (label || tag === 'input' || tag === 'textarea') {
            els.push(`[${idx}] <${tag}${type ? ':' + type : ''}> ${label}${href ? ' -> ' + href : ''}`);
            idx++;
          }
        }
        if (idx >= 60) break;
      }
      const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 3500);
      return { title: document.title || '', url: location.href, text, elements: els };
    }""")


def take_compact_screenshot(page) -> str:
    for q in (70, 50, 35):
        jpg = page.screenshot(type="jpeg", quality=q)
        b64 = base64.b64encode(jpg).decode("utf-8")
        if len(b64) < 420_000:
            return b64
    return ""


SYSTEM_PROMPT = """You are Kairo's autonomous cloud browser agent controlling a REAL Playwright browser.
Given the user's task and the current page state (URL, title, visible text, and interactive elements indexed by [id]), return ONLY ONE valid JSON object:

1. To type in a search box or input field (set submit=true to press Enter):
{"action": "type", "id": 0, "text": "search query", "submit": true}

2. To click a button or link:
{"action": "click", "id": 3, "reason": "short note"}

3. To scroll down to load more content:
{"action": "scroll", "direction": "down"}

4. To navigate to another public https URL:
{"action": "goto", "url": "https://..."}

5. ONLY when the browser is ALREADY on the exact target page showing the requested info:
{"action": "done", "answer": "رد مختصر وذكي باللهجة المصرية مبني فقط على محتوى الصفحة الحالية"}

CRITICAL RULES:
- If the user asks to search for something (e.g. "ابحث عن X" or "Search for X"), you MUST actually use "type" in the search input and reach the target article/page BEFORE returning "done". NEVER answer from memory while still on a homepage or Main_Page!
- The system AUTOMATICALLY captures and sends a screenshot of the final page to the user. NEVER say you cannot take screenshots or do not have internet access.
- Write the final "answer" in clear, natural Egyptian Arabic (or English if the user asked in English)."""


def run():
    job_id = os.getenv("JOB_ID", "manual-test")
    user_id = os.getenv("USER_ID", "")
    platform = os.getenv("PLATFORM", "telegram")
    url = normalize_url(os.getenv("TASK_SITE", "https://example.com"))
    task_prompt = (os.getenv("TASK_PROMPT") or "لخّص محتوى الصفحة").strip()
    callback_url = os.getenv("CALLBACK_URL", "")
    secret = os.getenv("BROWSER_AGENT_SECRET", "")

    status = "completed"
    text = ""
    error = ""
    screenshot_b64 = ""

    try:
        if not is_safe_url(url):
            raise ValueError("Blocked unsafe URL")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1280, "height": 720},
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            )
            page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception as nav_err:
                print(f"Initial goto warning: {type(nav_err).__name__}: {str(nav_err)[:120]}")
            page.wait_for_timeout(1500)

            history_log = []
            final_answer = ""

            for step in range(1, MAX_STEPS + 1):
                snap = get_page_snapshot(page)
                print(f"Step {step} url:", snap["url"])
                print(f"Step {step} top els:", snap["elements"][:4])
                user_msg = (
                    f"User Task: {task_prompt}\n"
                    f"Step: {step}/{MAX_STEPS}\n"
                    f"Previous steps: {', '.join(history_log) if history_log else 'none'}\n"
                    f"URL: {snap['url']}\n"
                    f"Title: {snap['title']}\n\n"
                    f"Interactive Elements:\n" + ("\n".join(snap["elements"]) or "(none)") + "\n\n"
                    f"Visible Page Text:\n{snap['text']}"
                )
                decision = ask_llm_json(SYSTEM_PROMPT, user_msg)
                if not decision or not isinstance(decision, dict):
                    break

                act = str(decision.get("action", "done")).lower()
                print(f"Step {step} action:", act)

                try:
                    if act == "done":
                        final_answer = str(decision.get("answer", "")).strip()
                        break
                    elif act == "click" and decision.get("id") is not None:
                        loc = page.locator(f"[data-kairo-id='{int(decision['id'])}']").first
                        try:
                            loc.click(timeout=6000)
                        except Exception:
                            loc.click(force=True, timeout=4000)
                        page.wait_for_timeout(2000)
                        history_log.append(f"clicked [{decision['id']}]")
                    elif act == "type" and decision.get("id") is not None:
                        loc = page.locator(f"[data-kairo-id='{int(decision['id'])}']").first
                        loc.scroll_into_view_if_needed(timeout=5000)
                        loc.click(force=True, timeout=5000)
                        loc.fill(str(decision.get("text", "")), timeout=8000)
                        if decision.get("submit", True):
                            before_url = page.url
                            page.wait_for_timeout(500)
                            loc.press("Enter", timeout=5000)
                            page.wait_for_timeout(2500)
                            if page.url == before_url:
                                try:
                                    page.keyboard.press("Enter")
                                    page.wait_for_timeout(2000)
                                except Exception:
                                    pass
                        else:
                            page.wait_for_timeout(1500)
                        history_log.append(f"typed in [{decision['id']}]")
                    elif act == "scroll":
                        dy = 700 if decision.get("direction", "down") == "down" else -700
                        page.mouse.wheel(0, dy)
                        page.wait_for_timeout(1200)
                        history_log.append("scrolled")
                    elif act == "goto" and decision.get("url"):
                        target = normalize_url(str(decision["url"]))
                        if is_safe_url(target):
                            page.goto(target, wait_until="domcontentloaded", timeout=20000)
                            page.wait_for_timeout(1500)
                            history_log.append("navigated")
                        else:
                            break
                    else:
                        break
                except Exception as step_err:
                    print(f"Step {step} ({act}) failed: {type(step_err).__name__}: {str(step_err)[:140]}")
                    history_log.append(f"{act} failed ({type(step_err).__name__})")
                    continue

            snap = get_page_snapshot(page)
            if not final_answer:
                summary_dec = ask_llm_json(
                    "You are summarizing the currently open webpage for the user in concise Egyptian Arabic. "
                    "A screenshot is already sent automatically by the system—NEVER apologize about screenshots or internet access. "
                    "Return JSON: {\"answer\": \"...\"}",
                    f"Task: {task_prompt}\nTitle: {snap['title']}\nURL: {snap['url']}\nText:\n{snap['text']}",
                )
                if summary_dec and summary_dec.get("answer"):
                    final_answer = str(summary_dec["answer"]).strip()
                else:
                    final_answer = f"العنوان: {snap['title']}\n\nمقتطف:\n{snap['text'][:700]}"

            screenshot_b64 = take_compact_screenshot(page)
            text = f"🌐 {snap['title'] or snap['url']}\n🔗 {snap['url']}\n\n{final_answer}"
            browser.close()
    except Exception as e:
        status = "failed"
        error = f"{type(e).__name__}: {str(e)[:200]}"
        print("FATAL:", error)
        text = f"❌ فشل تنفيذ المهمة على المتصفح: {type(e).__name__}"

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
            "text": text[:3500],
            "screenshot_b64": screenshot_b64,
        }
        if error:
            payload["error"] = error
        res = requests.post(callback_url, json=payload, timeout=20)
        print("Callback HTTP:", res.status_code)
    else:
        print("Finished (no callback):", status)


if __name__ == "__main__":
    run()
