#!/usr/bin/env python3
"""
LexPrep news agent.

1. Reads RSS feeds (agent/sources.json) and, if USE_SEARCH=1 and a Gemini key exists, asks Gemini + Google Search
   for extra important stories.
2. One AI drafts an exam-oriented digest (BJS / BCS / Bar): news items + MCQ quiz, in Bangla.
3. A DIFFERENT AI checks the draft against the source text; flagged items/questions are dropped.
4. Writes digests/YYYY-MM-DD.json (+ digests/index.json). The LexPrep app downloads these files.

AI providers rotate: the draft provider changes every day, the other one verifies, and if a provider fails
(limit reached, error) the next one takes over. Keys come from environment variables (GitHub Secrets):
  GEMINI_API_KEY, ANTHROPIC_API_KEY      (set one or both)
Also: OPENROUTER_MODELS="model1,model2" (each model joins the rotation), GROQ_API_KEY, OPENROUTER_API_KEY, MISTRAL_API_KEY, and GITHUB_TOKEN (provider "github", needs models: read)
Optional: AI_PROVIDERS="gemini,anthropic,groq,github"  GEMINI_MODEL  ANTHROPIC_MODEL  USE_SEARCH  MAX_CANDIDATES
          N_BD N_INTL N_GK N_QUIZ  FAKE_AI=1 (offline test, no network)
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "digests")
UA = {"User-Agent": "Mozilla/5.0 (LexPrepNewsAgent; +https://github.com)"}
BDT = datetime.timezone(datetime.timedelta(hours=6))

N_BD = int(os.environ.get("N_BD") or "10")
N_INTL = int(os.environ.get("N_INTL") or "6")
N_GK = int(os.environ.get("N_GK") or "5")
N_QUIZ = int(os.environ.get("N_QUIZ") or "15")
MAX_CANDIDATES = int(os.environ.get("MAX_CANDIDATES") or "150")
FAKE = os.environ.get("FAKE_AI") == "1"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- collecting
def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def strip_tags(text):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def parse_date(text):
    from email.utils import parsedate_to_datetime
    try:
        d = parsedate_to_datetime(text)
    except Exception:
        try:
            d = datetime.datetime.fromisoformat((text or "").replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d


def fetch_feed(feed):
    raw = http_get(feed["url"])
    root = ET.fromstring(raw)
    out = []
    for item in list(root.iter("item")) + list(root.iter("{http://www.w3.org/2005/Atom}entry")):
        def tx(tag):
            e = item.find(tag)
            if e is None:
                e = item.find("{http://www.w3.org/2005/Atom}" + tag)
            return (e.text or "") if e is not None else ""
        link = tx("link")
        if not link:
            le = item.find("{http://www.w3.org/2005/Atom}link")
            link = le.get("href", "") if le is not None else ""
        when = parse_date(tx("pubDate") or tx("published") or tx("updated"))
        out.append({
            "source": feed["name"], "hint": feed.get("hint", ""), "title": strip_tags(tx("title")),
            "link": link.strip(), "summary": strip_tags(tx("description") or tx("summary"))[:400], "when": when,
        })
    return out


def collect_rss(hours=48):
    with open(os.path.join(ROOT, "agent", "sources.json"), encoding="utf-8") as f:
        feeds = json.load(f)["feeds"]
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
    items, seen = [], set()
    for feed in feeds:
        try:
            got = fetch_feed(feed)
        except Exception as e:  # a broken feed must not stop the run
            log("feed failed:", feed["name"], e)
            continue
        n = 0
        for it in got:
            if not it["title"]:
                continue
            if it["when"] is not None and it["when"] < cutoff:
                continue
            key = re.sub(r"\W+", "", it["title"].lower())[:60]
            if key in seen:
                continue
            seen.add(key)
            items.append(it)
            n += 1
        log("feed ok:", feed["name"], n)
    # keep a balanced mix of sources
    by_src = {}
    for it in items:
        by_src.setdefault(it["source"], []).append(it)
    mixed, i = [], 0
    while len(mixed) < MAX_CANDIDATES and any(by_src.values()):
        for k in list(by_src):
            if by_src[k]:
                mixed.append(by_src[k].pop(0))
                if len(mixed) >= MAX_CANDIDATES:
                    break
    return mixed


# ---------------------------------------------------------------- AI providers
class ProviderError(Exception):
    def __init__(self, msg, code=0):
        super().__init__(msg)
        self.code = code


def post_json(url, headers, body, timeout=120):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError("HTTP %s %s" % (e.code, e.read().decode("utf-8", "replace")[:300]), e.code)
    except Exception as e:
        raise ProviderError(str(e))


def call_gemini(system, prompt, want_json=True, search=False):
    key = os.environ["GEMINI_API_KEY"]
    model = (os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 32000},
    }
    if search:
        body["tools"] = [{"google_search": {}}]
    elif want_json:
        body["generationConfig"]["responseMimeType"] = "application/json"
    res = post_json("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model,
                    {"x-goog-api-key": key}, body)
    try:
        return "".join(p.get("text", "") for p in res["candidates"][0]["content"]["parts"])
    except Exception:
        raise ProviderError("empty Gemini answer: %s" % json.dumps(res)[:200])


def call_anthropic(system, prompt, want_json=True, search=False):
    key = os.environ["ANTHROPIC_API_KEY"]
    model = (os.environ.get("ANTHROPIC_MODEL") or "claude-haiku-5-5")
    res = post_json("https://api.anthropic.com/v1/messages",
                    {"x-api-key": key, "anthropic-version": "2023-06-01"},
                    {"model": model, "max_tokens": 16000, "system": system,
                     "messages": [{"role": "user", "content": prompt}]})
    try:
        return "".join(b.get("text", "") for b in res["content"] if b.get("type") == "text")
    except Exception:
        raise ProviderError("empty Anthropic answer: %s" % json.dumps(res)[:200])


def make_openai_style(url, model_env, default_model, extra=None):
    """Groq, GitHub Models, OpenRouter, Mistral... all speak the same chat-completions format."""
    def call(system, prompt, want_json=True, search=False, _env=None):
        key = os.environ[_env]
        body = {"model": os.environ.get(model_env) or default_model, "temperature": 0.3,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        if want_json:
            body["response_format"] = {"type": "json_object"}
        res = post_json(url, {"authorization": "Bearer " + key, **(extra or {})}, body, timeout=60)
        try:
            return res["choices"][0]["message"]["content"]
        except Exception:
            raise ProviderError("empty answer: %s" % json.dumps(res)[:200])
    return call


def _wrap(fn, env):
    return lambda system, prompt, want_json=True, search=False: fn(system, prompt, want_json, search, _env=env)


CALLERS = {
    "gemini": call_gemini,
    "anthropic": call_anthropic,
    "groq": _wrap(make_openai_style("https://api.groq.com/openai/v1/chat/completions", "GROQ_MODEL", "llama-3.3-70b-versatile"), "GROQ_API_KEY"),
    "github": _wrap(make_openai_style("https://models.github.ai/inference/chat/completions", "GITHUB_MODEL", "openai/gpt-4.1-mini"), "GITHUB_TOKEN"),
    "openrouter": _wrap(make_openai_style("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free"), "OPENROUTER_API_KEY"),
    "mistral": _wrap(make_openai_style("https://api.mistral.ai/v1/chat/completions", "MISTRAL_MODEL", "mistral-small-latest"), "MISTRAL_API_KEY"),
}
KEYS = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "groq": "GROQ_API_KEY", "github": "GITHUB_TOKEN",
        "openrouter": "OPENROUTER_API_KEY", "mistral": "MISTRAL_API_KEY"}


def available_groups():
    want = [p.strip() for p in (os.environ.get("AI_PROVIDERS") or "gemini,anthropic,groq,github,openrouter").split(",") if p.strip()]
    if FAKE:
        return [["fake_a"], ["fake_b"]]
    out = []
    for p in want:
        if p in CALLERS and os.environ.get(KEYS[p]):
            if p == "openrouter":
                models = os.environ.get("OPENROUTER_MODELS") or OPENROUTER_DEFAULT_MODELS
                out.append(["or:" + m.strip() for m in models.split(",") if m.strip()])
            else:
                out.append([p])
    return out


def available_providers():
    return [n for g in available_groups() for n in g]


def get_caller(name):
    """'or:<model>' = one OpenRouter model, so one OpenRouter key can rotate over many models."""
    if name.startswith("or:"):
        model = name[3:]
        base = make_openai_style("https://openrouter.ai/api/v1/chat/completions", "_UNUSED_", model)
        return _wrap(base, "OPENROUTER_API_KEY")
    return CALLERS[name]


OPENROUTER_DEFAULT_MODELS = "meta-llama/llama-3.3-70b-instruct:free,deepseek/deepseek-chat-v3-0324:free,mistralai/mistral-small-3.2-24b-instruct:free"


def extract_json(text):
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no JSON in answer")
    return json.loads(text[a:b + 1])


def ask(order, system, prompt, expect_json=True, search=False, budget=540):
    """Tries the providers in [order]; returns (provider, parsed_or_text). Retries once on temporary errors."""
    last = None
    deadline = time.time() + budget  # never let one step run forever
    or_tried = 0
    for name in order:
        if name.startswith("or:"):
            or_tried += 1
            if or_tried > 5:
                continue  # many free models fail together; do not burn the whole budget on them
        if time.time() > deadline:
            last = last or RuntimeError("time budget used up")
            break
        waits = [20] if name.startswith("or:") else [20, 45, 90, 150]  # temporary overload (503/429) is common: wait and retry
        attempt = 0
        while True:
            try:
                if name.startswith("fake"):
                    text = fake_answer(prompt)
                else:
                    text = get_caller(name)(system, prompt, want_json=expect_json, search=search)
                return name, (extract_json(text) if expect_json else text)
            except (ProviderError, ValueError, json.JSONDecodeError) as e:
                last = e
                code = getattr(e, "code", 0)
                log("provider %s failed (try %d): %s" % (name, attempt + 1, str(e)[:200]))
                temporary = code in (0, 408, 429, 500, 502, 503, 504)
                if not temporary or attempt >= len(waits) or time.time() + waits[attempt] > deadline:
                    break  # permanent error (bad key, no credit, wrong model) or out of retries: next provider
                time.sleep(0 if FAKE else waits[attempt])
                attempt += 1
    raise RuntimeError("all providers failed: %s" % last)


# ---------------------------------------------------------------- prompts
SYSTEM = (
    "তুমি বাংলাদেশের BJS (বিচার বিভাগীয় সার্ভিস), BCS ও বার কাউন্সিল পরীক্ষার্থীদের জন্য চলতি ঘটনা সম্পাদক। "
    "শুধু দেওয়া সূত্রের তথ্য ব্যবহার করো, নিজের থেকে তারিখ, সংখ্যা বা নাম যোগ কোরো না। নিশ্চিত না হলে বাদ দাও। "
    "উত্তর শুধু একটি JSON অবজেক্ট। ভাষা বাংলা (প্রয়োজনে ইংরেজি নাম)।"
)


def candidates_text(cands):
    lines = []
    for i, c in enumerate(cands):
        lines.append("[%d] (%s) %s — %s" % (i, c["source"], c["title"], c["summary"]))
    return "\n".join(lines)


def draft_prompt(cands, today):
    return (
        "আজ %s। নিচে গত ৪৮ ঘণ্টার খবরের তালিকা (নম্বরসহ)। পরীক্ষার দৃষ্টিকোণে সবচেয়ে গুরুত্বপূর্ণগুলো বাছাই করো: "
        "আইন ও বিচার (সংশোধন, রায়, অধ্যাদেশ), সরকারি নিয়োগ ও নীতি, অর্থনীতি, আন্তর্জাতিক সংস্থা ও চুক্তি, পুরস্কার, খেলা, বিজ্ঞান।\n"
        "ঠিক এই JSON দাও:\n"
        '{"items":[{"cat":"BD"|"INTL"|"GK","title":"শিরোনাম","summary":"সর্বোচ্চ ২ বাক্য","why":"পরীক্ষায় কেন গুরুত্বপূর্ণ (১ বাক্য)","src":[তালিকার নম্বর]}],'
        '"quiz":[{"q":"প্রশ্ন","options":["","","",""],"answer":0,"explanation":"ব্যাখ্যা","src":[নম্বর]}]}\n'
        "নিয়ম: %d টি BD, %d টি INTL, %d টি GK আইটেম (পর্যাপ্ত খবর না থাকলে কম দাও)। ঠিক %d টি MCQ (answer = সঠিক অপশনের সূচক ০–৩, "
        "চারটি অপশনই আলাদা ও যুক্তিসংগত)। প্রতিটি আইটেম ও প্রশ্নে src-এ যে নম্বরের খবর থেকে নেওয়া তা দাও।\n\nখবর:\n%s"
        % (today, N_BD, N_INTL, N_GK, N_QUIZ, candidates_text(cands))
    )


def verify_prompt(draft, cands):
    used = sorted({i for sec in ("items", "quiz") for x in draft.get(sec, []) for i in x.get("src", []) if isinstance(i, int) and 0 <= i < len(cands)})
    src = "\n".join("[%d] %s — %s" % (i, cands[i]["title"], cands[i]["summary"]) for i in used)
    compact = {"items": [{"i": i, "title": x.get("title"), "summary": x.get("summary")} for i, x in enumerate(draft.get("items", []))],
               "quiz": [{"i": i, "q": x.get("q"), "options": x.get("options"), "answer": x.get("answer")} for i, x in enumerate(draft.get("quiz", []))]}
    return (
        "নিচে একটি খসড়া ও তার সূত্রের লেখা। প্রতিটি আইটেম ও প্রশ্ন সূত্রের সাথে মিলিয়ে দেখো। "
        "যেখানে সূত্রে নেই এমন তথ্য, ভুল সংখ্যা/নাম/তারিখ, বা MCQ-র উত্তর ভুল/একাধিক সঠিক আছে সেগুলো চিহ্নিত করো। "
        'শুধু JSON দাও: {"bad_items":[সূচক],"bad_quiz":[সূচক],"notes":"সংক্ষেপে কারণ"}\n\nসূত্র:\n%s\n\nখসড়া:\n%s'
        % (src, json.dumps(compact, ensure_ascii=False))
    )


def fake_answer(prompt):
    if "খসড়া ও তার সূত্রের" in prompt:
        return json.dumps({"bad_items": [1], "bad_quiz": [0], "notes": "fake"})
    return json.dumps({
        "items": [{"cat": "BD", "title": "টেস্ট খবর %d" % i, "summary": "সারাংশ", "why": "কারণ", "src": [0]} for i in range(3)],
        "quiz": [{"q": "প্রশ্ন %d" % i, "options": ["ক", "খ", "গ", "ঘ"], "answer": i % 4, "explanation": "ব্যাখ্যা", "src": [0]} for i in range(3)],
    })


# ---------------------------------------------------------------- validation and output
def clean(draft, cands):
    items, quiz = [], []
    for x in draft.get("items", []):
        cat = str(x.get("cat", "")).upper()
        if cat not in ("BD", "INTL", "GK"):
            cat = "GK"
        title, summary = str(x.get("title", "")).strip(), str(x.get("summary", "")).strip()
        if not title or not summary:
            items.append(None)
            continue
        links = []
        for i in x.get("src", []) or []:
            if isinstance(i, int) and 0 <= i < len(cands) and cands[i]["link"]:
                links.append({"name": cands[i]["source"], "url": cands[i]["link"]})
        items.append({"cat": cat, "title": title, "summary": summary, "why": str(x.get("why", "")).strip(), "links": links[:3]})
    for x in draft.get("quiz", []):
        opts = x.get("options")
        ans = x.get("answer")
        ok = isinstance(opts, list) and len(opts) == 4 and all(str(o).strip() for o in opts) and len(set(map(str, opts))) == 4
        ok = ok and isinstance(ans, int) and 0 <= ans <= 3 and str(x.get("q", "")).strip()
        quiz.append({"q": str(x["q"]).strip(), "options": [str(o).strip() for o in opts], "answer": ans,
                     "explanation": str(x.get("explanation", "")).strip()} if ok else None)
    return items, quiz


def drafter_first(order, dgroup):
    return order


def load_days(dates):
    out = []
    for d in dates:
        try:
            with open(os.path.join(OUT_DIR, d + ".json"), encoding="utf-8") as f:
                out.append(json.load(f))
        except Exception:
            pass
    return out


def compile_period(kind, days, order, now):
    """Weekly / monthly revision: picks the most exam-relevant items from the daily files (AI picks by number, it never
    rewrites facts) and samples the daily MCQs. Returns the file id or None."""
    pool = [(d["date"], it) for d in days for it in d.get("items", [])]
    quizzes = [q for d in days for q in d.get("quiz", [])]
    if len(pool) < 8:
        return None
    want = 20 if kind == "weekly" else 30
    want_q = 20 if kind == "weekly" else 40
    pick = list(range(min(want, len(pool))))
    try:
        lines = "\n".join("[%d] %s — %s" % (i, it["title"], it["summary"][:120]) for i, (_, it) in enumerate(pool))
        _, res = ask(order, SYSTEM, "নিচের %d টি খবর থেকে পরীক্ষার জন্য সবচেয়ে গুরুত্বপূর্ণ %d টি বাছাই করো (একই বিষয়ের পুনরাবৃত্তি বাদ)। "
                     'শুধু JSON: {"pick":[নম্বর]}\n\n%s' % (len(pool), want, lines), budget=120)
        got = [i for i in res.get("pick", []) if isinstance(i, int) and 0 <= i < len(pool)]
        if len(got) >= 5:
            pick = list(dict.fromkeys(got))[:want]
    except Exception as e:
        log("compile pick failed, using first items:", e)
    items = [pool[i][1] for i in sorted(pick)]
    seen, qs = set(), []
    for q in quizzes:
        if q["q"] not in seen:
            seen.add(q["q"])
            qs.append(q)
    step = max(1, len(qs) // want_q)
    qs = qs[::step][:want_q]
    cid = "%s-%s" % (now.strftime("%Y-%m-%d"), kind)
    first, last = days[0]["date"], days[-1]["date"]
    result = {"date": cid, "generated": now.isoformat(timespec="minutes"), "kind": kind, "range": [min(first, last), max(first, last)],
              "verified": all(d.get("verified") for d in days), "items": items, "quiz": qs}
    with open(os.path.join(OUT_DIR, cid + ".json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    log("compiled", cid, len(items), len(qs))
    return cid


def main():
    now = datetime.datetime.now(BDT)
    today = now.strftime("%Y-%m-%d")
    providers = available_providers()
    if not providers:
        log("Keys seen: GEMINI_API_KEY=%s ANTHROPIC_API_KEY=%s AI_PROVIDERS=%r" % (bool(os.environ.get("GEMINI_API_KEY")), bool(os.environ.get("ANTHROPIC_API_KEY")), os.environ.get("AI_PROVIDERS")))
        log("No AI key found. Set GEMINI_API_KEY and/or ANTHROPIC_API_KEY as repository secrets.")
        return 1
    cands = collect_rss()
    if os.environ.get("USE_SEARCH") == "1" and "gemini" in providers and not FAKE:
        try:
            _, txt = ask(["gemini"], SYSTEM,
                         "Google Search ব্যবহার করে গত ২৪ ঘণ্টায় বাংলাদেশের আইন-বিচার, সরকারি সিদ্ধান্ত, অর্থনীতি ও গুরুত্বপূর্ণ আন্তর্জাতিক "
                         "খবর খোঁজো। ১০টি সংক্ষিপ্ত লাইন দাও, প্রতিটিতে সূত্রের নাম। শুধু লাইনগুলো, JSON নয়।", expect_json=False, search=True)
            for line in [l.strip("-• ").strip() for l in txt.splitlines() if l.strip()][:12]:
                cands.append({"source": "Web search", "hint": "", "title": line[:200], "link": "", "summary": "", "when": None})
        except Exception as e:
            log("search step skipped:", e)
    if len(cands) < 5:
        log("Too few stories collected (%d); not publishing." % len(cands))
        return 1
    log("candidates:", len(cands))

    # the draft provider rotates by day; the other ones verify and are the fallback
    groups = available_groups()
    start = now.toordinal() % len(groups)  # rotate over providers; OpenRouter's many models count as ONE provider
    groups = groups[start:] + groups[:start]
    order = [n for g in groups for n in g]
    drafter, draft = ask(order, SYSTEM, draft_prompt(cands, today))
    dgroup = next(g for g in groups if drafter in g)
    order = list(drafter_first(order, dgroup))
    items, quiz = clean(draft, cands)

    verified, notes = False, ""
    others = [p for p in order if p not in dgroup] or [drafter]
    try:
        verifier, ver = ask(others, SYSTEM, verify_prompt(draft, cands), budget=240)
        for i in ver.get("bad_items", []):
            if isinstance(i, int) and 0 <= i < len(items):
                items[i] = None
        for i in ver.get("bad_quiz", []):
            if isinstance(i, int) and 0 <= i < len(quiz):
                quiz[i] = None
        verified, notes = True, str(ver.get("notes", ""))[:300]
        log("verified by", verifier, "| removed items/quiz:", len(ver.get("bad_items", [])), len(ver.get("bad_quiz", [])))
    except Exception as e:
        verifier = ""
        log("verification failed, publishing unverified:", e)

    items = [x for x in items if x]
    quiz = [x for x in quiz if x]
    if not items:
        log("No usable items after checking; not publishing.")
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)
    result = {"date": today, "generated": now.isoformat(timespec="minutes"), "verified": verified,
              "drafted_by": drafter, "verified_by": verifier, "notes": notes, "items": items, "quiz": quiz}
    with open(os.path.join(OUT_DIR, today + ".json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)

    dates = sorted((fn[:-5] for fn in os.listdir(OUT_DIR) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", fn)), reverse=True)
    # weekly on Friday, monthly on the last day of the month (also forced with COMPILE=weekly|monthly)
    force = os.environ.get("COMPILE", "")
    tomorrow = now + datetime.timedelta(days=1)
    try:
        if force == "weekly" or (not force and now.weekday() == 4):
            compile_period("weekly", load_days(dates[:7][::-1]), order, now)
        if force == "monthly" or (not force and tomorrow.month != now.month):
            compile_period("monthly", load_days([d for d in dates if d[:7] == today[:7]][::-1]), order, now)
    except Exception as e:
        log("compilation skipped:", e)
    comps = sorted((fn[:-5] for fn in os.listdir(OUT_DIR) if re.fullmatch(r"\d{4}-\d{2}-\d{2}-(weekly|monthly)\.json", fn)), reverse=True)
    for old in dates[400:]:
        os.remove(os.path.join(OUT_DIR, old + ".json"))
    for old in comps[24:]:
        os.remove(os.path.join(OUT_DIR, old + ".json"))
    dates, comps = dates[:400], comps[:24]
    with open(os.path.join(OUT_DIR, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="minutes"), "dates": dates, "compilations": comps}, f, ensure_ascii=False, indent=1)
    log("written", today, "items:", len(items), "quiz:", len(quiz))
    return 0


if __name__ == "__main__":
    sys.exit(main())
