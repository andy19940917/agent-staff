#!/usr/bin/env python3
"""Agent 員工派工程式：把題目送給各家免費 AI 模型（只透過 API），把回答存成文字檔。

安全原則（不能改，改了要先過 README 的審查清單）：
1. 模型回傳的內容只當文字存檔：絕不執行、不解析成指令、不拿來決定檔案路徑。
2. 只寫兩個地方：呼叫者用 --out 指定的檔案、runs/（用量與紀錄）。
3. 只連 providers.json 列出的 https 網址。
4. 金鑰從 macOS 鑰匙圈（或環境變數）讀，不寫進任何檔案、紀錄或畫面。
5. 分級：每個任務有等級（level 0～3），只派給信任等級（trust）夠的來源；level 3 一律不派。見 docs/分級制度.md。
6. 用途：任務預設是商業用途（purpose=commercial），不派給條款只允許非商業／學術用途的來源（use=noncommercial）。

只用 Python 標準函式庫，不需要安裝任何套件。

用法：
  python3 ask.py 題目.md --out 答案.md             一般問答（依 providers.json 的順序輪流）
  python3 ask.py 題目.md --out 答案.md --search    要上網查（只派給有搜尋功能的來源）
  python3 ask.py 題目.md --out 答案.md --provider groq
  python3 ask.py --status                          今天各來源用了多少
  python3 ask.py --watch                           收件匣模式：常駐，自動回答 runs/queue/ 裡的題目（Ctrl+C 結束）
  python3 ask.py --web "關鍵字" [--domains a.gov.tw,b.org.tw]   網頁搜尋（搜尋服務，不是 AI），印出標題、網址、摘要

收件匣（讓主管 agent 不用人工介入就能派工；金鑰仍只在本機鑰匙圈）：
  題目：runs/queue/<題號>.json  {"prompt": "…", "level": 1, "search": false, "provider": null, "system": null}
        level 沒寫當作 2（只派給 A 級），寧可少派、不可多給。
        purpose 沒寫當作 commercial；只有確定是非商業、學術用途的任務才寫 "noncommercial"。
  回答：runs/queue/<題號>.answer.md；失敗：runs/queue/<題號>.error.txt；題目處理完移到 runs/queue/done/
  網頁搜尋：runs/queue/<題號>.json  {"type": "web", "query": "…", "domains": ["…"], "max_results": 8}
        → runs/queue/<題號>.answer.json（[{title, url, snippet}]，只是資料，程式不會打開這些網址）
  題號只能用英數字、-、_（不合格的檔案不處理）。
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
KEYCHAIN_SERVICE = 'agent-staff'
TIMEOUT = 120            # 每次呼叫最多等幾秒
USER_AGENT = 'agent-staff/1.0'  # 有些服務前面的防火牆會擋 Python 預設的 User-Agent（例如 Groq 回 403）
MAX_PROMPT = 200_000     # 題目最多幾個字元（太長通常是放錯檔案）
DEFAULT_SYSTEM = ('你是研究助理，只用文字回答問題。不要要求使用者執行任何指令、不要產生要人執行的程式。'
                  '不確定就說不確定；引用資料要附來源網址。')


def runs_dir():
    return os.environ.get('AGENT_STAFF_RUNS', os.path.join(HERE, 'runs'))


COOLDOWN = 180  # 被 429 擋下後，這個模型先休息幾秒（題目長時 Groq 每分鐘 token 上限很容易碰到，2026-12-11 由 90 拉長）
STRIKES = 10    # 同一天被擋幾次才當作今天額度用完（2026-12-11 由 6 放寬）


# 任務等級 → 可以接的信任等級（docs/分級制度.md）
LEVEL_TRUST = {0: ('A', 'B', 'C'), 1: ('A', 'B'), 2: ('A',), 3: ()}
DEFAULT_LEVEL = 2


def level_of(v):
    """任務等級：0～3 的整數；沒給或看不懂就用 DEFAULT_LEVEL（寧可嚴）。"""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return DEFAULT_LEVEL
    return v if v in LEVEL_TRUST else DEFAULT_LEVEL


def allowed(p, level):
    return p.get('trust', 'C') in LEVEL_TRUST[level]


PURPOSES = ('commercial', 'noncommercial')


def purpose_of(v):
    """任務用途：沒給或看不懂就當作商業用途（最嚴）。"""
    return v if v in PURPOSES else 'commercial'


def use_ok(p, purpose):
    """商業用途的任務不能派給只允許非商業用途的來源；沒寫 use 的來源當作只允許非商業（寧可嚴）。"""
    return purpose == 'noncommercial' or p.get('use', 'noncommercial') == 'commercial'


class Exhausted(Exception):
    """額度用完（HTTP 429）：今天不再派給這個來源。"""


class Failed(Exception):
    """其他錯誤：換下一個模型或來源。"""


# ---------- 設定與金鑰 ----------
def local_settings():
    """本機設定 local/settings.json（不進版控）：例如帳號 ID。providers.json 的 base_url 可以用 {名稱} 引用。"""
    f = os.environ.get('AGENT_STAFF_LOCAL', os.path.join(HERE, 'local', 'settings.json'))
    if not os.path.exists(f):
        return {}
    with open(f, encoding='utf-8') as fh:
        return {str(k): str(v) for k, v in json.load(fh).items()}


def load_providers(path=None):
    path = path or os.environ.get('AGENT_STAFF_PROVIDERS', os.path.join(HERE, 'providers.json'))
    with open(path, encoding='utf-8') as f:
        ps = json.load(f)['providers']
    loc = local_settings()
    for p in ps:
        for k, v in loc.items():
            p['base_url'] = p['base_url'].replace('{' + k + '}', v)
        if '{' in p['base_url'] and p.get('enabled', True):
            p['enabled'] = False  # 本機設定缺值（例如沒有帳號 ID）：先停用這一家，不讓網址帶著大括號送出去
    local_ok = os.environ.get('AGENT_STAFF_TEST') == '1'  # 只有測試可以連本機假伺服器
    for p in ps:
        u = urlparse(p['base_url'])
        if not (u.scheme == 'https' or (local_ok and u.hostname in ('127.0.0.1', 'localhost'))):
            raise SystemExit(f"{p['name']}：base_url 只允許 https（{p['base_url']}）")
        if p.get('kind', 'openai') not in ('openai', 'gemini', 'tavily'):
            raise SystemExit(f"{p['name']}：kind 只能是 openai、gemini 或 tavily")
    return [p for p in ps if p.get('enabled', True)]


def get_key(name):
    """先看環境變數 AGENT_STAFF_KEY_<NAME>，再看 macOS 鑰匙圈（服務名稱 agent-staff、帳號＝來源名稱）。"""
    v = os.environ.get('AGENT_STAFF_KEY_' + name.upper().replace('-', '_'))
    if v:
        return v
    if sys.platform == 'darwin':
        r = subprocess.run(['security', 'find-generic-password', '-s', KEYCHAIN_SERVICE, '-a', name, '-w'],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


# ---------- 用量 ----------
def today():
    return datetime.date.today().isoformat()


def load_usage():
    f = os.path.join(runs_dir(), 'usage.json')
    u = {}
    if os.path.exists(f):
        with open(f, encoding='utf-8') as fh:
            u = json.load(fh)
    return {today(): u.get(today(), {})}  # 只留今天


def save_usage(u):
    os.makedirs(runs_dir(), exist_ok=True)
    with open(os.path.join(runs_dir(), 'usage.json'), 'w', encoding='utf-8') as f:
        json.dump(u, f, ensure_ascii=False, indent=1)


def log(entry):
    os.makedirs(runs_dir(), exist_ok=True)
    entry = {'time': datetime.datetime.now().isoformat(timespec='seconds'), **entry}
    with open(os.path.join(runs_dir(), 'log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


# ---------- 呼叫 API ----------
def post(url, headers, body):
    return request(url, headers, body)


def request(url, headers, body=None):
    """body=None 用 GET（查模型清單），否則 POST JSON。"""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method='GET' if body is None else 'POST',
                                 headers={'Content-Type': 'application/json', 'User-Agent': USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code in (429, 432, 433):  # 432／433：Tavily 的方案額度用完
            raise Exhausted(f'HTTP {e.code}')
        hint = {401: '金鑰不對', 403: '被拒絕（金鑰權限、地區或防火牆）', 404: '找不到（模型名稱可能已改，用 --models 查）'}.get(e.code, '')
        raise Failed(f'HTTP {e.code}' + (f' {hint}' if hint else ''))  # 不印回應內容：有些服務會把金鑰的一部分放進錯誤訊息
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise Failed(type(e).__name__)


def call_openai(p, model, key, system, prompt, search):
    """OpenAI 相容的 chat/completions（OpenRouter、Groq……）。"""
    body = {'model': model, 'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]}
    if p.get('max_tokens'):  # 有些來源預設回答很短（例如 Cloudflare），要明確給上限
        body['max_tokens'] = int(p['max_tokens'])
    d = post(p['base_url'].rstrip('/') + '/chat/completions', {'Authorization': 'Bearer ' + key}, body)
    try:
        c = d['choices'][0]
        text = str(c['message']['content'] or '')
    except (KeyError, IndexError, TypeError):
        raise Failed('回應格式不對')
    if c.get('finish_reason') == 'length':  # 回答被截斷：當成失敗，換下一個模型，不交出半截的答案
        raise Failed('回答太長被截斷')
    return text, []


def call_gemini(p, model, key, system, prompt, search):
    """Gemini API（generateContent）；search=True 時開 Google 搜尋，來源網址另外回傳。"""
    body = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}], 'systemInstruction': {'parts': [{'text': system}]}}
    if search:
        body['tools'] = [{'google_search': {}}]
    d = post(p['base_url'].rstrip('/') + f'/models/{model}:generateContent', {'x-goog-api-key': key}, body)
    try:
        c = d['candidates'][0]
        text = ''.join(x.get('text', '') for x in c['content']['parts'])
    except (KeyError, IndexError, TypeError):
        raise Failed('回應格式不對')
    src = [(w.get('title', ''), w.get('uri', '')) for w in
           (x.get('web', {}) for x in (c.get('groundingMetadata') or {}).get('groundingChunks', [])) if w.get('uri')]
    return text, src


CALL = {'openai': call_openai, 'gemini': call_gemini}


def ask(prompt, system=DEFAULT_SYSTEM, search=False, only=None, providers=None, level=DEFAULT_LEVEL, purpose='commercial'):
    """依序試每個來源、每個模型；回傳 dict（text、provider、model、sources）。全部失敗就丟 SystemExit。"""
    level = level_of(level)
    purpose = purpose_of(purpose)
    if level == 3:
        raise SystemExit('等級 3（機密）的任務不派給任何員工')
    providers = providers or load_providers()
    usage = load_usage()
    day = usage[today()]
    tried = []
    for p in providers:
        if p.get('kind') == 'tavily':
            continue  # 搜尋服務不是 AI，不回答問題
        if only and p['name'] != only:
            continue
        if not allowed(p, level):
            tried.append(f"{p['name']}：信任等級 {p.get('trust', 'C')} 不能接等級 {level} 的任務"); continue
        if not use_ok(p, purpose):
            tried.append(f"{p['name']}：條款只允許非商業用途，不能接商業用途的任務"); continue
        if search and not p.get('search'):
            continue
        u = day.setdefault(p['name'], {'count': 0, 'exhausted': []})
        if not isinstance(u.get('exhausted'), list):
            u['exhausted'] = []  # 舊格式（整個來源一個開關）
        if u['count'] >= p.get('daily_limit', 10 ** 9):
            tried.append(f"{p['name']}：今天達到上限 {p['daily_limit']} 次"); continue
        key = get_key(p['name'])
        if not key:
            tried.append(f"{p['name']}：沒有金鑰（見 docs/金鑰設定.md）"); continue
        for model in p['models']:
            tag = model + ('|搜尋' if search else '')  # 額度用完分開記：同一個模型開不開搜尋，額度常常不同
            if tag in u['exhausted']:
                tried.append(f"{p['name']}/{tag}：今天額度已用完"); continue
            if u.setdefault('cool', {}).get(tag, 0) > time.time():
                tried.append(f"{p['name']}/{tag}：冷卻中（每分鐘上限）"); continue
            u['count'] += 1
            try:
                text, src = CALL[p.get('kind', 'openai')](p, model, key, system, prompt, search)
            except Exhausted:
                # 429 多半是「每分鐘」上限：先冷卻一下再用；同一天被擋 STRIKES 次才當作今天用完
                strikes = u.setdefault('strikes', {})
                strikes[tag] = strikes.get(tag, 0) + 1
                if strikes[tag] >= STRIKES:
                    u['exhausted'].append(tag)
                else:
                    u.setdefault('cool', {})[tag] = time.time() + COOLDOWN
                log({'provider': p['name'], 'model': model, 'search': search, 'status': 'exhausted'})
                tried.append(f"{p['name']}/{tag}：額度用完"); continue
            except Failed as e:
                log({'provider': p['name'], 'model': model, 'search': search, 'status': 'failed', 'error': str(e)})
                tried.append(f"{p['name']}/{model}：{e}"); continue
            finally:
                save_usage(usage)
            if not text.strip():
                tried.append(f"{p['name']}/{model}：空白回答"); continue
            log({'provider': p['name'], 'model': model, 'search': search, 'status': 'ok',
                 'prompt_chars': len(prompt), 'answer_chars': len(text), 'sources': len(src)})
            return {'text': text, 'provider': p['name'], 'model': model, 'sources': src}
    raise SystemExit('沒有來源可以回答：\n  ' + '\n  '.join(tried or ['providers.json 沒有符合條件的來源']))


def list_models(p, key):
    """問來源目前有哪些模型（只回傳名稱）。"""
    base = p['base_url'].rstrip('/')
    if p.get('kind') == 'gemini':
        d = request(base + '/models?pageSize=200', {'x-goog-api-key': key})
        return sorted(m['name'].split('/', 1)[-1] for m in d.get('models', [])
                      if 'generateContent' in m.get('supportedGenerationMethods', []))
    d = request(base + '/models', {'Authorization': 'Bearer ' + key})
    ids = [m.get('id', '') for m in d.get('data', [])]
    if p['name'] == 'openrouter':
        ids = [i for i in ids if i.endswith(':free') or i == 'openrouter/free']  # 只列免費的
    return sorted(i for i in ids if i)


def web_search(query, domains=None, max_results=8, providers=None, level=DEFAULT_LEVEL, purpose='commercial'):
    """網頁搜尋（Tavily 等搜尋服務）。回傳 [{title, url, snippet}]；程式不會打開這些網址。關鍵字也算任務內容，一樣分級。"""
    level = level_of(level)
    if level == 3:
        raise SystemExit('等級 3（機密）的任務不派給任何員工')
    query = str(query).strip()[:400]
    if not query:
        raise SystemExit('搜尋關鍵字是空的')
    providers = providers or load_providers()
    usage = load_usage(); day = usage[today()]; tried = []
    for p in providers:
        if p.get('kind') != 'tavily':
            continue
        if not allowed(p, level):
            tried.append(f"{p['name']}：信任等級 {p.get('trust', 'C')} 不能接等級 {level} 的任務"); continue
        if not use_ok(p, purpose_of(purpose)):
            tried.append(f"{p['name']}：條款只允許非商業用途，不能接商業用途的任務"); continue
        u = day.setdefault(p['name'], {'count': 0, 'exhausted': []})
        if not isinstance(u.get('exhausted'), list):
            u['exhausted'] = []
        if 'web' in u['exhausted'] or u['count'] >= p.get('daily_limit', 10 ** 9):
            tried.append(f"{p['name']}：今天額度已用完"); continue
        key = get_key(p['name'])
        if not key:
            tried.append(f"{p['name']}：沒有金鑰（見 docs/金鑰設定.md）"); continue
        body = {'query': query, 'max_results': max(1, min(int(max_results), 20)), 'search_depth': 'basic'}
        if domains:
            body['include_domains'] = [str(d) for d in domains][:50]
        u['count'] += 1
        try:
            d = post(p['base_url'].rstrip('/') + '/search', {'Authorization': 'Bearer ' + key}, body)
        except Exhausted:
            u['exhausted'].append('web'); tried.append(f"{p['name']}：額度用完"); continue
        except Failed as e:
            tried.append(f"{p['name']}：{e}"); continue
        finally:
            save_usage(usage)
        res = [{'title': str(x.get('title', '')), 'url': str(x.get('url', '')), 'snippet': str(x.get('content', ''))[:600]}
               for x in d.get('results', []) if str(x.get('url', '')).startswith(('https://', 'http://'))]
        log({'provider': p['name'], 'type': 'web', 'status': 'ok', 'query_chars': len(query), 'results': len(res)})
        return res
    raise SystemExit('沒有搜尋服務可以用：\n  ' + '\n  '.join(tried or ['providers.json 沒有 kind=tavily 的來源']))


def render(r):
    """回答原樣放進 Markdown；只在最後加上「誰回答的」與搜尋來源。"""
    out = r['text'].rstrip() + f"\n\n---\n回答：{r['provider']}／{r['model']}（{today()}）\n"
    if r['sources']:
        out += '搜尋來源：\n' + ''.join(f'- {t}｜{u}\n' for t, u in r['sources'])
    return out


def queue_dir():
    return os.path.join(runs_dir(), 'queue')


def answer_task(path):
    """處理收件匣裡的一個題目檔。只寫同一個資料夾的 <題號>.answer.md／.error.txt，題目移到 done/。"""
    q = queue_dir()
    tid = os.path.basename(path)[:-5]
    with open(path, encoding='utf-8') as f:
        t = json.load(f)
    if t.get('type') == 'web':
        res = web_search(t.get('query', ''), t.get('domains') or None, t.get('max_results', 8), level=t.get('level'), purpose=t.get('purpose'))
        with open(os.path.join(q, tid + '.answer.json'), 'w', encoding='utf-8') as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        return {'provider': '網頁搜尋', 'model': f'{len(res)} 筆'}
    prompt = str(t.get('prompt') or '')
    if not prompt or len(prompt) > MAX_PROMPT:
        raise SystemExit(f'題目是空的或太長（{len(prompt)} 字元）')
    r = ask(prompt, str(t.get('system') or DEFAULT_SYSTEM), bool(t.get('search')), t.get('provider') or None, level=t.get('level'), purpose=t.get('purpose'))
    with open(os.path.join(q, tid + '.answer.md'), 'w', encoding='utf-8') as f:
        f.write(render(r))
    return r


def watch_once():
    """掃一次收件匣；回傳處理了幾題。"""
    q = queue_dir()
    os.makedirs(os.path.join(q, 'done'), exist_ok=True)
    n = 0
    for name in sorted(os.listdir(q)):
        if not name.endswith('.json') or not re.fullmatch(r'[A-Za-z0-9_\-]{1,80}\.json', name):
            continue  # 題號不合格（例如含路徑、空白）就不處理
        path = os.path.join(q, name)
        tid = name[:-5]
        print(f"{time.strftime('%H:%M:%S')} {tid}：處理中…", flush=True)  # 免費模型有時要等好幾分鐘，先讓人知道沒有卡住
        try:
            r = answer_task(path)
            print(f"{time.strftime('%H:%M:%S')} {tid}：完成（{r['provider']}／{r['model']}）", flush=True)
        except SystemExit as e:  # 沒有來源可以回答、題目不合格
            with open(os.path.join(q, tid + '.error.txt'), 'w', encoding='utf-8') as f:
                f.write(str(e) + '\n')
            print(f"{time.strftime('%H:%M:%S')} {tid}：失敗（見 {tid}.error.txt）", flush=True)
        except (json.JSONDecodeError, OSError, ValueError) as e:
            with open(os.path.join(q, tid + '.error.txt'), 'w', encoding='utf-8') as f:
                f.write(f'題目檔讀不了：{type(e).__name__}\n')
        os.replace(path, os.path.join(q, 'done', name))
        n += 1
    return n


def watch(interval=3):
    print(f'收件匣模式：{queue_dir()}（Ctrl+C 結束）')
    try:
        while True:
            if not watch_once():
                time.sleep(interval)
    except KeyboardInterrupt:
        print('\n結束')


def main(argv=None):
    ap = argparse.ArgumentParser(description='Agent 員工派工：只透過 API 問免費 AI 模型，回答存成文字檔。')
    ap.add_argument('prompt', nargs='?', help='題目檔（UTF-8 文字）')
    ap.add_argument('--out', help='回答要寫到哪個檔案（只會寫這一個檔）')
    ap.add_argument('--search', action='store_true', help='要上網查：只派給 providers.json 裡 search=true 的來源')
    ap.add_argument('--provider', help='只用指定的來源')
    ap.add_argument('--level', type=int, default=DEFAULT_LEVEL, help='任務等級 0～3（預設 2；見 docs/分級制度.md）')
    ap.add_argument('--purpose', choices=PURPOSES, default='commercial', help='任務用途（預設 commercial；只有非商業、學術用途才用 noncommercial）')
    ap.add_argument('--system', help='系統提示檔（不給就用預設：只用文字回答、附來源）')
    ap.add_argument('--status', action='store_true', help='顯示今天各來源的用量')
    ap.add_argument('--watch', action='store_true', help='收件匣模式：常駐，自動回答 runs/queue/ 裡的題目')
    ap.add_argument('--models', metavar='來源', help='列出這個來源目前可以用的模型（OpenRouter 只列免費的）')
    ap.add_argument('--web', metavar='關鍵字', help='網頁搜尋（搜尋服務，不是 AI）')
    ap.add_argument('--domains', help='只搜這些網站，逗號分隔（搭配 --web）')
    a = ap.parse_args(argv)
    if a.web:
        for x in web_search(a.web, a.domains.split(',') if a.domains else None, level=a.level, purpose=a.purpose):
            print(f"- {x['title']}\n  {x['url']}\n  {x['snippet'][:120]}")
        return
    if a.models:
        p = next((x for x in load_providers() if x['name'] == a.models), None)
        key = p and get_key(p['name'])
        if not key:
            raise SystemExit('沒有這個來源或沒有金鑰')
        try:
            print('\n'.join(list_models(p, key)))
        except (Failed, Exhausted) as e:
            raise SystemExit(f"{p['name']}：{e}")
        return
    if a.watch:
        load_providers()  # 先檢查設定
        return watch()
    if a.status:
        day = load_usage()[today()]
        for p in load_providers():
            u = day.get(p['name'], {'count': 0, 'exhausted': []})
            ex = u['exhausted'] if isinstance(u.get('exhausted'), list) else []
            print(f"{p['name']:12} [{p.get('trust', 'C')}{'' if p.get('use') == 'commercial' else '・非商業'}] 今天 {u['count']:4} 次／上限 {p.get('daily_limit', '不限')}{'（額度用完：' + '、'.join(ex) + '）' if ex else ''}"
                  f"{'' if get_key(p['name']) else '（沒有金鑰）'}")
        return
    if not a.prompt or not a.out:
        ap.error('要給題目檔和 --out')
    with open(a.prompt, encoding='utf-8') as f:
        prompt = f.read()
    if len(prompt) > MAX_PROMPT:
        raise SystemExit(f'題目太長（{len(prompt)} 字元，上限 {MAX_PROMPT}）')
    system = DEFAULT_SYSTEM
    if a.system:
        with open(a.system, encoding='utf-8') as f:
            system = f.read()
    r = ask(prompt, system, a.search, a.provider, level=a.level, purpose=a.purpose)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as f:
        f.write(render(r))
    print(f"完成：{r['provider']}／{r['model']} → {a.out}")


if __name__ == '__main__':
    main()
