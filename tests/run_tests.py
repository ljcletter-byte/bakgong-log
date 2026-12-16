#!/usr/bin/env python3
"""박동일지 시험 실행기.

실행:  python3 -I tests/run_tests.py            (모든 시험)
       python3 -I tests/run_tests.py 가져오기    (이름에 '가져오기'가 든 시험만)

필요: pip install playwright,  python3 -m playwright install chromium,  git (예전 버전 호환 시험용)

방식
- Playwright(Chromium)로 https://app.test/bakgong-log/ 라는 가짜 주소에 저장소 파일을 띄웁니다.
- gstatic 의 Firebase 스크립트는 tests/fake-firebase.js(가짜 로그인·Firestore, 메모리 안에서만 동작)로 바꿔 끼우고,
  그 밖의 바깥 요청은 모두 막습니다(막힌 요청은 기록해서 '바깥 요청 없음'을 시험합니다).
- 가짜 Firestore 는 firestore.rules 에서 읽은 한도(글자 수)·삭제 허용 여부를 그대로 흉내 냅니다.
- 시험 데이터는 모두 가짜 값입니다. 사용자의 실제 서버·실제 건강 기록은 읽지도 쓰지도 않습니다.
"""
import sys, os, re, json, copy, shutil, subprocess, tempfile, traceback, datetime, zoneinfo
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / 'tests'
BASE_URL = 'https://app.test/bakgong-log/'
KST = zoneinfo.ZoneInfo('Asia/Seoul')
USER = {'uid': 'test-uid', 'email': 'tester@example.test', 'displayName': '시험 사용자'}
UID = USER['uid']
OLD_COMMIT = '764e760'     # 이 시험 도구가 생기기 직전의 앱(빈 칸 생략 저장 이전). 새 저장 형태를 예전 앱이 읽는지 보는 용도

MIME = {'.html': 'text/html; charset=utf-8', '.js': 'application/javascript', '.json': 'application/json',
        '.svg': 'image/svg+xml', '.png': 'image/png', '.css': 'text/css', '.webmanifest': 'application/manifest+json'}


# ── 시험 틀 ───────────────────────────────────────────────────────────────────
TESTS = []
def test(name):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


class Fail(AssertionError):
    pass


def check(cond, msg='조건이 맞지 않습니다'):
    if not cond:
        raise Fail(msg)


def eq(actual, expected, what=''):
    if actual != expected:
        a = json.dumps(actual, ensure_ascii=False, default=str)[:400]
        e = json.dumps(expected, ensure_ascii=False, default=str)[:400]
        raise Fail(f'{what} 값이 다릅니다\n   실제: {a}\n   기대: {e}')


# ── 저장소 규칙 파일(firestore.rules)에서 한도 읽기 ─────────────────────────────
def read_rules():
    p = ROOT / 'firestore.rules'
    if not p.is_file():
        return {'limit': 500000, 'allowDelete': False, 'text': ''}
    t = p.read_text(encoding='utf-8')
    code = '\n'.join(re.sub(r'//.*$', '', ln) for ln in t.splitlines())     # 주석은 규칙이 아니므로 뺍니다
    m = re.search(r'workoutsJson\.size\(\)\s*<\s*(\d+)', code)
    return {'limit': int(m.group(1)) if m else 500000,
            'allowDelete': bool(re.search(r'allow\s+delete', code)),
            'text': code}


# ── 가짜 데이터 ───────────────────────────────────────────────────────────────
def today_kst():
    return datetime.datetime.now(KST).date()


def iso(d):
    return d.isoformat()


def blank(id_, date, type_, duration):
    """앱이 저장하는 '전체 칸' 모양의 기록(빈 칸도 모두 있음)."""
    return {'id': id_, 'date': date, 'type': type_, 'startTime': None, 'endTime': None, 'duration': duration,
            'avgHr': None, 'maxHr': None, 'kcalActive': None, 'kcalTotal': None, 'avgSpeed': None, 'distance': None,
            'zones': [0, 0, 0, 0, 0], 'rpe': None, 'memo': '', 'hadWarmup': False, 'kcalEstimated': False,
            'hoopKg': None, 'hoopCm': None, 'hoopDir': None, 'maxStreakMin': None, 'drops': None, 'discomfort': None}


def make_records(days=60, today=None):
    """가짜 기록 days일치. 간편(quick)·자세한 훌라후프·걷기·근력·쉬는 날을 섞어요."""
    today = today or today_kst()
    out = []
    for i in range(days):
        d = iso(today - datetime.timedelta(days=i))
        if i % 7 == 3:
            r = blank('r_' + d, d, '휴식', 0)
        elif i % 5 == 1:
            r = blank('w_17000000%05d_s%d' % (i, i), d, '근력', 0)
            r['exercises'] = [{'name': '푸시업', 'unit': '회', 'sets': [20, 18, 15]}, {'name': '플랭크', 'unit': '초', 'sets': [40, 35]}]
            r['memo'] = '가짜 근력 메모' if i % 2 else ''
        elif i % 4 == 0:
            r = blank('w_17000000%05d_k%d' % (i, i), d, '걷기', 40 + i % 15)
            r['avgHr'] = 105 + i % 9
            r['maxHr'] = 130 + i % 7
            r['distance'] = 3 + (i % 4)
            r['avgSpeed'] = 5 + (i % 3)
            r['startTime'] = '07:10'
            r['endTime'] = '07:50'
        elif i % 3 == 0:
            r = blank('w_17000000%05d_h%d' % (i, i), d, '훌라후프', 30)
            r['avgHr'] = 118 + i % 10
            r['maxHr'] = 142 + i % 6
            r['kcalActive'] = 150 + i
            r['kcalTotal'] = 190 + i
            r['kcalEstimated'] = True
            r['rpe'] = 4 + i % 4
            r['memo'] = '가짜 메모 %d' % i
            r['hadWarmup'] = True
            r['hoopKg'] = 1.1
            r['hoopCm'] = 100
            r['hoopDir'] = '양방향'
            r['maxStreakMin'] = 4 + i % 5
            r['drops'] = i % 4
            r['discomfort'] = i % 3
        else:
            r = blank('w_17000000%05d_q%d' % (i, i), d, '훌라후프', 30)
            r['quick'] = True
        out.append(r)
    out.sort(key=lambda r: r['date'])
    return out


def make_body(days=60, today=None):
    today = today or today_kst()
    out = []
    for i in range(0, days, 3):
        d = iso(today - datetime.timedelta(days=i))
        out.append({'id': 'b_%d' % i, 'date': d, 'weight': round(70 - i * 0.02, 1), 'restingHr': 60 - (i % 5) if i % 2 == 0 else None,
                    'waist': 80 if i % 6 == 0 else None})
    out.sort(key=lambda b: b['date'])
    return out


DEFAULT_SETTINGS = {'dailyGoal': 30, 'monthlyGoalDays': 12, 'weeklyGoalMin': 150, 'monthlyGoalKm': 50, 'monthlyGoalMin': 600,
                    'strengthWeekly': 2, 'heightCm': 172, 'age': 38, 'gender': 'M'}


def compact_json(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'))


def make_doc(workouts=None, body=None, settings=None):
    return {'workoutsJson': compact_json(workouts if workouts is not None else []),
            'bodyLogsJson': compact_json(body if body is not None else []),
            'settingsJson': compact_json(settings if settings is not None else DEFAULT_SETTINGS),
            'updatedAt': 1760000000000}


# ── 브라우저 환경 ─────────────────────────────────────────────────────────────
class Env:
    def __init__(self, pw):
        self.pw = pw
        self.browser = pw.chromium.launch()
        self.rules = read_rules()
        self.fake_js = (TESTS_DIR / 'fake-firebase.js').read_text(encoding='utf-8')
        self.old_dir = None
        self.contexts = []

    def close(self):
        for c in self.contexts:
            try: c.close()
            except Exception: pass
        self.browser.close()
        if self.old_dir:
            shutil.rmtree(self.old_dir, ignore_errors=True)

    def old_root(self):
        """OLD_COMMIT 시점의 앱을 임시 폴더에 꺼내 와요(없으면 None)."""
        if self.old_dir is not None:
            return Path(self.old_dir) if self.old_dir != '' else None
        try:
            d = tempfile.mkdtemp(prefix='pl-old-')
            tar = subprocess.run(['git', '-C', str(ROOT), 'archive', OLD_COMMIT], capture_output=True, check=True).stdout
            subprocess.run(['tar', '-x', '-C', d], input=tar, check=True)
            self.old_dir = d
            return Path(d)
        except Exception:
            self.old_dir = ''
            return None

    def new_page(self, db=None, user=USER, root=None, viewport=(390, 844), dark=False, onboarding_seen=True,
                 require_recent=False, popup_user=None, url_suffix='', wait=True, extra_init=''):
        root = Path(root or ROOT)
        ctx = self.browser.new_context(viewport={'width': viewport[0], 'height': viewport[1]}, locale='ko-KR',
                                       timezone_id='Asia/Seoul', service_workers='block', accept_downloads=True,
                                       color_scheme='dark' if dark else 'light')
        self.contexts.append(ctx)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.errors = []
        page.external = []
        cfg = {'db': db or {}, 'user': user, 'popupUser': popup_user, 'rules': {'limit': self.rules['limit'], 'allowDelete': self.rules['allowDelete']},
               'requireRecentLogin': require_recent, 'seen': onboarding_seen}
        ctx.add_init_script('window.__TEST = ' + json.dumps(cfg, ensure_ascii=False) + ';'
                            'try{ if(window.__TEST.seen) localStorage.setItem("pl-onboarding-seen","1"); }catch(e){}' + extra_init)
        fake = self.fake_js

        def handler(route):
            url = route.request.url
            if url.startswith(BASE_URL):
                rel = url[len(BASE_URL):].split('?')[0].split('#')[0] or 'index.html'
                f = (root / rel).resolve()
                if f.is_file() and (root.resolve() == f.parent or root.resolve() in f.parents):
                    route.fulfill(status=200, body=f.read_bytes(), headers={'content-type': MIME.get(f.suffix, 'application/octet-stream')})
                else:
                    route.fulfill(status=404, body='')
            elif url.startswith('https://www.gstatic.com/firebasejs/10.12.2/firebase-app-compat.js'):
                route.fulfill(status=200, body=fake, headers={'content-type': 'application/javascript'})
            elif url.startswith('https://www.gstatic.com/firebasejs/'):
                route.fulfill(status=200, body='', headers={'content-type': 'application/javascript'})
            else:
                page.external.append(url)
                route.abort()
        ctx.route('**/*', handler)
        page.on('pageerror', lambda e: page.errors.append('pageerror: ' + str(e)))
        page.on('console', lambda m: page.errors.append('console.error: ' + m.text) if m.type == 'error' and 'Failed to load resource' not in m.text else None)
        page.goto(BASE_URL + url_suffix)
        if wait:
            wait_ready(page)
        return page


def wait_ready(page, timeout=8000):
    page.wait_for_function("typeof PL_LOADED!=='undefined' && PL_LOADED===true", timeout=timeout)


def settle(page, timeout=8000):
    """보내지 못한 변경이 모두 서버에 반영될 때까지 기다려요."""
    page.wait_for_function("PL_PENDING.length===0 && !PL_FLUSHING", timeout=timeout)


def state(page):
    return page.evaluate("({all:JSON.parse(JSON.stringify(PL_ALL)), body:JSON.parse(JSON.stringify(PL_BODYLOGS)), settings:JSON.parse(JSON.stringify(PL_SETTINGS)), pending:PL_PENDING.length})")


def server(page, uid=UID):
    d = page.evaluate("(p)=>window.__fake.getDoc(p)", 'logs/' + uid)
    if d is None:
        return None
    return {'raw': d,
            'workouts': json.loads(d.get('workoutsJson') or '[]'),
            'body': json.loads(d.get('bodyLogsJson') or '[]'),
            'settings': json.loads(d['settingsJson']) if d.get('settingsJson') else {}}


def no_errors(page, what=''):
    errs = [e for e in page.errors]
    check(not errs, (what + ' ' if what else '') + '화면에 오류가 났습니다: ' + ' | '.join(errs)[:500])
    check(not page.external, '바깥 주소로 요청이 나갔습니다: ' + ', '.join(page.external)[:300])


def standard_db(days=60):
    return {'logs/' + UID: make_doc(make_records(days), make_body(days))}


def screen_text(page, ids=('scr-today', 'scr-history', 'scr-stats')):
    return page.evaluate("(ids)=>ids.map(i=>{const e=document.getElementById(i);return e?e.innerText:''}).join('\\n=====\\n')", list(ids))


AUDIT_JS = """(rootSel) => {
  const root = document.querySelector(rootSel);
  const out = { overflowX: document.documentElement.scrollWidth > window.innerWidth + 1, small: [], tiny: [], clipped: [] };
  if(!root) return Object.assign(out, { missing: true });
  const vw = window.innerWidth;
  root.querySelectorAll('button, a[href], label.btn-primary, label.btn-secondary, input, select, textarea, [role=button]').forEach(el => {
    if(el.classList.contains('vis-hide') || el.classList.contains('ov-close') || el.type==='hidden' || el.type==='file') return;
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    if(r.width===0 || r.height===0 || cs.visibility==='hidden' || cs.display==='none') return;
    if(el.type==='checkbox' || el.type==='radio') return;
    if(r.height < 43.5) out.small.push(((el.innerText||el.getAttribute('aria-label')||el.tagName)+'').slice(0,24)+' '+Math.round(r.width)+'x'+Math.round(r.height));
  });
  root.querySelectorAll('*').forEach(el => {
    const cs = getComputedStyle(el);
    if(cs.display==='none' || cs.visibility==='hidden') return;
    const own = Array.from(el.childNodes).some(n => n.nodeType===3 && n.textContent.trim());
    if(own){
      const fs = parseFloat(cs.fontSize);
      if(fs < 11.9) out.tiny.push((el.textContent||'').trim().slice(0,20)+' '+fs+'px');
      const r = el.getBoundingClientRect();
      if(r.right > vw + 1 || r.left < -1) out.clipped.push((el.textContent||'').trim().slice(0,20)+' '+Math.round(r.left)+'~'+Math.round(r.right));
    }
  });
  return out;
}"""


def audit(page, root_sel, what=''):
    r = page.evaluate(AUDIT_JS, root_sel)
    check(not r.get('missing'), f'{what} 화면을 찾지 못했습니다: {root_sel}')
    check(not r['overflowX'], f'{what} 가로로 넘칩니다')
    check(not r['small'], f'{what} 누르는 곳이 44px보다 작습니다: ' + ', '.join(r['small'][:6]))
    check(not r['tiny'], f'{what} 12px보다 작은 글자가 있습니다: ' + ', '.join(r['tiny'][:6]))
    check(not r['clipped'], f'{what} 화면 밖으로 나간 글자가 있습니다: ' + ', '.join(r['clipped'][:6]))


def shot(page, name):
    d = os.environ.get('PL_SHOTS')
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(d) / (name + '.png')))


# ══════════════════════════════════════════════════════════════════════════════
# 1. 저장 구조: 비어 있는 칸 빼고 저장 / 읽을 때 복원
# ══════════════════════════════════════════════════════════════════════════════
@test('저장 구조: 빈 칸만 빼고, 0·값 있는 칸은 그대로 둡니다')
def t_compact_keeps_values(env):
    page = env.new_page()
    r = page.evaluate("""() => {
      const base = {id:'w_1',date:'2026-12-01',type:'훌라후프',startTime:null,endTime:null,duration:30,avgHr:null,maxHr:null,kcalActive:null,kcalTotal:null,
        avgSpeed:null,distance:null,zones:[0,0,0,0,0],rpe:null,memo:'',hadWarmup:false,kcalEstimated:false,hoopKg:null,hoopCm:null,hoopDir:null,
        maxStreakMin:null,drops:null,discomfort:null,quick:true};
      const full = Object.assign({}, base, {avgHr:120,rpe:5,memo:'메모',hadWarmup:true,kcalEstimated:true,drops:0,discomfort:0,hoopKg:1.1,zones:[0,1,0,0,0],distance:0});
      return { quick: plCompactRec(base), full: plCompactRec(full), unknown: plCompactRec({id:'x',date:'2026-12-02',type:'기타',duration:1,foo:null,bar:''}) };
    }""")
    eq(sorted(r['quick'].keys()), sorted(['id', 'date', 'type', 'duration', 'quick']), '간편 기록의 남는 칸')
    check(r['full']['drops'] == 0 and r['full']['discomfort'] == 0 and r['full']['distance'] == 0, '0 값을 지워 버렸습니다')
    check(r['full']['zones'] == [0, 1, 0, 0, 0] and r['full']['memo'] == '메모' and r['full']['hadWarmup'] is True, '값 있는 칸이 바뀌었습니다')
    check('foo' in r['unknown'] and 'bar' in r['unknown'], '목록에 없는 칸은 건드리면 안 됩니다')
    no_errors(page)


@test('저장 구조: 빼고 → 복원하면 원래 모양과 같습니다(여러 종류 기록)')
def t_compact_roundtrip(env):
    page = env.new_page()
    recs = make_records(80)
    out = page.evaluate("(recs) => recs.map(r => { const c = plCompactRec(r); const e = plExpandRec(JSON.parse(JSON.stringify(c))); return JSON.stringify(e)===JSON.stringify(r) || JSON.stringify(Object.keys(e).sort())===JSON.stringify(Object.keys(r).sort()) && JSON.stringify(e)===JSON.stringify(Object.assign({}, e, r)); })", recs)
    check(all(out), '복원한 기록이 원래와 다릅니다: ' + str([i for i, ok in enumerate(out) if not ok][:5]))
    # 칸 순서가 달라도 값은 같아야 해요(JSON 비교는 순서에 민감하므로 정렬해서 한 번 더)
    out2 = page.evaluate("(recs) => recs.every(r => { const e = plExpandRec(plCompactRec(r)); const a = JSON.stringify(Object.keys(e).sort().map(k=>[k,e[k]])); const b = JSON.stringify(Object.keys(r).sort().map(k=>[k,r[k]])); return a===b; })", recs)
    check(out2, '복원 결과의 칸·값이 원래와 다릅니다')
    no_errors(page)


@test('저장 구조: 예전 방식(전체 칸)으로 저장된 기록도 그대로 읽히고, 처음 저장할 때 줄어듭니다')
def t_legacy_doc_loads_then_shrinks(env):
    recs = make_records(60)
    page = env.new_page(db={'logs/' + UID: make_doc(recs, make_body(60))})
    st = state(page)
    eq(len(st['all']), len(recs), '불러온 기록 수')
    ids = sorted(r['id'] for r in recs)
    eq(sorted(r['id'] for r in st['all']), ids, '불러온 기록 id')
    # 화면 쪽 기록은 항상 '전체 칸' 모양
    check(all(('zones' in r and 'hoopKg' in r and 'memo' in r) for r in st['all']), '불러온 기록에 빈 칸이 복원되지 않았습니다')
    before = len(page.evaluate("window.__fake.getDoc('logs/test-uid').workoutsJson"))
    page.evaluate("plCommit({t:'settings', value:{dailyGoal:30}})")
    settle(page)
    sv = server(page)
    after = len(sv['raw']['workoutsJson'])
    check(after < before * 0.75, f'저장 후 크기가 충분히 줄지 않았습니다: {before} → {after}')
    eq(sorted(r['id'] for r in sv['workouts']), ids, '저장된 기록 id')
    # 값은 그대로: 화면에서 본 기록 == 서버에서 읽어 복원한 기록
    back = page.evaluate("(w)=>{ plSplitRecs(w); return JSON.parse(JSON.stringify(PL_ALL)); }", sv['workouts'])
    key = lambda r: r['id']
    eq(sorted(back, key=key), sorted(st['all'], key=key), '복원한 기록')
    no_errors(page)


@test('저장 구조: 같은 기록이면 전체 칸 문서와 줄인 문서가 같은 화면을 만듭니다')
def t_same_screens_full_vs_compact(env):
    recs, body = make_records(60), make_body(60)
    full_doc = make_doc(recs, body)
    p_a = env.new_page(db={'logs/' + UID: full_doc})
    p_a.evaluate("plCommit({t:'settings', value:{dailyGoal:30}})")
    settle(p_a)
    compact_doc = p_a.evaluate("window.__fake.getDoc('logs/test-uid')")
    p_b = env.new_page(db={'logs/' + UID: compact_doc})
    for p in (p_a, p_b):
        p.evaluate("plGoTab('history')")
        p.evaluate("plGoTab('stats')")
    eq(screen_text(p_b), screen_text(p_a), '새 앱이 보여 주는 화면 글')
    eq(state(p_b)['all'], state(p_a)['all'], '화면 쪽 기록')
    no_errors(p_a)
    no_errors(p_b)


@test('화면: 기록하기 폼으로 저장하면 줄여서 저장되고, 다시 열어도 0 값(떨어뜨림 0·불편감 없음)이 그대로입니다')
def t_form_save_keeps_zero_values(env):
    page = env.new_page(db={'logs/' + UID: make_doc([], [])})
    page.evaluate("plGoTab('add')")
    page.fill('#f-start', '07:10:00')
    page.fill('#f-end', '07:45:00')
    page.fill('#f-avghr', '120')
    page.fill('#f-hoop-kg', '1.1')
    page.fill('#f-hoop-cm', '100')
    page.select_option('#f-hoop-dir', '양방향')
    page.fill('#f-hoop-streak', '6')
    page.fill('#f-hoop-drops', '0')
    page.select_option('#f-hoop-pain', '0')
    page.click('#opt-toggle')
    page.fill('#f-memo', '가짜 메모')
    page.click('#pl-save-btn')
    settle(page)
    sv = server(page)
    eq(len(sv['workouts']), 1, '서버에 저장된 기록 수')
    w = sv['workouts'][0]
    check('maxHr' not in w and 'kcalTotal' not in w and 'distance' not in w and 'rpe' not in w, '빈 칸이 그대로 저장되었습니다: ' + json.dumps(w, ensure_ascii=False))
    check(w.get('drops') == 0 and w.get('discomfort') == 0, '0 값이 사라졌습니다: ' + json.dumps(w, ensure_ascii=False))
    eq((w['duration'], w['avgHr'], w['hoopKg'], w['hoopDir'], w['memo']), (35, 120, 1.1, '양방향', '가짜 메모'), '저장된 값')
    # 다시 열기 → 같은 기록 → 수정 화면에도 0 이 그대로 보여야 해요
    page.reload()
    wait_ready(page)
    rec = state(page)['all'][0]
    eq((rec['drops'], rec['discomfort'], rec['maxHr'], rec['rpe'], rec['zones']), (0, 0, None, None, [0, 0, 0, 0, 0]), '다시 열어 복원한 기록')
    page.evaluate("(id)=>plStartEdit(id)", rec['id'])
    eq(page.input_value('#f-hoop-drops'), '0', '수정 화면의 떨어뜨린 횟수')
    eq(page.input_value('#f-hoop-pain'), '0', '수정 화면의 불편감')
    no_errors(page)


@test('저장 구조: 저장 용량 표시는 실제로 저장되는(줄인) 크기를 기준으로 합니다')
def t_usage_line_uses_compact(env):
    page = env.new_page(db=standard_db(90))
    page.evaluate("plOpenSettings()")
    txt = page.inner_text('#pl-usage-line')
    used = page.evaluate("JSON.stringify(PL_ALL.map(plCompactRec)).length")
    full = page.evaluate("JSON.stringify(PL_ALL).length")
    pct = used / 480000 * 100
    expect = '약 %d%%' % round(pct) if pct >= 1 else '1% 미만'
    check(expect in txt, f'표시 "{txt}" 에 기대한 "{expect}" 가 없습니다')
    check(used < full * 0.75, f'줄인 크기({used})가 전체 크기({full})보다 충분히 작지 않습니다')
    no_errors(page)


@test('저장 구조: 예전 버전 앱이 새 저장 형태를 읽어도 화면이 같고 오류가 없습니다(되돌리기 안전)')
def t_old_app_reads_compact(env):
    old = env.old_root()
    if old is None:
        print('      (건너뜀) git 기록에서 예전 버전을 꺼내지 못했습니다: ' + OLD_COMMIT)
        return
    recs, body = make_records(60), make_body(60)
    full_doc = make_doc(recs, body)
    # 새 앱으로 한 번 저장해서 '줄인 형태'의 문서를 얻어요
    p_new = env.new_page(db={'logs/' + UID: full_doc})
    p_new.evaluate("plCommit({t:'settings', value:{dailyGoal:30}})")
    settle(p_new)
    compact_doc = p_new.evaluate("window.__fake.getDoc('logs/test-uid')")
    check(len(compact_doc['workoutsJson']) < len(full_doc['workoutsJson']) * 0.75, '새 앱이 문서를 줄여 저장하지 않았습니다')
    no_errors(p_new)
    # 예전 앱: 원래(전체 칸) 문서 vs 줄인 문서 → 화면 글이 같아야 해요
    p_a = env.new_page(db={'logs/' + UID: full_doc}, root=old)
    p_b = env.new_page(db={'logs/' + UID: compact_doc}, root=old)
    for p in (p_a, p_b):
        p.evaluate("plGoTab('history')")
        p.evaluate("plGoTab('stats')")
    ta, tb = screen_text(p_a), screen_text(p_b)
    eq(tb, ta, '예전 앱이 보여 주는 화면 글')
    # 기록 하나를 열어 보고, 수정 화면까지 열어도 오류가 없어야 해요
    for p in (p_b,):
        first_id = p.evaluate("PL_WORKOUTS[PL_WORKOUTS.length-1].id")
        p.evaluate("(id)=>{ plOpenDetail(id); }", first_id)
        p.evaluate("plCloseDetail()")
    no_errors(p_a, '예전 앱(전체 칸 문서)')
    no_errors(p_b, '예전 앱(줄인 문서)')


# ══════════════════════════════════════════════════════════════════════════════
# 2. 변경(op): 두 번 적용해도 같은 결과 / 되돌리기 / 검증
# ══════════════════════════════════════════════════════════════════════════════
@test('변경 종류: 두 번 적용해도 결과가 같습니다(모든 종류)')
def t_ops_idempotent(env):
    page = env.new_page(db=standard_db(40))
    res = page.evaluate("""() => {
      const out = {};
      const mk = (id, date) => ({id:id, date:date, type:'훌라후프', duration:20, zones:[0,0,0,0,0], memo:'', quick:true});
      const ops = {
        put:   {t:'put', rec: mk('w_new_1','2026-11-01')},
        del:   {t:'del', id: PL_ALL[3].id},
        addMany:{t:'addMany', recs:[mk('w_new_2','2026-11-02'), mk('w_new_3','2026-11-03')]},
        delSamples:{t:'delSamples'},
        putBody:{t:'putBody', rec:{id:'b_n', date:'2026-11-04', weight:70.5, restingHr:58, waist:80}},
        setBodyWeights:{t:'setBodyWeights', replace:false, items:[{date:'2026-11-05', id:'b_n5', weight:71.2}]},
        settings:{t:'settings', value:{dailyGoal:45}},
        importBackup:{t:'importBackup', workouts:[mk('w_imp_1','2026-10-01'), mk('w_imp_2','2026-10-02')], bodyLogs:[{id:'b_i1', date:'2026-10-01', weight:72, restingHr:null, waist:null}]},
        undoImport:{t:'undoImport', workoutIds:['w_imp_1'], bodyLogs:[{date:'2026-10-01', id:'b_i1'}]}
      };
      Object.keys(ops).forEach(k => {
        const mkState = () => ({ workouts: JSON.parse(JSON.stringify(PL_ALL)), bodyLogs: JSON.parse(JSON.stringify(PL_BODYLOGS)), settings: JSON.parse(JSON.stringify(PL_SETTINGS)) });
        const start = mkState();
        if(k==='undoImport') plApplyOp(start, ops.importBackup);          // 되돌리기는 가져온 뒤에만 의미가 있어요
        const a = JSON.parse(JSON.stringify(start)); plApplyOp(a, ops[k]);
        const once = JSON.stringify(a);
        plApplyOp(a, ops[k]);
        out[k] = { same: JSON.stringify(a)===once, valid: plValidOp(ops[k]), changed: once !== JSON.stringify(start) };
      });
      return out;
    }""")
    for k, v in res.items():
        check(v['valid'], f'{k}: plValidOp 가 올바른 변경을 거절했습니다')
        check(v['same'], f'{k}: 두 번 적용하면 결과가 달라집니다')
    for k in ('put', 'del', 'addMany', 'putBody', 'setBodyWeights', 'settings', 'importBackup', 'undoImport'):
        check(res[k]['changed'], f'{k}: 변경이 아무 일도 하지 않았습니다(시험 자료 확인 필요)')
    no_errors(page)


@test('변경 종류: 백업 가져오기 → 되돌리기 하면 처음 상태와 같습니다')
def t_import_undo_exact(env):
    page = env.new_page(db=standard_db(40))
    res = page.evaluate("""() => {
      const mkState = () => ({ workouts: JSON.parse(JSON.stringify(PL_ALL)), bodyLogs: JSON.parse(JSON.stringify(PL_BODYLOGS)), settings: JSON.parse(JSON.stringify(PL_SETTINGS)) });
      const start = mkState();
      const existing = PL_ALL[2];                       // 이미 있는 기록(같은 id) → 건너뛰어야 함
      const existingBodyDate = PL_BODYLOGS[1].date;      // 이미 있는 날짜 → 건너뛰어야 함
      const recs = [JSON.parse(JSON.stringify(existing)), {id:'w_imp_a', date:'2026-09-01', type:'걷기', duration:30, zones:[0,0,0,0,0], memo:''}];
      recs[0].memo = '가져온 파일의 다른 메모(무시되어야 함)';
      const bl = [{id:'b_imp_x', date:existingBodyDate, weight:99, restingHr:null, waist:null}, {id:'b_imp_y', date:'2026-09-01', weight:75, restingHr:null, waist:null}];
      const added = { workoutIds:['w_imp_a'], bodyLogs:[{date:'2026-09-01', id:'b_imp_y'}] };
      const st = mkState();
      plApplyOp(st, {t:'importBackup', workouts:recs, bodyLogs:bl});
      const afterImport = JSON.stringify(st);
      const keptExisting = st.workouts.find(w => w.id===existing.id).memo === existing.memo;
      const keptBody = st.bodyLogs.find(b => b.date===existingBodyDate).weight !== 99;
      plApplyOp(st, {t:'undoImport', workoutIds:added.workoutIds, bodyLogs:added.bodyLogs});
      return { start: JSON.stringify(start), afterUndo: JSON.stringify(st), afterImport, keptExisting, keptBody,
               addedWorkouts: JSON.parse(afterImport).workouts.length - start.workouts.length, addedBody: JSON.parse(afterImport).bodyLogs.length - start.bodyLogs.length };
    }""")
    check(res['keptExisting'] and res['keptBody'], '이미 있는 기록을 덮어썼습니다(더하기만 해야 합니다)')
    eq(res['addedWorkouts'], 1, '새로 늘어난 운동 기록 수')
    eq(res['addedBody'], 1, '새로 늘어난 몸 기록 수')
    check(res['start'] == res['afterUndo'], '되돌린 뒤 상태가 처음과 다릅니다')
    no_errors(page)


@test('변경 종류: 잘못된 변경은 plValidOp 가 거절합니다')
def t_valid_op_rejects(env):
    page = env.new_page()
    r = page.evaluate("""() => {
      const bad = [
        {t:'importBackup'}, {t:'importBackup', workouts:[], bodyLogs:null}, {t:'importBackup', workouts:[{id:1,date:'2026-01-01'}], bodyLogs:[]},
        {t:'importBackup', workouts:[], bodyLogs:[{id:'x'}]}, {t:'undoImport', workoutIds:[1], bodyLogs:[]}, {t:'undoImport', workoutIds:[]},
        {t:'unknown'}, null, 'x', {t:'importBackup', workouts:new Array(PL_IMPORT_MAX_RECS+1).fill({id:'a', date:'2026-01-01'}), bodyLogs:[]}
      ];
      return bad.map(b => plValidOp(b));
    }""")
    check(not any(r), '거절해야 하는 변경을 통과시켰습니다: ' + str(r))
    no_errors(page)


# ══════════════════════════════════════════════════════════════════════════════
# 3. JSON 내보내기·가져오기 화면
# ══════════════════════════════════════════════════════════════════════════════
def export_json(page):
    with page.expect_download() as dl:
        page.evaluate("plExportJSON()")
    path = dl.value.path()
    return json.loads(Path(path).read_text(encoding='utf-8')), dl.value.suggested_filename


def open_import(page):
    page.evaluate("plOpenSettings()")
    page.get_by_role('button', name='JSON 가져오기').click()
    page.wait_for_selector('#pl-import-overlay.open')


def choose_file(page, data, name='backup.json'):
    if not isinstance(data, (bytes, bytearray)):
        data = (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)).encode('utf-8')
    page.set_input_files('#pl-import-file', {'name': name, 'mimeType': 'application/json', 'buffer': data})


def import_text(page):
    return page.inner_text('#pl-import-body')


@test('가져오기: 내보낸 파일에 운동·몸 기록이 모두 들어갑니다(version 2)')
def t_export_v2(env):
    page = env.new_page(db=standard_db(40))
    data, fname = export_json(page)
    check(re.match(r'박동일지_백업_\d{4}-\d{2}-\d{2}\.json$', fname), '파일 이름이 다릅니다: ' + fname)
    eq((data['app'], data['version']), ('bakgong-log', 2), '표식')
    eq(len(data['workouts']), len(state(page)['all']), '운동 기록 수')
    eq(len(data['bodyLogs']), len(state(page)['body']), '몸 기록 수')
    check('settings' not in data, '설정은 백업에 넣지 않기로 했습니다')
    no_errors(page)


@test('가져오기: 내보내기 → 모두 지우기 → 가져오기 하면 그대로 돌아옵니다')
def t_roundtrip_restore(env):
    page = env.new_page(db=standard_db(50))
    before = state(page)
    data, _ = export_json(page)
    page.evaluate("plDeleteAllData()")
    page.wait_for_function("PL_ALL.length===0 && PL_BODYLOGS.length===0")
    open_import(page)
    choose_file(page, data)
    page.wait_for_selector('#pl-import-body .btn-primary:has-text("가져오기")')
    txt = import_text(page)
    check('운동 기록 새로 넣기' in txt and ('%d개' % len(before['all'])) in txt, '미리보기 숫자가 맞지 않습니다: ' + txt[:300])
    page.click('#pl-import-body button:has-text("가져오기")')
    settle(page)
    after = state(page)
    key = lambda r: r['id']
    eq(sorted(after['all'], key=key), sorted(before['all'], key=key), '복원된 운동 기록')
    eq(sorted(after['body'], key=lambda b: b['date']), sorted(before['body'], key=lambda b: b['date']), '복원된 몸 기록')
    sv = server(page)
    eq(len(sv['workouts']), len(before['all']), '서버에 저장된 운동 기록 수')
    eq(len(sv['body']), len(before['body']), '서버에 저장된 몸 기록 수')
    no_errors(page)


@test('가져오기: 같은 파일을 또 가져오면 새로 넣을 것이 없다고 알리고 아무것도 바꾸지 않습니다')
def t_import_twice(env):
    page = env.new_page(db=standard_db(30))
    data, _ = export_json(page)
    before = state(page)
    open_import(page)
    choose_file(page, data)
    page.wait_for_selector('#pl-import-body .bi-card')
    txt = import_text(page)
    check('새로 넣을 기록이 없어요' in txt, '안내가 없습니다: ' + txt[:300])
    check(page.locator('#pl-import-body button:has-text("가져오기")').count() == 0, '넣을 것이 없는데 가져오기 단추가 있습니다')
    eq(state(page)['all'], before['all'], '기록')
    eq(page.evaluate("PL_PENDING.length"), 0, '보낼 변경')
    no_errors(page)


@test('가져오기: 예전 형식(운동 기록 목록만 든 파일)도 가져옵니다')
def t_import_old_array(env):
    page = env.new_page(db={'logs/' + UID: make_doc([], [])})
    old_file = make_records(20)          # 예전 내보내기 = 목록
    open_import(page)
    choose_file(page, old_file)
    page.wait_for_selector('#pl-import-body .btn-primary:has-text("가져오기")')
    page.click('#pl-import-body button:has-text("가져오기")')
    settle(page)
    eq(len(state(page)['all']), 20, '가져온 운동 기록 수')
    eq(len(server(page)['workouts']), 20, '서버 운동 기록 수')
    no_errors(page)


@test('가져오기: 가져온 직후 되돌리기를 누르면 가져오기 전으로 돌아갑니다')
def t_import_undo_button(env):
    page = env.new_page(db=standard_db(20))
    before = state(page)
    extra = [dict(blank('w_extra_%d' % i, '2025-0%d-1%d' % (1 + i % 8, i % 9), '걷기', 25), quick=True) for i in range(6)]
    open_import(page)
    choose_file(page, {'app': 'bakgong-log', 'version': 2, 'workouts': extra, 'bodyLogs': [{'id': 'b_old', 'date': '2025-01-01', 'weight': 80, 'restingHr': None, 'waist': None}]})
    page.wait_for_selector('#pl-import-body .btn-primary:has-text("가져오기")')
    page.click('#pl-import-body button:has-text("가져오기")')
    settle(page)
    eq(len(state(page)['all']), len(before['all']) + 6, '가져온 뒤 운동 기록 수')
    page.get_by_role('button', name='되돌리기').click()
    settle(page)
    after = state(page)
    eq(after['all'], before['all'], '되돌린 뒤 운동 기록')
    eq(after['body'], before['body'], '되돌린 뒤 몸 기록')
    sv = server(page)
    eq(len(sv['workouts']), len(before['all']), '서버 운동 기록 수')
    eq(len(sv['body']), len(before['body']), '서버 몸 기록 수')
    no_errors(page)


@test('가져오기: 잘못된 파일(글·CSV·다른 JSON)은 이유를 알리고 아무것도 넣지 않습니다')
def t_import_bad_files(env):
    page = env.new_page(db=standard_db(10))
    before = state(page)
    cases = [(b'hello world', 'bad-json'), (b'', 'bad-json'), ('날짜,종류\n2026-01-01,걷기'.encode(), 'bad-json'),
             (b'{"a":1}', 'not-backup'), (b'"text"', 'not-backup'), (b'[]', 'empty'), (b'{"workouts":[],"bodyLogs":[]}', 'empty'),
             (json.dumps([{'id': 1, 'date': 'x'}, 5, None]).encode(), 'empty')]
    open_import(page)
    for data, code in cases:
        choose_file(page, data)
        page.wait_for_selector('#pl-import-body .bi-err')
        txt = import_text(page)
        check('가져오기' not in [b.inner_text() for b in page.query_selector_all('#pl-import-body .btn-primary')], f'{code}: 가져오기 단추가 보입니다')
        check(len(txt) > 10, f'{code}: 안내가 비었습니다')
    eq(state(page)['all'], before['all'], '기록')
    eq(page.evaluate("PL_PENDING.length"), 0, '보낼 변경')
    no_errors(page)


@test('가져오기: 믿을 수 없는 파일(이상한 값·스크립트·__proto__)도 안전하게 걸러냅니다')
def t_import_hostile(env):
    page = env.new_page(db={'logs/' + UID: make_doc([], [])})
    good = blank('w_good_1', '2026-11-01', '훌라후프', 30)
    evil = [
        dict(blank('w_evil_memo', '2026-11-02', '훌라후프', 30), memo='<img src=x onerror="window.__pwned=1"><script>window.__pwned=2</script>' + 'ㅋ' * 5000),
        dict(blank('w_evil_nums', '2026-11-03', '러닝', 30), avgHr=99999, maxHr='abc', distance=-5, hoopKg=1e9, rpe=77, discomfort=9, hoopDir='<b>x</b>'),
        dict(blank('bad id with spaces', '2026-11-04', '러닝', 30)),
        dict(blank('w_evil_date', '2026-13-45', '러닝', 30)),
        dict(blank('w_evil_date2', '1999-01-01', '러닝', 30)),
        dict(blank('w_evil_type', '2026-11-05', '해킹', 30)),
        dict(blank('w_evil_dur', '2026-11-06', '러닝', 30), duration='30'),
        dict(blank('w_evil_dur2', '2026-11-07', '러닝', 30), duration=99999),
        dict(blank('w_str_empty', '2026-11-08', '근력', 0), exercises=[{'name': '', 'sets': [1]}, {'name': 'x', 'sets': ['a', -1]}]),
        dict(blank('w_extra_keys', '2026-11-09', '걷기', 20), admin=True, **{'__proto__': {'polluted': 'yes'}, 'constructor': 'x'}),
        dict(blank('w_good_1', '2026-11-01', '걷기', 99)),           # 같은 id → 첫 번째만
        'string', 12, None, [1, 2],
    ]
    body = [{'id': 'b1', 'date': '2026-11-01', 'weight': 70, 'restingHr': None, 'waist': None},
            {'id': 'b2', 'date': '2026-11-02', 'weight': 5, 'restingHr': None, 'waist': None},
            {'id': 'b3', 'date': '2026-11-03', 'weight': None, 'restingHr': None, 'waist': None},
            {'id': 'b4', 'date': 'zzz', 'weight': 70, 'restingHr': None, 'waist': None},
            {'date': '2026-11-04', 'weight': 71, 'restingHr': 61, 'waist': 82}]
    raw = json.dumps({'app': 'bakgong-log', 'version': 2, 'workouts': [good] + evil, 'bodyLogs': body}, ensure_ascii=False)
    raw = raw.replace('"admin": true', '"admin": true, "__proto__": {"polluted": "yes"}')
    open_import(page)
    choose_file(page, raw)
    page.wait_for_selector('#pl-import-body .btn-primary:has-text("가져오기")')
    page.click('#pl-import-body button:has-text("가져오기")')
    settle(page)
    st = state(page)
    ids = sorted(r['id'] for r in st['all'])
    eq(ids, ['w_evil_memo', 'w_evil_nums', 'w_extra_keys', 'w_good_1'], '넣어진 기록')
    nums = [r for r in st['all'] if r['id'] == 'w_evil_nums'][0]
    check(nums['avgHr'] is None and nums['maxHr'] is None and nums['distance'] is None and nums['hoopKg'] is None and nums['rpe'] is None
          and nums['discomfort'] is None and nums['hoopDir'] is None, '범위 밖의 값이 그대로 들어갔습니다: ' + json.dumps(nums, ensure_ascii=False))
    check([r for r in st['all'] if r['id'] == 'w_good_1'][0]['type'] == '훌라후프', '같은 id가 겹칠 때 첫 번째가 아닌 것이 들어갔습니다')
    memo = [r for r in st['all'] if r['id'] == 'w_evil_memo'][0]['memo']
    check(len(memo) <= 2000, '너무 긴 메모를 줄이지 않았습니다')
    ext = [r for r in st['all'] if r['id'] == 'w_extra_keys'][0]
    check('admin' not in ext and 'constructor' not in ext and ext.get('polluted') is None, '모르는 칸이 들어갔습니다')
    eq(sorted(b['date'] for b in st['body']), ['2026-11-01', '2026-11-04'], '넣어진 몸 기록')
    check([b for b in st['body'] if b['date'] == '2026-11-04'][0]['id'] == 'b_2026-11-04', 'id 없는 몸 기록의 id가 날짜로 만들어지지 않았습니다')
    check(page.evaluate("({}).polluted") is None, '전역 객체가 오염되었습니다')
    # 메모가 화면에서 글자로만 보이는지: 기록 상세를 열어 본다
    page.evaluate("plOpenDetail('w_evil_memo')")
    check(page.evaluate("window.__pwned") is None, '메모 안의 스크립트가 실행되었습니다')
    check(page.locator('#pl-detail-content img[src="x"]').count() == 0, '메모가 HTML로 해석되었습니다')
    no_errors(page)


@test('가져오기: 저장 한도를 넘는 파일은 넣지 않고 이유를 알립니다')
def t_import_too_big(env):
    page = env.new_page(db=standard_db(20))
    before = state(page)
    big = []
    for i in range(3200):
        r = blank('w_big_%05d' % i, '2020-%02d-%02d' % (1 + i % 12, 1 + i % 28), '훌라후프', 30)
        r['avgHr'] = 100 + i % 40
        r['memo'] = '가짜 메모 ' * 12
        r['rpe'] = 5
        big.append(r)
    open_import(page)
    choose_file(page, {'app': 'bakgong-log', 'version': 2, 'workouts': big, 'bodyLogs': []})
    page.wait_for_selector('#pl-import-body .bi-card')
    txt = import_text(page)
    check('저장 한도를 넘어서' in txt, '한도 초과 안내가 없습니다: ' + txt[:300])
    check(page.locator('#pl-import-body .btn-primary:has-text("가져오기")').count() == 0, '한도를 넘는데 가져오기 단추가 있습니다')
    eq(state(page)['all'], before['all'], '기록')
    eq(page.evaluate("PL_PENDING.length"), 0, '보낼 변경')
    no_errors(page)


@test('가져오기: 10MB가 넘는 파일은 읽지 않고 알립니다')
def t_import_huge_file(env):
    page = env.new_page(db=standard_db(5))
    open_import(page)
    choose_file(page, b'[' + b' ' * (11 * 1024 * 1024) + b']')
    page.wait_for_selector('#pl-import-body .bi-err')
    check('너무 커요' in import_text(page), '안내가 없습니다')
    no_errors(page)


@test('화면: 가져오기 덮개가 폭 390·320, 밝게·어둡게, 큰 글자에서 넘치지 않고 누르는 곳이 44px 이상입니다')
def t_import_layout(env):
    data = {'app': 'bakgong-log', 'version': 2, 'workouts': make_records(12), 'bodyLogs': make_body(12)}
    data['workouts'] = [dict(r, id=r['id'] + '_n') for r in data['workouts']]
    for vw, dark, font in ((390, False, ''), (320, False, ''), (320, True, '26px'), (390, True, '')):
        page = env.new_page(db=standard_db(10), viewport=(vw, 800), dark=dark)
        if font:
            page.evaluate("(f)=>{ document.documentElement.style.fontSize=f; }", font)
        tag = f'{vw}px{" 어둡게" if dark else ""}{" 큰글자" if font else ""}'
        page.evaluate("plOpenSettings()")
        audit(page, '#pl-settings-overlay', tag + ' 설정(데이터 영역)')
        page.get_by_role('button', name='JSON 가져오기').click()
        page.wait_for_selector('#pl-import-overlay.open')
        audit(page, '#pl-import-overlay', tag + ' 가져오기 처음')
        shot(page, f'import-start-{vw}{"d" if dark else ""}')
        choose_file(page, data)
        page.wait_for_selector('#pl-import-body .btn-primary:has-text("가져오기")')
        audit(page, '#pl-import-overlay', tag + ' 가져오기 확인')
        shot(page, f'import-preview-{vw}{"d" if dark else ""}')
        choose_file(page, b'not json')
        page.wait_for_selector('#pl-import-body .bi-err')
        audit(page, '#pl-import-overlay', tag + ' 가져오기 오류')
        no_errors(page)


@test('가져오기: 불러오기에 실패한 상태에서는 열리지 않습니다(안전장치)')
def t_import_blocked_when_load_failed(env):
    page = env.new_page(db=standard_db(5), wait=False)
    # 불러오기를 실패시키려면 페이지가 열리기 전에 실패를 걸어야 해서, 열린 뒤 다시 불러오기를 실패시켜 시험
    wait_ready(page)
    page.evaluate("window.__fake.failNext('get','unavailable',1)")
    page.evaluate("plLoad()")
    page.wait_for_function("PL_LOAD_FAILED===true")
    page.evaluate("plOpenSettings()")
    page.get_by_role('button', name='JSON 가져오기').click()
    check(page.locator('#pl-import-overlay.open').count() == 0, '불러오기에 실패했는데 가져오기가 열렸습니다')
    page.errors = [e for e in page.errors if 'load failed' not in e]
    no_errors(page)


# ══════════════════════════════════════════════════════════════════════════════
# 4. 저장 안전장치 · 규칙 파일
# ══════════════════════════════════════════════════════════════════════════════
@test('안전장치: 불러오기에 실패하면 서버 기록을 덮어쓰지 않고, 설정 저장도 막습니다')
def t_load_failed_no_overwrite(env):
    db = standard_db(30)
    page = env.new_page(db=db, wait=False)
    wait_ready(page)
    before_doc = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    page.evaluate("window.__fake.resetLog(); window.__fake.failNext('get','unavailable',1)")
    page.evaluate("plLoad()")
    page.wait_for_function("PL_LOAD_FAILED===true")
    page.evaluate("plOpenSettings()")
    page.fill('#s-age', '99')
    page.evaluate("plSaveSettings()")
    page.wait_for_timeout(300)
    eq(page.evaluate("window.__fake.log.writes.length"), 0, '불러오기 실패 중 서버에 쓴 횟수')
    eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before_doc, '서버 문서')
    eq(page.evaluate("PL_PENDING.length"), 0, '쌓인 변경')
    # 이 상태에서 기록을 추가해도 서버의 기존 기록 위에 더해져야 해요(덮어쓰기 금지)
    page.evaluate("plCommit({t:'put', rec:{id:'w_after_fail', date:'2026-12-10', type:'걷기', duration:15, zones:[0,0,0,0,0], memo:''}})")
    settle(page)
    sv = server(page)
    check(len(sv['workouts']) == len(json.loads(before_doc['workoutsJson'])) + 1, '실패 뒤 저장이 기존 기록을 지웠습니다')
    page.errors = [e for e in page.errors if 'load failed' not in e]
    no_errors(page)


@test('안전장치: 서버에 못 보낸 변경은 기기에 남았다가 다시 열면 이어서 저장됩니다')
def t_pending_survives_reload(env):
    page = env.new_page(db=standard_db(20))
    page.evaluate("window.__fake.offline(true)")
    page.evaluate("plCommit({t:'importBackup', workouts:[{id:'w_off_1', date:'2026-05-01', type:'걷기', duration:20, zones:[0,0,0,0,0], memo:''}], bodyLogs:[{id:'b_off', date:'2026-05-01', weight:70, restingHr:null, waist:null}]})")
    page.wait_for_function("PL_FLUSH_FAILED===true")
    stored = page.evaluate("localStorage.getItem('pl-pending:test-uid')")
    check(stored and 'w_off_1' in stored, '못 보낸 변경이 기기에 보관되지 않았습니다')
    eq(len(server(page)['workouts']), len(make_records(20)), '오프라인인데 서버가 바뀌었습니다')
    page.evaluate("window.__fake.clearFailures()")
    page.reload()
    wait_ready(page)
    settle(page, timeout=15000)
    sv = server(page)
    check(any(w['id'] == 'w_off_1' for w in sv['workouts']) and any(b['id'] == 'b_off' for b in sv['body']), '다시 열었는데 이어서 저장되지 않았습니다')
    page.errors = [e for e in page.errors if 'save failed' not in e]
    no_errors(page)


@test('안전장치: 저장 한도를 넘는 변경은 서버로 보내지 않습니다')
def t_too_big_not_sent(env):
    recs = []
    i = 0
    while len(compact_json(recs)) < 470000:       # 메모가 길면 '줄인 모양'으로도 크기가 그대로라서 한도에 가까워져요
        recs.append({'id': 'w_fill_%05d' % i, 'date': '2021-%02d-%02d' % (1 + i % 12, 1 + i % 28), 'type': '훌라후프', 'duration': 30,
                     'memo': '가짜 메모 ' * 60})
        i += 1
    check(len(compact_json(recs)) < 480000, '시험 자료가 앱 한도를 이미 넘었습니다')
    doc = make_doc(recs, [])
    page = env.new_page(db={'logs/' + UID: doc})
    before = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    page.evaluate("window.__fake.resetLog()")
    page.evaluate("plCommit({t:'put', rec:{id:'w_over', date:'2026-12-10', type:'훌라후프', duration:30, zones:[0,0,0,0,0], memo:'" + 'ㅋ' * 12000 + "'}})")
    page.wait_for_function("PL_FLUSH_FAILED===true")
    eq(page.evaluate("PL_FLUSH_ERR"), 'too-big', '실패 이유')
    eq(page.evaluate("window.__fake.log.writes.length"), 0, '서버에 쓴 횟수')
    eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before, '서버 문서')
    page.errors = [e for e in page.errors if 'save failed' not in e]
    no_errors(page)


@test('규칙 파일: firestore.rules 가 있고, 앱의 글자 수 한도가 규칙 한도보다 작습니다')
def t_rules_file_matches_code(env):
    rules = env.rules
    check(rules['text'], 'firestore.rules 파일이 없습니다')
    t = rules['text']
    check('match /logs/{uid}' in t and 'request.auth.uid == uid' in t, '규칙 파일에 logs/{uid} 본인 확인이 없습니다')
    check('workoutsJson is string' in t, 'workoutsJson 형식 확인이 규칙에 없습니다')
    src = (ROOT / 'index.html').read_text(encoding='utf-8')
    m = re.search(r'const PL_MAX_JSON\s*=\s*(\d+)', src)
    check(m, 'index.html 에서 PL_MAX_JSON 을 찾지 못했습니다')
    app_limit = int(m.group(1))
    check(app_limit < rules['limit'], f'앱 한도({app_limit})가 규칙 한도({rules["limit"]})보다 작아야 합니다')
    mb = re.search(r'const PL_BI_BODY_JSON_MAX\s*=\s*(\d+)', src)
    check(mb and app_limit + int(mb.group(1)) + 20000 < 1048576, '운동 한도 + 몸 기록 한도가 문서 1MiB 제한에 여유가 없습니다')


@test('규칙 파일: 현재 규칙에서는 문서 삭제가 거절되어, 전체 삭제는 빈 기록으로 덮어씁니다')
def t_rules_delete_fallback(env):
    page = env.new_page(db=standard_db(10))
    page.evaluate("window.__fake.resetLog()")
    page.evaluate("plDeleteAllData()")
    page.wait_for_function("PL_ALL.length===0")
    if env.rules['allowDelete']:
        check(page.evaluate("window.__fake.hasDoc('logs/test-uid')") is False, '삭제를 허용하는 규칙인데 문서가 남았습니다')
    else:
        doc = page.evaluate("window.__fake.getDoc('logs/test-uid')")
        check(doc is not None and doc['workoutsJson'] == '[]' and doc['bodyLogsJson'] == '[]' and 'settingsJson' not in doc, '빈 기록으로 덮어쓰지 않았습니다: ' + str(doc))
    page.errors = [e for e in page.errors if 'delete all failed' not in e]
    no_errors(page)


@test('화면: 바깥 주소 요청이 없고 오류 없이 네 화면이 열립니다')
def t_basic_screens(env):
    page = env.new_page(db=standard_db(45))
    for tab in ('today', 'add', 'history', 'stats'):
        page.evaluate("(t)=>plGoTab(t)", tab)
        page.wait_for_timeout(60)
    page.evaluate("plOpenSettings()")
    page.evaluate("plCloseSettings()")
    no_errors(page)


# ── 실행 ─────────────────────────────────────────────────────────────────────
def main():
    from playwright.sync_api import sync_playwright
    only = sys.argv[1] if len(sys.argv) > 1 else ''
    selected = [(n, f) for n, f in TESTS if only in n]
    if not selected:
        print('실행할 시험이 없습니다:', only)
        return 1
    passed, failed = 0, []
    with sync_playwright() as pw:
        env = Env(pw)
        try:
            for i, (name, fn) in enumerate(selected, 1):
                try:
                    fn(env)
                    passed += 1
                    print(f'[{i:02d}] 통과  {name}')
                except Exception as e:
                    failed.append(name)
                    msg = str(e) if isinstance(e, Fail) else ''.join(traceback.format_exception_only(type(e), e)).strip()
                    print(f'[{i:02d}] 실패  {name}\n      {msg}')
                    if not isinstance(e, Fail):
                        tb = traceback.format_exc().strip().splitlines()[-6:]
                        print('      ' + '\n      '.join(tb))
        finally:
            env.close()
    print(f'\n시험 {len(selected)}개 중 통과 {passed}개, 실패 {len(failed)}개')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
