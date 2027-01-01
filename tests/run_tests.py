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
                    'strengthWeekly': 2, 'heightCm': 172, 'age': 38, 'gender': 'M',
                    'consent': {'v': 1, 'at': '2026-12-16T00:00:00.000Z'}, 'firstQ': True}     # 동의·첫 질문이 이미 끝난 사람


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
    // 작게 보이는 ×처럼 ::after로 누르는 범위만 넓힌 단추는 넓힌 크기로 잽니다(index.html 화면 디자인 약속)
    let tapH = r.height, tapW = r.width;
    const ps = getComputedStyle(el, '::after');
    if(ps && ps.content !== 'none' && ps.position === 'absolute'){ tapH = Math.max(tapH, parseFloat(ps.height) || 0); tapW = Math.max(tapW, parseFloat(ps.width) || 0); }
    if(tapH < 43.5) out.small.push(((el.innerText||el.getAttribute('aria-label')||el.tagName)+'').slice(0,24)+' '+Math.round(tapW)+'x'+Math.round(tapH));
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
    check(overlay_open(page, 'pl-consent-overlay'), '모든 데이터를 지운 뒤에는 동의를 다시 받아야 합니다')
    agree(page)                                                          # 지우면 동의 기록도 지워지므로 다시 동의 → 처음 쓰는 사람처럼 첫 질문
    page.click('#pl-firstq-overlay button.btn-secondary')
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



# ══════════════════════════════════════════════════════════════════════════════
# 2. 개인정보·첫 사용 흐름: 건강정보 동의 · 첫 질문 · 계정 삭제 · 둘러보기 · 로그인 화면 · 처리방침
# ══════════════════════════════════════════════════════════════════════════════
CONSENT = {'v': 1, 'at': '2026-12-01T00:00:00.000Z'}


def overlay_open(page, oid):
    return page.evaluate("(i)=>{const e=document.getElementById(i);return !!e && e.classList.contains('open')}", oid)


def new_user_db(settings=None):
    """처음 쓰는 사람: 기록·몸 기록이 없고 설정도 비어 있음(동의 기록 없음)."""
    return {'logs/' + UID: make_doc([], [], settings=settings if settings is not None else {})}


def writes(page):
    return page.evaluate("window.__fake.log.writes.length")


def toast_text(page):
    return page.evaluate("document.getElementById('pl-toast').textContent")


def agree(page):
    page.check('#pl-consent-c1')
    page.check('#pl-consent-c2')
    page.click('#pl-consent-overlay button.btn-primary')


@test('동의: 동의 기록이 없는 사람에게는 로그인 직후 건강정보 동의 화면이 먼저 뜨고, 동의 전에는 서버에 아무것도 쓰지 않습니다')
def t_consent_shown_first(env):
    db = {'logs/' + UID: make_doc(make_records(20), make_body(20), settings={'dailyGoal': 45, 'heightCm': 172, 'age': 38})}
    page = env.new_page(db=db, onboarding_seen=False)
    check(overlay_open(page, 'pl-consent-overlay'), '동의 화면이 뜨지 않았습니다')
    check(not overlay_open(page, 'pl-onboarding-overlay'), '동의 전에 소개 화면이 먼저 떴습니다')
    check(not overlay_open(page, 'pl-firstq-overlay'), '동의 전에 첫 질문이 먼저 떴습니다')
    txt = page.inner_text('#pl-consent-overlay')
    for w in ['건강정보', '구글', 'Anthropic', '국외', '만 14세', '동의하지 않', '삭제']:
        check(w in txt, f'동의 화면에 "{w}" 안내가 없습니다')
    eq(writes(page), 0, '동의 전 서버 쓰기 횟수')
    eq(state(page)['pending'], 0, '동의 전 쌓인 변경')
    shot(page, 'consent-390')
    no_errors(page)


@test('동의: 두 칸을 모두 체크해야 시작할 수 있고, 동의하면 동의 기록이 다른 설정을 지우지 않고 서버에 저장됩니다')
def t_consent_accept(env):
    db = {'logs/' + UID: make_doc(make_records(20), make_body(20), settings={'dailyGoal': 45, 'heightCm': 172, 'age': 38})}
    page = env.new_page(db=db)
    page.click('#pl-consent-overlay button.btn-primary')                       # 아무것도 체크하지 않음
    check(page.is_visible('#pl-consent-err') and overlay_open(page, 'pl-consent-overlay'), '체크 없이 눌렀는데 안내 없이 넘어갔습니다')
    page.check('#pl-consent-c1')
    page.click('#pl-consent-overlay button.btn-primary')                       # 만 14세 칸만 빠짐
    check(overlay_open(page, 'pl-consent-overlay'), '한 칸만 체크했는데 넘어갔습니다')
    eq(writes(page), 0, '체크가 모자란 동안 서버 쓰기 횟수')
    page.check('#pl-consent-c2')
    page.click('#pl-consent-overlay button.btn-primary')
    check(not overlay_open(page, 'pl-consent-overlay'), '동의했는데 화면이 닫히지 않았습니다')
    settle(page)
    sv = server(page)
    c = sv['settings'].get('consent')
    check(isinstance(c, dict) and c.get('v') == 1 and re.match(r'^\d{4}-\d{2}-\d{2}T', str(c.get('at'))), f'동의 기록이 이상합니다: {c}')
    eq((sv['settings'].get('dailyGoal'), sv['settings'].get('heightCm'), sv['settings'].get('age')), (45, 172, 38), '같이 저장돼 있던 설정')
    eq(len(sv['workouts']), 20, '기록 수는 그대로')
    check(not overlay_open(page, 'pl-firstq-overlay'), '이미 기록이 있는 사람에게 첫 질문이 떴습니다')
    page.reload()
    wait_ready(page)
    check(not overlay_open(page, 'pl-consent-overlay'), '다시 열었을 때 또 동의를 물었습니다')
    no_errors(page)


@test('동의: 동의하지 않고 나가기를 누르면 로그아웃되고, 서버에는 아무것도 쓰지 않습니다')
def t_consent_decline(env):
    page = env.new_page(db=new_user_db())
    before = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    page.click('#pl-consent-overlay button.btn-secondary')
    page.wait_for_selector('#login-screen:not(.hide)')
    check(not overlay_open(page, 'pl-consent-overlay'), '나갔는데 동의 화면이 남았습니다')
    eq(page.evaluate("window.__fake.log.signOuts"), 1, '로그아웃 횟수')
    eq(writes(page), 0, '서버 쓰기 횟수')
    eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before, '서버 문서')
    no_errors(page)


@test('동의: 버전 1 동의가 있으면 묻지 않고, 기록이 낡았거나 이상하거나 없으면 다시 묻습니다')
def t_consent_versions(env):
    cases = [({'v': 1, 'at': 'x'}, False), ({'v': 2, 'at': 'x'}, False), ({'v': 0, 'at': 'x'}, True), ({'at': 'x'}, True),
             ({'v': '1'}, True), ('yes', True), (True, True), (None, True)]
    for cons, expect in cases:
        st = {'dailyGoal': 30}
        if cons is not None:
            st['consent'] = cons
        page = env.new_page(db={'logs/' + UID: make_doc(make_records(10), [], settings=st)})
        eq(overlay_open(page, 'pl-consent-overlay'), expect, f'동의 기록 {cons!r} 일 때 동의 화면')
        no_errors(page)
        page.context.close()


@test('동의: 불러오기에 실패한 상태에서는 동의 화면을 띄우지 않고 서버에 쓰지 않습니다(동의한 사람을 또 묻거나 설정을 덮지 않도록)')
def t_consent_not_when_load_failed(env):
    for db in ({'logs/' + UID: make_doc(make_records(10), [], settings={'dailyGoal': 30, 'consent': CONSENT})}, new_user_db()):
        page = env.new_page(db=db)
        page.evaluate("window.__fake.resetLog(); document.getElementById('pl-consent-overlay').classList.remove('open')")   # 새 사용자 쪽은 일부러 닫아 두고, 실패한 불러오기 뒤에 다시 열리지 않는지 봅니다
        page.evaluate("window.__fake.failNext('get','unavailable',1)")
        page.evaluate("plLoad()")
        page.wait_for_function("PL_LOAD_FAILED===true")
        check(not overlay_open(page, 'pl-consent-overlay'), '불러오기에 실패했는데 동의 화면이 떴습니다')
        check(not overlay_open(page, 'pl-firstq-overlay'), '불러오기에 실패했는데 첫 질문이 떴습니다')
        eq(writes(page), 0, '불러오기 실패 중 서버 쓰기 횟수')
        eq(page.evaluate("plMaybeShowConsent()"), False, '동의 화면 띄우기 함수의 반환값')
        page.errors = [e for e in page.errors if 'load failed' not in e]
        no_errors(page)
        page.context.close()


@test('동의: 설정을 저장해도 동의 기록은 남고, 모든 데이터를 지우면 동의도 함께 지워져 다시 받습니다')
def t_consent_kept_then_reasked(env):
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(12), make_body(12), settings={'dailyGoal': 30})})
    agree(page)
    settle(page)
    page.evaluate("plOpenSettings()")
    page.fill('#s-age', '41')
    page.evaluate("plSaveSettings()")
    settle(page)
    s = server(page)['settings']
    check(s.get('consent', {}).get('v') == 1 and s.get('age') == 41, f'설정을 저장하자 동의 기록이 사라졌습니다: {s}')
    page.evaluate("plDeleteAllData()")
    page.wait_for_function("PL_ALL.length===0")
    check(overlay_open(page, 'pl-consent-overlay'), '모든 데이터를 지운 뒤 동의 화면이 다시 뜨지 않았습니다')
    doc = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    check(doc is None or 'settingsJson' not in doc, '동의 기록이 서버에 남았습니다')
    agree(page)                                                                   # 다시 동의하면 처음 쓰는 사람처럼 첫 질문으로 이어짐
    check(overlay_open(page, 'pl-firstq-overlay'), '다시 동의한 뒤 첫 질문이 뜨지 않았습니다')
    page.errors = [e for e in page.errors if 'delete all failed' not in e]
    no_errors(page)


@test('첫 질문: 처음 쓰는 사람은 동의 → 소개 → 첫 질문 순서로 보고, 고른 값이 설정에 저장되어 기본 운동·홈 단추에 쓰입니다')
def t_first_questions_flow(env):
    page = env.new_page(db=new_user_db(), onboarding_seen=False)
    check(overlay_open(page, 'pl-consent-overlay'), '동의 화면이 먼저 떠야 합니다')
    check(not overlay_open(page, 'pl-onboarding-overlay') and not overlay_open(page, 'pl-firstq-overlay'), '동의 전에 다른 안내가 떴습니다')
    agree(page)
    check(overlay_open(page, 'pl-onboarding-overlay'), '동의 뒤 소개 화면이 뜨지 않았습니다')
    check(not overlay_open(page, 'pl-firstq-overlay'), '소개 화면을 보기 전에 첫 질문이 떴습니다')
    page.evaluate("plCloseOnboarding()")
    check(overlay_open(page, 'pl-firstq-overlay'), '소개를 마친 뒤 첫 질문이 뜨지 않았습니다')
    types = page.evaluate("PL_TYPES")
    eq(page.evaluate("[...document.querySelectorAll('#pl-fq-type .chip')].map(c=>c.textContent)"), types, '운동 종류 칩')
    eq(page.evaluate("[...document.querySelectorAll('#pl-fq-goal .chip')].map(c=>c.textContent)"), ['줄이고 싶어요', '유지하고 싶어요', '늘리고 싶어요'], '목표 칩')
    page.click('#pl-fq-type .chip[data-v="실내자전거"]')
    page.click('#pl-fq-goal .chip[data-v="lose"]')
    eq(page.get_attribute('#pl-fq-type .chip[data-v="실내자전거"]', 'aria-pressed'), 'true', '고른 칩의 선택 표시')
    page.click('#pl-fq-type .chip[data-v="러닝"]')                                # 하나만 선택
    eq(page.get_attribute('#pl-fq-type .chip[data-v="실내자전거"]', 'aria-pressed'), 'false', '다른 칩을 고르면 앞의 선택이 풀려야 함')
    page.click('#pl-fq-type .chip[data-v="러닝"]')                                # 다시 누르면 풀림
    eq(page.get_attribute('#pl-fq-type .chip[data-v="러닝"]', 'aria-pressed'), 'false', '같은 칩을 다시 누르면 풀려야 함')
    page.click('#pl-fq-type .chip[data-v="실내자전거"]')
    page.fill('#fq-height', '170')
    page.fill('#fq-age', '40')
    page.click('#pl-firstq-overlay button.btn-primary')
    check(not overlay_open(page, 'pl-firstq-overlay'), '시작하기를 눌렀는데 화면이 닫히지 않았습니다')
    settle(page)
    s = server(page)['settings']
    eq({k: s.get(k) for k in ('mainType', 'bodyGoal', 'heightCm', 'age', 'firstQ')},
       {'mainType': '실내자전거', 'bodyGoal': 'lose', 'heightCm': 170, 'age': 40, 'firstQ': True}, '저장된 첫 질문 답')
    check(s.get('consent', {}).get('v') == 1, '동의 기록이 함께 저장되어야 합니다')
    eq(page.evaluate("plDefaultType()"), '실내자전거', '기록하기 탭의 기본 종류')
    page.evaluate("plGoTab('today')")
    check('실내자전거' in page.inner_text('#scr-today'), '홈 단추에 주로 하는 운동이 보이지 않습니다')
    page.evaluate("plQuickRecord()")
    settle(page)
    eq([w['type'] for w in server(page)['workouts']], ['실내자전거'], '빠른 기록의 종류')
    page.reload()
    wait_ready(page)
    check(not overlay_open(page, 'pl-firstq-overlay') and not overlay_open(page, 'pl-consent-overlay'), '다시 열었을 때 같은 질문을 또 했습니다')
    no_errors(page)


@test('첫 질문: 나중에 할게요는 아무 값도 저장하지 않고 닫히며, 다시 묻지 않습니다')
def t_first_questions_skip(env):
    page = env.new_page(db=new_user_db({'consent': CONSENT}))
    check(overlay_open(page, 'pl-firstq-overlay'), '동의가 이미 있는 처음 사용자에게 첫 질문이 떠야 합니다')
    shot(page, 'firstq-390')
    page.click('#pl-firstq-overlay button.btn-secondary')
    check(not overlay_open(page, 'pl-firstq-overlay'), '닫히지 않았습니다')
    settle(page)
    s = server(page)['settings']
    eq(s.get('firstQ'), True, '다시 묻지 않는 표시')
    for k in ('mainType', 'bodyGoal'):
        check(s.get(k) is None, f'건너뛰었는데 {k} 가 저장됐습니다: {s.get(k)}')
    check(not s.get('heightCm') and not s.get('age'), '건너뛰었는데 키·나이가 저장됐습니다')
    page.reload()
    wait_ready(page)
    check(not overlay_open(page, 'pl-firstq-overlay'), '다시 열었을 때 또 물었습니다')
    no_errors(page)


@test('첫 질문: 키·나이가 범위를 벗어나면 이유를 알리고 저장하지 않습니다')
def t_first_questions_validation(env):
    page = env.new_page(db=new_user_db({'consent': CONSENT}))
    page.fill('#fq-height', '10')
    page.click('#pl-firstq-overlay button.btn-primary')
    check(page.is_visible('#pl-fq-err') and '키' in page.inner_text('#pl-fq-err'), '키 오류 안내가 없습니다')
    check(overlay_open(page, 'pl-firstq-overlay'), '잘못된 값인데 닫혔습니다')
    page.fill('#fq-height', '170')
    page.fill('#fq-age', '200')
    page.click('#pl-firstq-overlay button.btn-primary')
    check('나이' in page.inner_text('#pl-fq-err') and overlay_open(page, 'pl-firstq-overlay'), '나이 오류 안내가 없습니다')
    eq(writes(page), 0, '잘못된 값인 동안 서버 쓰기 횟수')
    page.fill('#fq-age', '39')
    page.click('#pl-firstq-overlay button.btn-primary')
    settle(page)
    s = server(page)['settings']
    eq((s.get('heightCm'), s.get('age')), (170, 39), '고친 값 저장')
    no_errors(page)


@test('첫 질문: 이미 기록이 있거나 이미 답한 사람에게는 묻지 않습니다')
def t_first_questions_not_asked(env):
    cases = [make_doc(make_records(5), [], settings={'consent': CONSENT}),                    # 기록이 있는 기존 사용자
             make_doc([], make_body(5), settings={'consent': CONSENT}),                       # 몸 기록만 있는 사용자
             make_doc([], [], settings={'consent': CONSENT, 'firstQ': True})]                 # 이미 답한 사용자
    for doc in cases:
        page = env.new_page(db={'logs/' + UID: doc})
        check(not overlay_open(page, 'pl-firstq-overlay'), '묻지 않아야 하는 사람에게 첫 질문이 떴습니다')
        no_errors(page)
        page.context.close()


@test('설정: 주로 하는 운동·몸 목표를 고르면 저장되고 다시 열어도 그대로이며, 이상한 값은 쓰이지 않습니다')
def t_settings_main_type_goal(env):
    page = env.new_page(db=standard_db(20))
    page.evaluate("plOpenSettings()")
    eq(page.evaluate("[...document.querySelectorAll('#s-main-type option')].map(o=>o.textContent)"), ['정하지 않음'] + page.evaluate("PL_TYPES"), '주로 하는 운동 목록')
    page.select_option('#s-main-type', '러닝')
    page.select_option('#s-body-goal', 'keep')
    page.evaluate("plSaveSettings()")
    settle(page)
    s = server(page)['settings']
    eq((s.get('mainType'), s.get('bodyGoal'), s.get('consent', {}).get('v')), ('러닝', 'keep', 1), '저장된 값(동의 기록은 그대로)')
    page.reload()
    wait_ready(page)
    page.evaluate("plOpenSettings()")
    eq((page.input_value('#s-main-type'), page.input_value('#s-body-goal')), ('러닝', 'keep'), '다시 연 설정')
    page.select_option('#s-main-type', '')
    page.select_option('#s-body-goal', '')
    page.evaluate("plSaveSettings()")
    settle(page)
    s = server(page)['settings']
    check(s.get('mainType') is None and s.get('bodyGoal') is None, f'정하지 않음으로 되돌렸는데 값이 남았습니다: {s}')
    page.evaluate("PL_SETTINGS.mainType = '이상한 운동'")
    eq(page.evaluate("plMainType()"), None, '목록에 없는 종류는 쓰이지 않아야 함')
    no_errors(page)


@test('계정 삭제: 취소 → 구글 본인 확인 → 서버 기록 비우기 → 로그인 정보 삭제 → 이 기기에 남은 것 지우기 → 로그인 화면')
def t_account_delete_ok(env):
    page = env.new_page(db=standard_db(20))
    page.evaluate("localStorage.setItem('pl-api-key','fake-api-key-for-test'); localStorage.setItem('pl-pending:test-uid','[]')")
    page.evaluate("plOpenSettings()")
    page.click('#pl-close-account-zone button')
    check('정말 계정을 삭제' in page.inner_text('#pl-close-account-zone'), '한 번 더 묻는 화면이 없습니다')
    page.get_by_role('button', name='취소', exact=True).click()
    check('정말' not in page.inner_text('#pl-close-account-zone'), '취소했는데 확인 화면이 남았습니다')
    eq(page.evaluate("window.__fake.log.authDeleted.length"), 0, '취소했을 때 삭제된 계정 수')
    page.click('#pl-close-account-zone button')
    page.get_by_role('button', name='삭제', exact=True).click()
    page.wait_for_selector('#login-screen:not(.hide)')
    log = page.evaluate("window.__fake.log")
    eq(log['authDeleted'], ['test-uid'], '삭제된 로그인 계정')
    check(log['reauth'] >= 1, '삭제 전에 본인 확인을 하지 않았습니다')
    doc = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    if env.rules['allowDelete']:
        check(doc is None, '삭제를 허용하는 규칙인데 문서가 남았습니다')
    else:
        check(doc is not None and doc['workoutsJson'] == '[]' and doc['bodyLogsJson'] == '[]' and 'settingsJson' not in doc, f'서버 기록이 비워지지 않았습니다: {doc}')
    eq(page.evaluate("localStorage.getItem('pl-api-key')"), None, '기기에 남은 API 키')
    eq(page.evaluate("localStorage.getItem('pl-pending:test-uid')"), None, '기기에 남은 저장 못 한 변경')
    eq(page.evaluate("PL_ALL.length + PL_BODYLOGS.length"), 0, '화면의 기록')
    check('계정과 모든 기록을 삭제' in toast_text(page), '완료 안내가 없습니다: ' + toast_text(page))
    page.errors = [e for e in page.errors if 'delete all failed' not in e]
    no_errors(page)


@test('계정 삭제: 본인 확인 창을 닫거나 다른 계정으로 확인하면 아무것도 지우지 않습니다')
def t_account_delete_reauth_cancel(env):
    for code, word in (('auth/popup-closed-by-user', '본인 확인'), ('auth/popup-blocked', '팝업'), ('auth/user-mismatch', '처음 로그인한')):
        page = env.new_page(db=standard_db(15))
        before = page.evaluate("window.__fake.getDoc('logs/test-uid')")
        page.evaluate("(c)=>{ window.__fake.reauthFail = c; }", code)
        page.evaluate("plOpenSettings(); plConfirmCloseAccount()")
        page.get_by_role('button', name='삭제', exact=True).click()
        page.wait_for_function("document.getElementById('pl-toast').textContent.includes('삭제하지 않았어요')")
        check(word in toast_text(page), f'{code}: 안내 문구가 이상합니다: {toast_text(page)}')
        eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before, f'{code}: 서버 문서')
        eq(page.evaluate("window.__fake.log.authDeleted.length"), 0, f'{code}: 삭제된 계정 수')
        eq(writes(page), 0, f'{code}: 서버 쓰기 횟수')
        check(page.is_visible('#pl-close-account-zone button'), f'{code}: 단추가 처음 모양으로 돌아오지 않았습니다')
        check(not page.is_visible('#login-screen'), f'{code}: 로그아웃됐습니다')
        page.errors = [e for e in page.errors if 'reauth failed' not in e]
        no_errors(page)
        page.context.close()


@test('계정 삭제: 로그인 정보 삭제가 최근 로그인 오류로 거절되면 본인 확인을 한 번 더 하고 다시 삭제합니다')
def t_account_delete_retry_recent_login(env):
    page = env.new_page(db=standard_db(10), require_recent=True)
    page.evaluate("window.__fake.failAuthDelete('auth/requires-recent-login', 1)")
    page.evaluate("plOpenSettings(); plConfirmCloseAccount()")
    page.get_by_role('button', name='삭제', exact=True).click()
    page.wait_for_selector('#login-screen:not(.hide)')
    log = page.evaluate("window.__fake.log")
    eq(log['authDeleted'], ['test-uid'], '삭제된 로그인 계정')
    eq(log['reauth'], 2, '본인 확인 횟수(처음 + 다시)')
    page.errors = [e for e in page.errors if 'account delete failed' not in e]
    no_errors(page)


@test('계정 삭제: 로그인 정보 삭제만 실패하면 기록은 이미 비웠다고 알리고, 다시 누르면 마칩니다')
def t_account_delete_auth_fail_then_retry(env):
    page = env.new_page(db=standard_db(10))
    page.evaluate("window.__fake.failAuthDelete('auth/network-request-failed', 1)")
    page.evaluate("plOpenSettings(); plConfirmCloseAccount()")
    page.get_by_role('button', name='삭제', exact=True).click()
    page.wait_for_function("document.getElementById('pl-toast').textContent.includes('로그인 정보 삭제는 마치지 못했어요')")
    eq(page.evaluate("window.__fake.log.authDeleted.length"), 0, '아직 삭제되지 않은 계정')
    eq(page.evaluate("PL_ALL.length"), 0, '화면의 기록(이미 지웠으니 비어야 함)')
    doc = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    check(doc is None or doc['workoutsJson'] == '[]', '서버 기록이 비워지지 않았습니다')
    check(not page.is_visible('#login-screen'), '아직 로그인된 상태여야 합니다')
    page.click('#pl-close-account-zone button')
    page.get_by_role('button', name='삭제', exact=True).click()
    page.wait_for_selector('#login-screen:not(.hide)')
    eq(page.evaluate("window.__fake.log.authDeleted"), ['test-uid'], '다시 눌러 삭제된 계정')
    page.errors = [e for e in page.errors if 'account delete failed' not in e]
    no_errors(page)


@test('계정 삭제: 서버 기록을 지우지 못하면 로그인 정보는 지우지 않고 알립니다')
def t_account_delete_wipe_fail(env):
    page = env.new_page(db=standard_db(10))
    before = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    page.evaluate("window.__fake.failNext('delete','unavailable',1); window.__fake.failNext('commit','unavailable',1)")
    page.evaluate("plOpenSettings(); plConfirmCloseAccount()")
    page.get_by_role('button', name='삭제', exact=True).click()
    page.wait_for_function("document.getElementById('pl-toast').textContent.includes('기록을 지우지 못했어요')")
    eq(page.evaluate("window.__fake.log.authDeleted.length"), 0, '삭제된 로그인 계정 수')
    eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before, '서버 문서')
    eq(page.evaluate("PL_ALL.length"), 10, '화면의 기록은 그대로')
    check(not page.is_visible('#login-screen'), '로그아웃됐습니다')
    page.errors = [e for e in page.errors if 'account wipe failed' not in e]
    no_errors(page)


def enter_demo(env, **kw):
    page = env.new_page(user=None, wait=False, **kw)
    page.wait_for_selector('#login-screen:not(.hide)')
    page.click('.login-demo')
    page.wait_for_function("PL_DEMO===true && PL_LOADED===true")
    return page


LS_KEYS = "Object.keys(localStorage).filter(k=>!k.startsWith('__fake')).sort()"


@test('둘러보기: 로그인 없이 예시 기록으로 네 화면이 보이고, 서버·이 기기 어디에도 쓰지 않습니다')
def t_demo_enter(env):
    page = env.new_page(user=None, wait=False)
    page.wait_for_selector('#login-screen:not(.hide)')
    keys_before = page.evaluate(LS_KEYS)
    page.click('.login-demo')
    page.wait_for_function("PL_DEMO===true && PL_LOADED===true")
    check(not page.is_visible('#login-screen'), '둘러보기를 눌렀는데 로그인 화면이 남았습니다')
    check(page.is_visible('#pl-demo-banner') and '저장되지 않아요' in page.inner_text('#pl-demo-banner'), '둘러보기 안내 띠가 없습니다')
    info = page.evaluate("({n:PL_ALL.length, body:PL_BODYLOGS.length, sample:PL_ALL.every(w=>w.sample===true), goal:PL_SETTINGS.bodyGoal})")
    check(info['n'] >= 25 and info['body'] >= 8 and info['sample'], f'예시 기록이 이상합니다: {info}')
    for tab in ('today', 'add', 'history', 'stats'):
        page.evaluate("(t)=>plGoTab(t)", tab)
        page.wait_for_timeout(60)
    txt = screen_text(page)
    check('undefined' not in txt and 'NaN' not in txt and 'null' not in txt, '화면에 undefined/NaN/null 이 보입니다')
    check(len(txt) > 300, '화면이 비어 있습니다')
    shot(page, 'demo-today-390')
    eq(writes(page), 0, '서버 쓰기 횟수')
    eq(page.evaluate("window.__fake.log.reads.length"), 0, '서버 읽기 횟수')
    eq(page.evaluate(LS_KEYS), keys_before, '이 기기 저장소의 키')
    no_errors(page)


@test('둘러보기: 저장하려는 모든 동작이 막히고 안내가 뜨며, AI 코칭은 바깥으로 요청하지 않습니다')
def t_demo_blocks_everything(env):
    page = enter_demo(env)
    page.evaluate("localStorage.setItem('pl-api-key','fake-api-key-for-test')")
    keys_before = page.evaluate(LS_KEYS)
    n = page.evaluate("PL_ALL.length")
    nb = page.evaluate("PL_BODYLOGS.length")
    page.evaluate("""async () => {
      const calls = [plQuickRecord, plUndoQuickRecord, plMarkRest, plUnmarkRest, plSaveWorkout, plSaveStrength, plSaveBodyLog, plSaveSettings,
        plDeleteAllData, plCloseAccount, plMigrateFromSettings, plSeedWeek, plDeleteSamples, plOpenImport, plOpenBodyImport, plGenerateAiCoaching,
        plUndoDeleteWorkout, plSavePartsEdit, plDeletePartsEdit, ()=>plDeleteWorkout(PL_ALL[0].id)];
      for(const f of calls){ try{ await f(); }catch(e){ window.__demoErr = String(e); } }
      return plCommit({t:'put', rec:{id:'w_x', date:'2026-12-10', type:'걷기', duration:10, zones:[0,0,0,0,0], memo:''}});
    }""")
    eq(page.evaluate("window.__demoErr || null"), None, '막은 동작이 오류를 냈습니다')
    eq(page.evaluate("plCommit({t:'del', id:PL_ALL[0].id})"), False, '둘러보기 중 plCommit 의 반환값')
    eq((page.evaluate("PL_ALL.length"), page.evaluate("PL_BODYLOGS.length"), page.evaluate("PL_PENDING.length")), (n, nb, 0), '기록 수·쌓인 변경')
    for oid in ('pl-settings-overlay', 'pl-import-overlay', 'pl-bimport-overlay', 'pl-consent-overlay', 'pl-firstq-overlay'):
        check(not overlay_open(page, oid), f'둘러보는 중에 {oid} 가 열렸습니다')
    check('저장하지 않아요' in toast_text(page), '막았다는 안내가 없습니다: ' + toast_text(page))
    eq(writes(page), 0, '서버 쓰기 횟수')
    eq(page.evaluate(LS_KEYS), keys_before, '이 기기 저장소의 키')
    no_errors(page)


@test('둘러보기: 로그인하고 시작하기를 누르면 예시 기록이 사라지고 로그인 화면으로 돌아가며, 로그인하면 내 기록만 보입니다')
def t_demo_exit_then_login(env):
    db = {'logs/' + UID: make_doc(make_records(12), [], settings={'dailyGoal': 30, 'consent': CONSENT, 'firstQ': True})}
    page = env.new_page(db=db, user=None, wait=False)
    page.wait_for_selector('#login-screen:not(.hide)')
    page.click('.login-demo')
    page.wait_for_function("PL_DEMO===true && PL_LOADED===true")
    page.click('#pl-demo-banner button')
    page.wait_for_selector('#login-screen:not(.hide)')
    eq(page.evaluate("({d:PL_DEMO, n:PL_ALL.length, b:PL_BODYLOGS.length, l:PL_LOADED})"), {'d': False, 'n': 0, 'b': 0, 'l': False}, '나온 뒤 상태')
    check(not page.is_visible('#pl-demo-banner'), '안내 띠가 남았습니다')
    page.click('.google-btn')
    wait_ready(page)
    st = state(page)
    eq(len(st['all']), 12, '로그인 뒤 기록 수')
    check(not any(w.get('sample') or str(w['id']).startswith('demo_') for w in st['all']), '예시 기록이 내 기록에 섞였습니다')
    check(not page.evaluate("PL_DEMO") and not page.is_visible('#pl-demo-banner'), '로그인했는데 둘러보기 상태가 남았습니다')
    no_errors(page)


@test('로그아웃: 동의·첫 질문 화면이 열린 채 로그아웃돼도 로그인 화면 위에 남지 않습니다')
def t_logout_closes_notice_overlays(env):
    page = env.new_page(db=new_user_db(), onboarding_seen=False)
    check(overlay_open(page, 'pl-consent-overlay'), '동의 화면이 떠야 합니다')
    page.evaluate("firebase.auth().signOut()")
    page.wait_for_selector('#login-screen:not(.hide)')
    for oid in ('pl-consent-overlay', 'pl-firstq-overlay', 'pl-onboarding-overlay'):
        check(not overlay_open(page, oid), f'로그아웃했는데 {oid} 가 남았습니다')
    check(page.evaluate("document.elementFromPoint(window.innerWidth/2, 120).closest('#login-screen') !== null"), '로그인 화면이 가려졌습니다')
    no_errors(page)


@test('둘러보기: 둘러보는 중에 로그인이 되면 둘러보기를 끝내고 내 기록을 보여 줍니다. 새로고침하면 로그인 화면입니다')
def t_demo_login_while_demo_and_reload(env):
    db = {'logs/' + UID: make_doc(make_records(9), [], settings={'dailyGoal': 30, 'consent': CONSENT, 'firstQ': True})}
    page = env.new_page(db=db, user=None, wait=False)
    page.wait_for_selector('#login-screen:not(.hide)')
    page.click('.login-demo')
    page.wait_for_function("PL_DEMO===true && PL_LOADED===true")
    page.evaluate("firebase.auth().signInWithPopup(new firebase.auth.GoogleAuthProvider())")
    page.wait_for_function("PL_DEMO===false && PL_LOADED===true && PL_ALL.length===9")
    check(not page.is_visible('#pl-demo-banner'), '로그인했는데 안내 띠가 남았습니다')
    page.evaluate("firebase.auth().signOut()")
    page.wait_for_selector('#login-screen:not(.hide)')
    page.click('.login-demo')
    page.wait_for_function("PL_DEMO===true")
    page.reload()
    page.wait_for_selector('#login-screen:not(.hide)')
    eq(page.evaluate("PL_DEMO"), False, '새로고침 뒤 둘러보기 상태')
    no_errors(page)


@test('로그인 화면: 동기화 코드 칸이 없고 "동의로 간주" 문구가 없으며, 둘러보기·처리방침 링크가 있습니다')
def t_login_screen_content(env):
    page = env.new_page(user=None, wait=False)
    page.wait_for_selector('#login-screen:not(.hide)')
    txt = page.inner_text('#login-screen')
    check('로그인 없이 둘러보기' in txt and '개인정보처리방침' in txt and 'Google' in txt, '로그인 화면 안내가 모자랍니다')
    check('간주' not in txt and '동기화 코드' not in txt, '예전 문구가 남았습니다: ' + txt)
    eq(page.evaluate("!!document.querySelector('#login-screen #pl-migrate-code')"), False, '로그인 화면의 코드 입력칸')
    eq(page.evaluate("!!document.querySelector('#pl-settings-overlay #pl-migrate-wrap #pl-migrate-code')"), True, '설정 화면의 코드 입력칸')
    href = page.get_attribute('#login-screen a[href*="privacy"]', 'href')
    check(href == './privacy.html', f'처리방침 링크가 이상합니다: {href}')
    no_errors(page)


@test('설정: 예전 동기화 코드 가져오기는 기록을 불러온 뒤에만 되고, 서버 규칙이 막으면 알리고 아무것도 바꾸지 않습니다')
def t_migrate_code_in_settings(env):
    page = env.new_page(db=standard_db(10))
    before = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    page.evaluate("plOpenSettings()")
    page.evaluate("plMigrateFromSettings()")                                          # 코드를 안 넣고 누름
    check('코드를 입력' in toast_text(page), '코드 없이 눌렀을 때 안내가 없습니다: ' + toast_text(page))
    page.evaluate("document.getElementById('pl-migrate-wrap').open = true")
    page.fill('#pl-migrate-code', 'OLDCODE1')
    page.evaluate("plMigrateFromSettings()")
    page.wait_for_function("document.getElementById('pl-toast').textContent.includes('가져오지 못했어요')")
    eq(page.input_value('#pl-migrate-code'), '', '누른 뒤 입력칸')
    eq(writes(page), 0, '서버 쓰기 횟수')
    eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before, '서버 문서')
    page.errors = [e for e in page.errors if 'migration failed' not in e]
    no_errors(page)


@test('화면: 불러오기에 실패한 상태에서는 예전 코드 가져오기가 열리지 않습니다')
def t_migrate_blocked_when_load_failed(env):
    page = env.new_page(db=standard_db(10))
    page.evaluate("window.__fake.failNext('get','unavailable',1)")
    page.evaluate("plLoad()")
    page.wait_for_function("PL_LOAD_FAILED===true")
    page.evaluate("document.getElementById('pl-migrate-code').value='OLDCODE1'")
    page.evaluate("plMigrateFromSettings()")
    check('아직 불러오지 못했어요' in toast_text(page), '불러오기 실패 중 안내가 없습니다: ' + toast_text(page))
    page.errors = [e for e in page.errors if 'load failed' not in e]
    no_errors(page)


@test('화면: 로그인·동의·첫 질문·둘러보기 띠가 폭 390·320, 어두운 화면, 큰 글자에서 넘치지 않고 누르는 곳이 44px 이상입니다')
def t_new_screens_layout(env):
    for vw, dark, big in ((390, False, None), (320, False, None), (390, True, None), (320, False, '26px'), (375, True, '23px')):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = env.new_page(user=None, wait=False, viewport=(vw, 780), dark=dark)
        page.wait_for_selector('#login-screen:not(.hide)')
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        audit(page, '#login-screen', f'로그인 화면 {label}')
        if vw == 320 and big:
            # 가장 큰 글자에서도 로그인 화면이 스크롤로 끝까지 닿아야 해요(아래 단추·링크가 잘리지 않음)
            r = page.evaluate("""()=>{const s=document.getElementById('login-screen');const l=s.querySelector('a.link-row');
              l.scrollIntoView();const b=l.getBoundingClientRect();return {ok:b.bottom<=window.innerHeight+1&&b.top>=0, sh:s.scrollHeight, ch:s.clientHeight}}""")
            check(r['ok'], f'큰 글자에서 로그인 화면 아래쪽 링크에 닿지 못합니다: {r}')
        shot(page, f'login-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.click('.login-demo')
        page.wait_for_function("PL_DEMO===true")
        audit(page, '#pl-demo-banner', f'둘러보기 띠 {label}')
        audit(page, '#scr-today', f'둘러보기 홈 {label}')
        page.context.close()
        page = env.new_page(db=new_user_db(), viewport=(vw, 780), dark=dark)
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        check(overlay_open(page, 'pl-consent-overlay'), '동의 화면이 안 떴습니다')
        audit(page, '#pl-consent-overlay', f'동의 화면 {label}')
        hs = page.evaluate("[...document.querySelectorAll('#pl-consent-overlay label.bi-check')].map(l=>Math.round(l.getBoundingClientRect().height))")
        check(hs and min(hs) >= 44, f'동의 체크 줄이 44px보다 낮습니다: {hs}')
        shot(page, f'consent-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        agree(page)
        check(overlay_open(page, 'pl-firstq-overlay'), '첫 질문이 안 떴습니다')
        audit(page, '#pl-firstq-overlay', f'첫 질문 {label}')
        page.click('#pl-fq-type .chip >> nth=0')
        shot(page, f'firstq-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.context.close()


@test('처리방침: 필요한 항목이 모두 있고 확인하지 못한 주장이 없으며, 동의 화면과 같은 말을 합니다')
def t_privacy_policy_content(env):
    t = (ROOT / 'privacy.html').read_text(encoding='utf-8')
    body = re.sub(r'<style.*?</style>', '', t, flags=re.S)
    body = re.sub(r'<[^>]+>', ' ', body)
    for w in ['2026년 12월 16일', '만 14세', '민감정보', '별도 화면', 'Anthropic', 'Google', 'GitHub', '국외', '계정 삭제', '모든 데이터 삭제', '이 기기',
              '체감 강도', 'API 키', '국번 없이 118', '1833-6972', '국번 없이 1301', '국번 없이 182',
              'github.com/ljcletter-byte/bakgong-log/issues', '보호책임자', '의료기기', '확인하지 못했습니다']:
        check(w in body, f'처리방침에 "{w}" 가 없습니다')
    check(not re.search(r'서울 리전(의|에|\s*서버)', body), '확인하지 못한 "서울 리전 저장" 주장이 남았습니다')
    for w in ['모든 정보를 암호화', '100% 안전', '절대']:
        check(w not in body, f'과장된 표현이 있습니다: {w}')
    # 동의 화면(앱)과 처리방침이 같은 사실을 말하는지: 둘 다 Anthropic·국외·최근 운동 10개를 언급
    app = (ROOT / 'index.html').read_text(encoding='utf-8')
    cs = re.search(r'id="pl-consent-overlay".*?id="pl-firstq-overlay"', app, re.S).group(0)
    for w in ['Anthropic', '국외', '10개', '계정 삭제', '만 14세']:
        check(w in cs and w in body, f'동의 화면과 처리방침이 "{w}" 를 함께 말하지 않습니다')


@test('처리방침: 폭 390·320, 밝게·어둡게, 큰 글자에서 가로로 넘치지 않고 글자가 12px 이상이며 링크가 열립니다')
def t_privacy_policy_layout(env):
    for vw, dark, big in ((390, False, None), (320, False, None), (390, True, None), (320, True, '26px')):
        page = env.new_page(wait=False, viewport=(vw, 780), dark=dark, url_suffix='privacy.html')
        page.wait_for_selector('h1')
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        r = page.evaluate("""()=>{const out={over:document.documentElement.scrollWidth>window.innerWidth+1,tiny:[],clip:[]};
          document.querySelectorAll('body *').forEach(el=>{const cs=getComputedStyle(el);if(cs.display==='none')return;
            const own=Array.from(el.childNodes).some(n=>n.nodeType===3&&n.textContent.trim());
            if(own){const fs=parseFloat(cs.fontSize);if(fs<11.9)out.tiny.push(el.textContent.trim().slice(0,16)+' '+fs);
              const b=el.getBoundingClientRect();if(b.right>window.innerWidth+1||b.left<-1)out.clip.push(el.textContent.trim().slice(0,16))}});
          const back=document.querySelector('a.back').getBoundingClientRect();out.backH=back.height;return out}""")
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본"}'
        check(not r['over'], f'{label}: 가로로 넘칩니다')
        check(not r['tiny'], f'{label}: 12px보다 작은 글자: {r["tiny"][:4]}')
        check(not r['clip'], f'{label}: 화면 밖 글자: {r["clip"][:4]}')
        check(r['backH'] >= 43.5, f'{label}: 돌아가기 링크가 44px보다 낮습니다: {r["backH"]}')
        shot(page, f'privacy-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.context.close()
    page = env.new_page(wait=False, url_suffix='privacy.html')
    page.wait_for_selector('h1')
    eq(page.get_attribute('a.back', 'href'), './index.html', '돌아가기 링크')
    no_errors(page)



# ══════════════════════════════════════════════════════════════════
# 3. 통계·디자인 개선(3차): 몸 목표 기준 색 · 운동 강도 '추정' · BMI/허리-신장비 출처 · 운동과 몸의 변화 그래프
# ══════════════════════════════════════════════════════════════════
def body_pair(prev, last, today=None):
    """바로 앞 기록과 마지막 기록 두 개. prev·last 는 (몸무게, 허리, 안정시 심박수)."""
    t = today or today_kst()
    out = []
    for i, (d, v) in enumerate(((t - datetime.timedelta(days=3), prev), (t, last))):
        out.append({'id': 'bp%d' % i, 'date': iso(d), 'weight': v[0], 'waist': v[1], 'restingHr': v[2]})
    return out


def body_deltas(page):
    return page.evaluate("""()=>{
      const q=(sel)=>{const e=document.querySelector(sel);return e?Array.from(e.querySelectorAll('.h-row-delta')).map(x=>({cls:x.className,
        say:(x.querySelector('.sr-only')||{}).textContent||'',vis:(x.querySelector('[aria-hidden]')||{}).textContent||''})):[]};
      return {w:q('#pl-body-wrap .body-cols > div:nth-child(1)'), c:q('#pl-body-wrap .body-cols > div:nth-child(2)'), h:q('#pl-body-wrap .body-sub')};
    }""")


@test('몸 기록 ▲▼: 기본은 회색이고, 설정한 몸무게 목표 쪽으로 움직였을 때만 초록이며 빨강은 쓰지 않습니다')
def t_delta_goal_colors(env):
    # (몸무게는 늘고 허리는 줄고 안정시 심박수는 내려간 경우)
    docs = {}
    for goal, w_cls, c_cls in ((None, 'neutral', 'neutral'), ('keep', 'neutral', 'neutral'), ('lose', 'neutral', 'good'), ('gain', 'good', 'neutral')):
        st = dict(DEFAULT_SETTINGS)
        if goal:
            st['bodyGoal'] = goal
        db = {'logs/' + UID: make_doc(make_records(20), body_pair((70.0, 80.0, 60), (70.4, 79.5, 58)), st)}
        page = env.new_page(db=db)
        d = body_deltas(page)
        eq(len(d['w']), 1, f'목표 {goal}: 몸무게 변화 표시 개수')
        eq(len(d['c']), 1, f'목표 {goal}: 허리 변화 표시 개수')
        eq(len(d['h']), 1, f'목표 {goal}: 안정시 심박수 변화 표시 개수')
        check(w_cls in d['w'][0]['cls'].split(), f'목표 {goal}: 몸무게 늘어남이 {w_cls}이어야 합니다: {d["w"][0]["cls"]}')
        check(c_cls in d['c'][0]['cls'].split(), f'목표 {goal}: 허리 줄어듦이 {c_cls}이어야 합니다: {d["c"][0]["cls"]}')
        check('neutral' in d['h'][0]['cls'].split(), f'목표 {goal}: 안정시 심박수 변화는 언제나 중립이어야 합니다')
        for k in ('w', 'c', 'h'):
            check('up' not in d[k][0]['cls'].split() and 'down' not in d[k][0]['cls'].split(), f'목표 {goal}: 빨강(up/down) 클래스가 남아 있습니다')
        # 화면 읽기: 기호 대신 말로
        check(d['w'][0]['say'].startswith('바로 앞 기록보다 0.4킬로그램 늘었어요'), '몸무게 읽기 문장: ' + d['w'][0]['say'])
        check(d['c'][0]['say'].startswith('바로 앞 기록보다 0.5센티미터 줄었어요'), '허리 읽기 문장: ' + d['c'][0]['say'])
        check('목표 방향이에요' in (d['w'][0]['say'] if w_cls == 'good' else d['c'][0]['say']) if 'good' in (w_cls, c_cls) else True, '목표 방향 안내가 읽혀야 합니다')
        check(d['h'][0]['say'].startswith('바로 앞 기록보다 2 bpm 줄었어요'), '심박수 읽기 문장: ' + d['h'][0]['say'])
        # 몸무게가 줄고 허리가 늘어난 반대 경우도 한 번 더(목표 lose: 몸무게 줄면 good, 허리 늘면 neutral)
        if goal == 'lose':
            page.evaluate("""()=>{ PL_BODYLOGS.length=0;
              PL_BODYLOGS.push({id:'x1',date:plToISO(plDaysAgo(3)),weight:70.4,waist:79.5,restingHr:58},{id:'x2',date:plToday(),weight:70.0,waist:80.0,restingHr:60});
              plRenderBodyCard(); }""")
            d2 = body_deltas(page)
            check('good' in d2['w'][0]['cls'].split(), '줄이기 목표에서 몸무게가 줄면 초록이어야 합니다')
            check('neutral' in d2['c'][0]['cls'].split(), '허리가 늘면 회색이어야 합니다')
        no_errors(page)
    # 오늘 화면의 '최근 3회 평균 심박' 변화도 중립(회색)이고 말로 읽힙니다
    page = env.new_page(db=standard_db(40))
    info = page.evaluate("""()=>Array.from(document.querySelectorAll('.trend-card-delta')).map(e=>({cls:e.className,html:e.innerHTML}))""")
    check(info, '트렌드 카드가 없습니다')
    for it in info:
        cl = it['cls'].split()
        check('up' not in cl and 'down' not in cl, '트렌드 카드 변화에 빨강/초록 판단 클래스가 남아 있습니다: ' + it['cls'])
    src = (ROOT / 'index.html').read_text(encoding='utf-8')
    check('h-row-delta.up' not in src and 'h-row-delta.down' not in src and 'trend-card-delta.up' not in src, 'CSS에 빨강/초록 판단 규칙이 남아 있습니다')


@test('운동 강도(추정): 심박수가 있으면 심박수로, 없으면 체감 강도로 짐작하고 근거와 "추정"을 알려 줍니다')
def t_intensity_estimate(env):
    page = env.new_page(db=standard_db(10))          # 나이 38 → 추정 최대심박수 182
    info = lambda w: page.evaluate("(w)=>plIntensityInfo(w)", w)
    for hr, key in ((100, 'low'), (116, 'low'), (117, 'mid'), (140, 'mid'), (141, 'high'), (170, 'high')):
        r = info({'avgHr': hr})
        eq((r['key'], r['src']), (key, 'hr'), f'평균 심박수 {hr}')
    for rpe, key in ((1, 'low'), (4, 'low'), (5, 'mid'), (6, 'mid'), (7, 'high'), (10, 'high')):
        r = info({'rpe': rpe})
        eq((r['key'], r['src'], r['rpe']), (key, 'rpe', rpe), f'체감 강도 {rpe}')
    eq(info({'rpe': 6})['label'], '강도 보통', '라벨')
    eq(info({'rpe': 9, 'avgHr': 100})['key'], 'low', '둘 다 있으면 심박수가 우선입니다')
    eq(info({'rpe': 9, 'avgHr': 100})['src'], 'hr', '심박수 우선')
    for w in ({}, {'rpe': None}, {'rpe': 0}, {'avgHr': 0}, {'avgHr': None, 'rpe': None}):
        eq(info(w)['key'], 'none', f'정보가 없으면 짐작하지 않습니다 {w}')
        eq(info(w)['label'], '', '라벨 없음')
    eq(page.evaluate("plIntensityInfo(null).key"), 'none', 'null')
    # 나이가 없으면 심박수로는 계산하지 않고, 체감 강도가 있으면 그것으로
    page.evaluate("PL_SETTINGS.age=null")
    eq(info({'avgHr': 150})['key'], 'none', '나이 없음 + 심박수만')
    r = info({'avgHr': 150, 'rpe': 7})
    eq((r['key'], r['src']), ('high', 'rpe'), '나이 없음 + 체감 강도')
    # 안내 글
    page.evaluate("PL_SETTINGS.age=38")
    h = page.evaluate("plIntensityHintHTML({avgHr:125})")
    check('추정' in h and '220' in h and '182' in h and '69%' in h and '보통' in h, '심박수 기준 안내: ' + h)
    h = page.evaluate("plIntensityHintHTML({rpe:6})")
    check('추정' in h and '체감 강도 6점' in h and '보통' in h, '체감 강도 기준 안내: ' + h)
    eq(page.evaluate("plIntensityHintHTML({})"), '', '정보 없음은 안내 없음')
    page.evaluate("PL_SETTINGS.age=null")
    check('나이를 입력' in page.evaluate("plIntensityHintHTML({avgHr:120})"), '나이 없을 때 안내')
    no_errors(page)

    # 지난 기록 화면: 체감 강도만 있는 기록도 색·글자·읽기 문장이 생기고, 월 요약 범례에 '추정'이 보입니다
    recs = make_records(20)
    only_rpe = [r for r in recs if r['type'] == '훌라후프' and r.get('quick')][:3]
    for r, v in zip(only_rpe, (3, 6, 8)):
        r['rpe'] = v
    page = env.new_page(db={'logs/' + UID: make_doc(recs, make_body(20))})
    page.evaluate("plGoTab('history')")
    for r, key in zip(only_rpe, ('low', 'mid', 'high')):
        row = page.evaluate("""(id)=>{ const el=Array.from(document.querySelectorAll('.h-row')).find(e=>(e.getAttribute('onclick')||'').includes(id));
          return el ? {aria:el.getAttribute('aria-label'), tag:(el.querySelector('.h-row-tag[class*="int-"]')||{}).className||'',
                       bar:(el.querySelector('.h-row-bar span')||{style:{}}).style.background} : null }""", r['id'])
        check(row, f'기록 줄을 찾지 못했습니다 {r["id"]}')
        check('int-' + key in row['tag'], f'체감 강도 {r["rpe"]} → int-{key} 태그가 있어야 합니다: {row["tag"]}')
        check('체감 강도 기준 추정' in row['aria'], '읽기 문장에 근거가 있어야 합니다: ' + row['aria'])
        check('--int-' + key in row['bar'], f'막대 색이 int-{key} 이어야 합니다: {row["bar"]}')
    leg = page.evaluate("Array.from(document.querySelectorAll('.int-legend b')).map(e=>e.textContent)")
    check(leg and all(t == '강도(추정)' for t in leg), f'월 요약 범례 제목: {leg}')
    # 기록 상세: 안내 글
    page.evaluate("(id)=>plOpenDetail(id)", only_rpe[1]['id'])
    check('체감 강도 6점' in page.inner_text('#pl-int-hint'), '상세 화면 안내 글')
    no_errors(page)
    src = (ROOT / 'index.html').read_text(encoding='utf-8')
    check('정확히 잰 값이 아니라 참고용이에요' in src, '설정 안내 글에 "추정/참고용" 설명이 있어야 합니다')


@test('BMI·허리-신장비: 구간을 출처 있는 기준(대한비만학회·NICE)으로 나누고 근거와 주의 문구를 함께 보여 줍니다')
def t_bmi_whtr_labels(env):
    page = env.new_page(db=standard_db(10))
    bmi = lambda v: page.evaluate("(v)=>plBmiInfo(v)", v)
    for v, txt in ((18.4, '저체중'), (18.5, '정상'), (22.9, '정상'), (23.0, '과체중'), (24.9, '과체중'), (25.0, '비만'), (31.0, '비만')):
        eq(bmi(v)['txt'], txt, f'BMI {v}')
    eq(bmi(24.0)['say'], '과체중(비만 전단계) 구간', '과체중 읽기 문장')
    eq(bmi(0), None, 'BMI 0')
    wh = lambda v: page.evaluate("(v)=>plWhtrInfo(v)", v)
    eq(wh(0.39), None, '0.39')
    eq(wh(0.49), None, '0.49')
    eq((wh(0.5)['txt'], wh(0.5)['cls']), ('주의', 'warn'), '0.50')
    eq(wh(0.59)['txt'], '주의', '0.59')
    eq((wh(0.6)['txt'], wh(0.6)['cls']), ('더 주의', 'high'), '0.60')
    check('0.5 미만' in page.evaluate("plWhtrNote(0.46)") and '절반' in page.evaluate("plWhtrNote(0.46)"), '0.5 미만 문장')
    check('0.6 이상' in page.evaluate("plWhtrNote(0.62)"), '0.6 이상 문장')
    # 오늘 화면 카드: 키 172, 몸무게 72.0 → BMI 24.3 / 허리 90 → 0.52
    st = dict(DEFAULT_SETTINGS)
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(10), [{'id': 'q1', 'date': iso(today_kst()), 'weight': 72.0, 'waist': 90.0}], st)})
    txt = page.inner_text('#pl-body-wrap')
    check('BMI 24.3' in txt and '과체중' in txt, '카드의 BMI 문구: ' + txt)
    check('허리-신장비 0.52' in txt and '주의' in txt and '위험참고' not in txt, '카드의 허리-신장비 문구: ' + txt)
    # 몸 기록 화면: 입력하면 바로 구간이 보이고, 출처 안내가 있습니다
    page.evaluate("plOpenBodyLog()")
    page.fill('#b-weight', '80')
    page.fill('#b-waist', '104')
    check('비만 구간' in page.inner_text('#b-bmi-display'), page.inner_text('#b-bmi-display'))
    check('더 주의' in page.inner_text('#b-whtr-display') or '0.6 이상' in page.inner_text('#b-whtr-display'), page.inner_text('#b-whtr-display'))
    note = page.inner_text('#b-ref-note')
    for w in ('대한비만학회', 'NICE', '진단이 아니에요', '근육'):
        check(w in note, f'기준 안내에 "{w}" 가 있어야 합니다: {note}')
    # 예전의 근거 없는 말이 남아 있지 않아야 합니다
    src = (ROOT / 'index.html').read_text(encoding='utf-8')
    for bad in ('위험참고', '주의참고', '복부비만 위험', '정상 범위\''):
        check(bad not in src, f'근거 없는 표현이 남아 있습니다: {bad}')
    no_errors(page)


@test('코치: 몸무게 목표에 비춰 7일 평균으로 한 줄 말하고, 반대 방향이어도 탓하지 않습니다')
def t_goal_note(env):
    t = today_kst()
    def body(sign, flat=False):
        return [{'id': 'g%d' % i, 'date': iso(t - datetime.timedelta(days=i)), 'weight': round(70.0 + (0 if flat else sign * i * 0.05), 2)} for i in range(0, 45)]
    cases = [
        ('lose', body(+1), '목표(몸무게 줄이기) 쪽으로 가고 있어요'),     # 오래된 날일수록 무거움 → 줄어드는 중
        ('lose', body(-1), '며칠 값보다 몇 주의 흐름'),                  # 늘어나는 중: 탓하지 않고 흐름을 보라고만
        ('gain', body(-1), '목표(몸무게 늘리기) 쪽으로 가고 있어요'),
        ('keep', body(0, flat=True), '비슷해요'),
        ('keep', body(+1), None),                                         # 유지 목표인데 크게 변함 → 아무 말 없음
        (None, body(+1), None),                                           # 목표 없음 → 아무 말 없음
    ]
    for goal, rows, want in cases:
        st = dict(DEFAULT_SETTINGS)
        if goal:
            st['bodyGoal'] = goal
        page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), rows, st)})
        page.evaluate("plGoTab('stats')")
        txt = page.inner_text('#pl-coach-feedback')
        if want is None:
            check('🎯' not in txt, f'{goal}: 목표 문장이 나오면 안 됩니다: {txt}')
        else:
            check('🎯' in txt and want in txt, f'{goal}: "{want}" 가 있어야 합니다: {txt}')
            check('나쁘' not in txt and '실패' not in txt and '위험' not in txt, f'{goal}: 탓하는 말이 있으면 안 됩니다')
        no_errors(page)
    # 하루 값이 아니라 7일 평균을 씁니다: 어제 하루만 크게 튄 값은 목표 문장을 뒤집지 못합니다
    rows = body(+1)
    rows[1]['weight'] = 74.0
    st = dict(DEFAULT_SETTINGS); st['bodyGoal'] = 'lose'
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), rows, st)})
    page.evaluate("plGoTab('stats')")
    txt = page.inner_text('#pl-coach-feedback')
    check('🎯' in txt and '쪽으로 가고 있어요' in txt, '하루 튄 값에 흔들리지 않아야 합니다: ' + txt)


def link_chart_info(page):
    return page.evaluate("""()=>{ const w=document.getElementById('pl-body-exercise-chart');
      return { html:w.innerHTML, text:w.innerText, charts:Array.from(w.querySelectorAll('.ch')).map(c=>c.getAttribute('aria-label')),
               xs:Array.from(w.querySelectorAll('.ch-xs span')).length, title:(w.querySelector('.sec-label')||{}).textContent||'' } }""")


@test('운동과 몸의 변화: 같은 12주를 위아래 두 그래프로 보여 주고, 기록이 모자라면 칸 전체를 숨깁니다')
def t_linked_chart(env):
    page = env.new_page(db=standard_db(80))
    page.evaluate("plGoTab('stats')")
    r = link_chart_info(page)
    eq(r['title'], '운동과 몸의 변화', '제목')
    eq(len(r['charts']), 2, '그래프 개수')
    check('주간 운동 시간' in r['charts'][0] and '분' in r['charts'][0], r['charts'][0][:80])
    check('주간 평균 몸무게' in r['charts'][1] and '킬로그램' in r['charts'][1] and '세로 범위' in r['charts'][1], r['charts'][1][:120])
    check(r['xs'] == 12, '아래 그래프에만 날짜 12칸')
    check('단정할 수는 없어요' in r['text'], '인과 단정 금지 문구')
    # 한 단위씩: 위는 막대(분), 아래는 선(kg) — 두 그래프 모두 같은 칸 수
    eq(page.evaluate("document.querySelectorAll('#pl-body-exercise-chart .ch svg rect').length>0"), True, '막대')
    eq(page.evaluate("document.querySelectorAll('#pl-body-exercise-chart .ch svg polyline').length"), 1, '몸무게 선 하나')
    no_errors(page)
    # 몸무게 기록이 있는 주가 3주 미만 → 숨김
    t = today_kst()
    few = [{'id': 'f%d' % i, 'date': iso(t - datetime.timedelta(days=i)), 'weight': 70.0 + i * 0.1} for i in range(0, 10)]
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(80), few)})
    page.evaluate("plGoTab('stats')")
    eq(link_chart_info(page)['html'], '', '몸무게 기록이 2주뿐이면 숨김')
    # 몸무게 기록이 아예 없음 → 숨김, 오류 없음
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(80), [])})
    page.evaluate("plGoTab('stats')")
    eq(link_chart_info(page)['html'], '', '몸 기록 없음')
    no_errors(page)
    # 운동한 주가 2주 미만 → 숨김
    one_week = [r for r in make_records(80) if r['date'] >= iso(t - datetime.timedelta(days=5)) and r['type'] != '근력']
    page = env.new_page(db={'logs/' + UID: make_doc(one_week, make_body(80))})
    page.evaluate("plGoTab('stats')")
    eq(link_chart_info(page)['html'], '', '운동한 주가 1주뿐이면 숨김')
    # 지난 달을 보는 중에도, 7일/이번 달 전환에도 같은 모양(12주는 오늘 기준)
    page = env.new_page(db=standard_db(80))
    page.evaluate("plGoTab('stats'); plSetPeriod('month')")
    check(link_chart_info(page)['html'] != '', '이번 달 보기에서도 보여야 합니다')
    page.evaluate("plStatsMonthShift(-1)")
    check(link_chart_info(page)['html'] != '', '지난 달 보기에서도 보여야 합니다(오늘 기준 12주)')
    no_errors(page)


@test('분석 화면: 폭 390·320, 어두운 화면, 큰 글자에서 새 칸(운동과 몸의 변화·목표 문장)이 넘치거나 겹치지 않습니다')
def t_stats_layout_3(env):
    st = dict(DEFAULT_SETTINGS); st['bodyGoal'] = 'lose'
    t = today_kst()
    body = [{'id': 'l%d' % i, 'date': iso(t - datetime.timedelta(days=i)), 'weight': round(70.0 + i * 0.05, 2), 'waist': 80.0 + (i % 5) * 0.1 if i % 4 == 0 else None} for i in range(0, 80)]
    db = {'logs/' + UID: make_doc(make_records(80), body, st)}
    for vw, dark, big in ((390, False, None), (320, False, None), (390, True, None), (320, True, '26px'), (375, False, '23px')):
        page = env.new_page(db=db, viewport=(vw, 900), dark=dark)
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        page.evaluate("plGoTab('stats')")
        page.wait_for_timeout(120)
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        audit(page, '#scr-stats', label)
        shot(page, f'stats3-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.evaluate("plGoTab('today')")
        audit(page, '#scr-today', label + ' 오늘')
        no_errors(page, label)
        page.context.close()


# ════════════════════════════════════════════════════════════════════════════
# 4. 통계·디자인 개선(4차): 그래프 짚어 보기 · 몸 변화 보는 기간 · 그 전 7일 한 줄
# ════════════════════════════════════════════════════════════════════════════
def ko_date(d, wd=False):
    """앱의 plDateKo 와 같은 모양: 올해가 아니면 연도가 앞에 붙어요."""
    s_ = (f'{d.year}년 ' if d.year != today_kst().year else '') + f'{d.month}월 {d.day}일'
    return s_ + (f' ({"월화수목금토일"[d.weekday()]})' if wd else '')


def daily_body(days=60, step=0.1, waist_every=7):
    t = today_kst()
    return [{'id': 'p%d' % i, 'date': iso(t - datetime.timedelta(days=i)), 'weight': round(70.0 + i * step, 2),
             'restingHr': 60 + (i % 3), 'waist': round(80.0 + i * 0.02, 1) if i % waist_every == 0 else None} for i in range(days)]


def chart_rect(page, cid):
    page.evaluate("(id)=>document.querySelector('.ch-plot[data-ch=\"'+id+'\"]').scrollIntoView({block:'center'})", cid)
    page.wait_for_timeout(60)
    return page.evaluate("""(id)=>{ const r=document.querySelector('.ch-plot[data-ch="'+id+'"]').getBoundingClientRect(); return {x:r.left,y:r.top,w:r.width,h:r.height} }""", cid)


def hover_chart(page, cid, f):
    r = chart_rect(page, cid)
    page.mouse.move(r['x'] + r['w'] * f, r['y'] + r['h'] * 0.5)
    page.wait_for_timeout(40)


def read_state(page, cid):
    return page.evaluate("""(id)=>{ const rd=document.querySelector('.ch-read[data-ch="'+id+'"]'); const sel=document.querySelector('.ch-plot[data-ch="'+id+'"] .ch-sel');
      const ln=sel.querySelector('line');
      return { text:rd.innerText, on:rd.classList.contains('on'), idx:rd.getAttribute('data-idx'), vis:sel.getAttribute('visibility'),
               x:parseFloat(ln.getAttribute('x1')), dots:Array.from(sel.querySelectorAll('circle')).map(c=>c.getAttribute('visibility')) } }""", cid)


def fire(page, cid, typ, f, fy=0.5, pointer='touch', pid=7):
    """손가락(터치) 이벤트를 흉내 내요. f·fy 는 그래프 영역 안의 가로·세로 비율."""
    r = page.evaluate("""(id)=>{ const r=document.querySelector('.ch-plot[data-ch="'+id+'"]').getBoundingClientRect(); return {x:r.left,y:r.top,w:r.width,h:r.height} }""", cid)
    page.evaluate("""([id,typ,x,y,pt,pid])=>{ const el=document.querySelector('.ch-plot[data-ch="'+id+'"] .ch-hit');
      el.dispatchEvent(new PointerEvent(typ,{bubbles:true,cancelable:true,pointerId:pid,pointerType:pt,clientX:x,clientY:y,button:0,buttons:typ==='pointerup'?0:1,isPrimary:true})); }""",
                  [cid, typ, r['x'] + r['w'] * f, r['y'] + r['h'] * fy, pointer, pid])


HINT = '눌러서 값 보기'


@test('그래프 짚어 보기: 마우스를 올리거나 손가락으로 누르면 그날 값이 나오고, 옮기면 따라가며, 벗어나면 안내로 돌아갑니다')
def t_chart_tap_read(env):
    t = today_kst()
    recs = make_records(80)
    for i in range(3):                                # 활동 칼로리 그래프는 최근 7번 중 2번 이상 값이 있어야 그려져요
        r = blank('w_kc%d' % i, iso(t - datetime.timedelta(days=i)), '훌라후프', 30)
        r['kcalActive'] = 180 + i
        r['avgHr'] = 120 + i
        recs.append(r)
    db = {'logs/' + UID: make_doc(recs, daily_body(60))}
    page = env.new_page(db=db)
    page.evaluate("plGoTab('stats')")
    page.evaluate("document.getElementById('pl-more-stats').open = true")
    # 모든 그래프에 짚는 영역과 안내 줄이 있고, 화면 읽기에서는 빠지며(aria-hidden), 새로 포커스를 받는 곳이 생기지 않습니다
    info = page.evaluate("""()=>({
      ids:Array.from(document.querySelectorAll('.ch-plot[data-ch]')).map(e=>e.getAttribute('data-ch')),
      hits:document.querySelectorAll('.ch-hit').length, reads:document.querySelectorAll('.ch-read').length,
      readsHidden:document.querySelectorAll('.ch-read[aria-hidden="true"]').length,
      hitsFocusable:document.querySelectorAll('.ch-hit[tabindex],.ch-hit[role],.ch-hit[href]').length,
      hint:Array.from(document.querySelectorAll('.ch-read')).map(e=>e.textContent),
      ta:getComputedStyle(document.querySelector('.ch-hit')).touchAction,
      inImg:Array.from(document.querySelectorAll('.ch-hit')).every(e=>!!e.closest('.ch[role="img"]')),
      labels:Array.from(document.querySelectorAll('.ch[role="img"]')).filter(e=>!e.getAttribute('aria-label')).length })""")
    check(set(['wt', 'wa', 'rhr', 'lnm', 'lnw', 'hr', 'kc', 'ovt', 'ovr']) <= set(info['ids']), f'짚을 수 있는 그래프 목록: {info["ids"]}')
    eq(info['hits'], info['reads'], '짚는 영역 수 = 안내 줄 수')
    eq(info['readsHidden'], info['reads'], '안내 줄은 화면 읽기에서 빠져야 합니다')
    eq(info['hitsFocusable'], 0, '짚는 영역에 포커스·역할이 붙으면 안 됩니다')
    check(all(h == HINT for h in info['hint']), f'처음에는 안내 문구만: {info["hint"]}')
    eq(info['ta'], 'pan-y', '세로 스크롤은 화면이 하도록')
    check(info['inImg'] and info['labels'] == 0, '그래프는 role=img + 설명을 그대로 가져야 합니다')

    # 몸무게(60일, 매일 잼, 하루 0.1kg씩 늘어남 → 오늘 70.0, i일 전 70.0+0.1i). 그래프 가로 25% 자리 → 59일 중 13번째 날(46일 전)
    hover_chart(page, 'wt', 0.25)
    st = read_state(page, 'wt')
    want = f'{ko_date(t - datetime.timedelta(days=46), True)} · 74.6kg · 7일 평균 74.9kg'
    eq(st['text'], want, '몸무게 읽기 글')
    check(st['on'] and st['vis'] == 'visible' and st['dots'] == ['visible', 'visible'], f'선택 표시(세로 선·점 둘): {st}')
    xs = page.evaluate("PL_CH_DATA.wt.px")
    check(abs(st['x'] - xs[int(st['idx'])]) < 0.01 and 12 <= st['x'] <= 288, f'세로 선 위치가 그 날짜 자리여야 합니다: {st["x"]}')
    # 옆으로 옮기면 따라가고(날짜가 바뀜), 끝까지 가도 마지막 날(오늘)에서 멈춥니다
    hover_chart(page, 'wt', 0.75)
    st2 = read_state(page, 'wt')
    check(st2['text'] != st['text'] and int(st2['idx']) > int(st['idx']), f'오른쪽으로 가면 더 최근 날짜: {st2["text"]}')
    hover_chart(page, 'wt', 0.995)
    check(read_state(page, 'wt')['text'].startswith(ko_date(t, True)), '오른쪽 끝은 오늘: ' + read_state(page, 'wt')['text'])
    hover_chart(page, 'wt', 0.005)
    check(read_state(page, 'wt')['text'].startswith(ko_date(t - datetime.timedelta(days=59), True)), '왼쪽 끝은 첫 기록: ' + read_state(page, 'wt')['text'])
    # 허리둘레(일주일에 한 번, 7일 평균 없음): 가운데 → 28일 전
    hover_chart(page, 'wa', 0.5)
    eq(read_state(page, 'wa')['text'], f'{ko_date(t - datetime.timedelta(days=28), True)} · 80.6cm', '허리둘레 읽기 글')
    check(read_state(page, 'wt')['text'] == HINT and not read_state(page, 'wt')['on'] and read_state(page, 'wt')['vis'] == 'hidden',
          '다른 그래프를 짚으면 먼저 짚던 그래프의 값은 지워져야 합니다')
    # 안정시 심박수
    hover_chart(page, 'rhr', 0.5)
    check('bpm' in read_state(page, 'rhr')['text'] and '7일 평균' in read_state(page, 'rhr')['text'], read_state(page, 'rhr')['text'])
    # 마우스가 그래프를 벗어나면 안내로 돌아갑니다
    page.mouse.move(2, 2)
    page.wait_for_timeout(40)
    st = read_state(page, 'rhr')
    check(st['text'] == HINT and not st['on'] and st['vis'] == 'hidden', f'벗어나면 지워져야 합니다: {st}')

    # 같은 묶음(운동과 몸의 변화, 최근 8주)은 같은 주가 함께 선택되고, 각자 자기 값을 말합니다
    hover_chart(page, 'lnm', 0.52)
    a, b = read_state(page, 'lnm'), read_state(page, 'lnw')
    eq(a['idx'], b['idx'], '같은 주')
    check('운동' in a['text'] and '시작한 주' in a['text'], a['text'])
    check('몸무게' in b['text'] and '시작한 주' in b['text'], b['text'])
    check(a['vis'] == 'visible' and b['vis'] == 'visible', '두 그래프 모두 선택 표시')
    hover_chart(page, 'ovt', 0.1)
    a, b = read_state(page, 'ovt'), read_state(page, 'ovr')
    eq(a['idx'], b['idx'], '최근 8주 두 그래프도 같은 주')
    check(read_state(page, 'lnm')['text'] == HINT, '다른 묶음을 짚으면 앞 묶음은 지워져야 합니다')
    # 최근 7번의 심박수·칼로리: 날짜 + 종류 + 값
    hover_chart(page, 'hr', 0.5)
    check('평균' in read_state(page, 'hr')['text'] and 'bpm' in read_state(page, 'hr')['text'], read_state(page, 'hr')['text'])
    hover_chart(page, 'kc', 0.5)
    check('kcal' in read_state(page, 'kc')['text'], read_state(page, 'kc')['text'])
    no_errors(page)

    # 손가락: 톡 누르면 값이 나오고 손가락을 떼도 남아 있으며, 다른 곳을 누르면 지워집니다
    page.mouse.move(2, 2)
    chart_rect(page, 'wt')
    fire(page, 'wt', 'pointerdown', 0.25)
    eq(read_state(page, 'wt')['text'], HINT, '누르는 순간에는 아직 안 보여요(세로 스크롤일 수 있어서). 떼면 보여요')
    fire(page, 'wt', 'pointerup', 0.25)
    eq(read_state(page, 'wt')['text'], want, '톡 누르면 그 날짜 값')
    page.evaluate("document.querySelector('#scr-stats h1').dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerType:'touch',pointerId:8}))")
    eq(read_state(page, 'wt')['text'], HINT, '다른 곳을 누르면 지워져야 합니다')
    # 가로로 밀기: 미는 동안 따라가고, 뗀 뒤에도 마지막 자리 값이 남습니다
    fire(page, 'wt', 'pointerdown', 0.2, 0.5, pid=9)
    fire(page, 'wt', 'pointermove', 0.4, 0.52, pid=9)
    mid = read_state(page, 'wt')
    check(mid['on'], '가로로 밀면 값이 나와야 합니다')
    fire(page, 'wt', 'pointermove', 0.8, 0.52, pid=9)
    end = read_state(page, 'wt')
    check(int(end['idx']) > int(mid['idx']), '더 밀면 더 최근 날짜')
    fire(page, 'wt', 'pointerup', 0.8, 0.52, pid=9)
    eq(read_state(page, 'wt')['text'], end['text'], '손가락을 떼도 값은 남아 있어야 합니다')
    # 세로로 밀면(화면 스크롤) 값이 나오지 않고, 브라우저가 스크롤로 넘겨 pointercancel 이 오면 지워집니다
    fire(page, 'wa', 'pointerdown', 0.5, 0.2, pid=10)
    fire(page, 'wa', 'pointermove', 0.5, 0.9, pid=10)
    eq(read_state(page, 'wa')['text'], HINT, '세로로 밀 때는 값을 보여 주지 않아요')
    page.evaluate("document.dispatchEvent(new PointerEvent('pointercancel',{bubbles:true,pointerType:'touch',pointerId:10}))")
    check(read_state(page, 'wt')['text'] == HINT, 'pointercancel 이면 지워져야 합니다')
    no_errors(page)


@test('그래프 짚어 보기: 값이 없는 칸(몸무게 기록 없는 주 등)은 "기록 없음"으로 말하고, 오류가 나지 않습니다')
def t_chart_read_gaps(env):
    t = today_kst()
    # 몸무게는 최근 3주 안에만 있고(그 전 주들은 기록 없음), 운동은 많음
    body = [{'id': 'g%d' % i, 'date': iso(t - datetime.timedelta(days=i)), 'weight': round(70.0 + i * 0.1, 2)} for i in range(0, 20)]
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(90), body)})
    page.evaluate("plGoTab('stats')")
    r = chart_rect(page, 'lnw')
    page.mouse.move(r['x'] + r['w'] * 0.05, r['y'] + r['h'] * 0.5)
    page.wait_for_timeout(40)
    a, b = read_state(page, 'lnm'), read_state(page, 'lnw')
    check('운동' in a['text'], a['text'])
    check('몸무게 기록 없음' in b['text'], b['text'])
    check(b['dots'] == ['hidden'], f'값이 없는 칸에는 점을 찍지 않아요: {b["dots"]}')
    page.mouse.move(r['x'] + r['w'] * 0.97, r['y'] + r['h'] * 0.5)
    page.wait_for_timeout(40)
    check('평균 몸무게' in read_state(page, 'lnw')['text'], read_state(page, 'lnw')['text'])
    no_errors(page)


@test('몸 변화 기간: 30일·90일·1년·전체를 고르면 세 그래프가 함께 바뀌고, 이 기기에만 저장되어 다시 열어도 그대로입니다')
def t_body_range(env):
    t = today_kst()
    db = {'logs/' + UID: make_doc(make_records(60), daily_body(200, 0.05, 7))}
    page = env.new_page(db=db)
    page.evaluate("plGoTab('stats')")
    def st():
        return page.evaluate("""()=>({ bar:!document.getElementById('pl-body-range').hidden,
          pressed:Array.from(document.querySelectorAll('#pl-body-range button')).filter(b=>b.getAttribute('aria-pressed')==='true').map(b=>b.dataset.range),
          sel:Array.from(document.querySelectorAll('#pl-body-range button.sel')).map(b=>b.dataset.range),
          n:['wt','wa','rhr'].map(k=>PL_CH_DATA[k]?PL_CH_DATA[k].px.length:0),
          aria:['pl-weight-trend-chart','pl-waist-trend-chart','pl-rhr-trend-chart'].map(i=>(document.querySelector('#'+i+' .ch')||{getAttribute:()=>''}).getAttribute('aria-label')),
          dates:Array.from(document.querySelectorAll('#pl-weight-trend-chart .chart-dates span')).map(e=>e.textContent),
          ls:localStorage.getItem('pl-body-range'), top:document.getElementById('pl-stats-body-title').innerText }) """)
    s0 = st()
    check(s0['bar'] and s0['pressed'] == ['90'] and s0['sel'] == ['90'], f'처음에는 90일이 눌려 있어야 합니다: {s0}')
    eq(s0['top'], '몸 변화', '제목')
    eq(s0['n'][0], 90, '몸무게 점 개수(90일, 매일 잼)')
    check(all('최근 90일' in a for a in s0['aria']), '읽기 설명에 기간이 있어야 합니다: ' + str(s0['aria']))
    eq(s0['dates'], [ko_date(t - datetime.timedelta(days=89)), ko_date(t)], '아래 처음·끝 날짜(끝은 오늘)')
    eq(s0['ls'], None, '아직 고르지 않았으면 저장도 없습니다')
    chips = {'30': 30, '90': 90, '365': 200, 'all': 200}
    for r_, n_ in chips.items():
        page.click(f'#pl-body-range button[data-range="{r_}"]')
        s1 = st()
        check(s1['pressed'] == [r_] and s1['sel'] == [r_], f'{r_}: 눌린 단추: {s1["pressed"]}')
        eq(s1['n'][0], n_, f'{r_}: 몸무게 점 개수')
        eq(s1['ls'], r_, f'{r_}: 저장된 값')
        name = {'30': '최근 30일', '90': '최근 90일', '365': '최근 1년', 'all': '전체 기간'}[r_]
        check(all(name in a for a in s1['aria']), f'{r_}: 세 그래프 모두 같은 기간이어야 합니다: {s1["aria"]}')
        if r_ == '30':
            eq(s1['dates'], [ko_date(t - datetime.timedelta(days=29)), ko_date(t)], '30일: 처음·끝 날짜')
            eq(s1['n'][1], 5, '30일: 허리둘레 점(7일마다 → 5개)')
        if r_ == 'all':
            eq(s1['dates'][0], ko_date(t - datetime.timedelta(days=199)), '전체: 처음은 첫 기록 날짜')
            eq(s1['n'][1], 29, '전체: 허리둘레 점(200일 동안 7일마다 → 29개)')
        no_errors(page)
    # 다시 열어도(새로고침) 마지막에 고른 기간이 그대로입니다
    page.reload()
    wait_ready(page)
    page.evaluate("plGoTab('stats')")
    s2 = st()
    check(s2['pressed'] == ['all'] and s2['n'][0] == 200, f'새로고침 뒤에도 전체: {s2}')
    # 키보드: 단추를 눌러도 포커스가 그 단추에 남아 있습니다(다시 그리지 않으니까)
    page.focus('#pl-body-range button[data-range="30"]')
    page.keyboard.press('Enter')
    foc = page.evaluate("({r:document.activeElement.dataset.range, p:document.activeElement.getAttribute('aria-pressed')})")
    eq(foc, {'r': '30', 'p': 'true'}, '포커스')
    # 저장소가 막혀 있어도(사생활 보호 모드 등) 오류 없이 바뀝니다
    page.evaluate("()=>{ Storage.prototype.setItem = function(){ throw new Error('막힘'); }; }")
    page.click('#pl-body-range button[data-range="365"]')
    eq(st()['n'][0], 200, '저장이 막혀도 그래프는 바뀌어야 합니다')
    no_errors(page)
    # 이상한 저장 값은 무시하고 90일로
    page = env.new_page(db=db, extra_init='try{localStorage.setItem("pl-body-range","abc")}catch(e){}')
    page.evaluate("plGoTab('stats')")
    eq(page.evaluate("Array.from(document.querySelectorAll('#pl-body-range button.sel')).map(b=>b.dataset.range)"), ['90'], '이상한 값은 90일')
    no_errors(page)


@test('몸 변화 기간: 기록한 날짜 간격대로 그리고, 고른 기간에 기록이 모자라면 안내를 보이며, 모든 기록이 30일 안이면 단추를 숨깁니다')
def t_body_range_edges(env):
    t = today_kst()
    d = lambda i: iso(t - datetime.timedelta(days=i))
    # ① 사이가 비면 그만큼 비어 보여야 합니다: 80·79·78일 전 / 2·1·0일 전
    rows = [{'id': 'x%d' % i, 'date': d(i), 'weight': 70.0 + i * 0.01} for i in (80, 79, 78, 2, 1, 0)]
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), rows)})
    page.evaluate("plGoTab('stats')")
    px = page.evaluate("PL_CH_DATA.wt.px")
    eq(len(px), 6, '점 6개')
    step = px[1] - px[0]
    check(abs(step - 276 / 80) < 0.1, f'하루 간격: {step}')
    check(abs((px[3] - px[2]) - 276 * 76 / 80) < 0.3, f'76일 빈 틈이 그대로 보여야 합니다: {px[3] - px[2]}')
    check(abs(px[0] - 12) < 0.01 and abs(px[5] - 288) < 0.01, f'처음은 왼쪽 끝, 오늘은 오른쪽 끝: {px[0]}, {px[5]}')
    check('7일 평균' not in page.inner_text('#pl-weight-trend-chart'), '드문 기록은 7일 평균 선을 그리지 않아요')
    # ② 30일을 고르면 그 안에 기록이 3개 → 그래프, 7일 → 모자람
    page.click('#pl-body-range button[data-range="30"]')
    eq(page.evaluate("PL_CH_DATA.wt.px.length"), 3, '30일 안의 기록')
    rows2 = [{'id': 'y%d' % i, 'date': d(i), 'weight': 70.0 + i * 0.01} for i in (100, 99, 98, 0)]
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), rows2)})
    page.evaluate("plGoTab('stats')")
    page.click('#pl-body-range button[data-range="30"]')
    box = page.inner_text('#pl-weight-trend-chart')
    check('최근 30일 안에는 기록이 1개뿐이에요' in box and '더 긴 기간' in box, '기록이 1개뿐일 때 안내: ' + box)
    check(page.evaluate("document.querySelectorAll('#pl-weight-trend-chart .ch').length") == 0, '그래프는 그리지 않아요')
    check('처음' in box and '지금' in box, '변화 글은 그대로 보여 줘요: ' + box)
    page.click('#pl-body-range button[data-range="all"]')
    eq(page.evaluate("PL_CH_DATA.wt.px.length"), 4, '전체로 바꾸면 그래프')
    check('안에는 기록이' not in page.inner_text('#pl-weight-trend-chart'), '안내는 사라져야 합니다')
    # 기록이 하나도 없는 기간
    rows3 = [{'id': 'z%d' % i, 'date': d(i), 'weight': 70.0 + i * 0.01} for i in (100, 99, 98)]
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), rows3)})
    page.evaluate("plGoTab('stats')")
    page.click('#pl-body-range button[data-range="30"]')
    check('최근 30일 안에는 기록이 없어요' in page.inner_text('#pl-weight-trend-chart'), page.inner_text('#pl-weight-trend-chart'))
    no_errors(page)
    # ③ 모든 몸 기록이 최근 30일 안 → 어느 기간을 골라도 같으니 단추를 숨깁니다
    rows4 = [{'id': 'w%d' % i, 'date': d(i), 'weight': 70.0 + i * 0.1} for i in range(0, 20)]
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), rows4)})
    page.evaluate("plGoTab('stats')")
    eq(page.evaluate("document.getElementById('pl-body-range').hidden"), True, '단추 줄 숨김')
    eq(page.evaluate("PL_CH_DATA.wt.px.length"), 20, '그래프는 그대로')
    # ④ 몸 기록이 아예 없으면 제목·단추·그래프 모두 없음
    page = env.new_page(db={'logs/' + UID: make_doc(make_records(30), [])})
    page.evaluate("plGoTab('stats')")
    check(page.evaluate("document.getElementById('pl-body-range').hidden") and page.inner_text('#pl-stats-body-title') == '', '몸 기록이 없으면 아무것도 없어야 합니다')
    no_errors(page)
    # ⑤ 둘러보기: 기간을 바꿀 수 있고, 이 기기에는 아무것도 쓰지 않습니다
    page = env.new_page(user=None, wait=False)
    page.wait_for_selector('#login-screen:not(.hide)')
    page.click('.login-demo')
    page.wait_for_function("PL_DEMO===true && PL_LOADED===true")
    page.evaluate("plGoTab('stats')")
    check(not page.evaluate("document.getElementById('pl-body-range').hidden"), '둘러보기에서도 단추가 보여야 합니다(예시 기록이 30일보다 길어요)')
    before = page.evaluate(LS_KEYS)
    n_all = page.evaluate("PL_CH_DATA.wt.px.length")
    page.click('#pl-body-range button[data-range="30"]')
    check(page.evaluate("PL_CH_DATA.wt.px.length") < n_all, '둘러보기에서도 기간이 바뀝니다')
    hover_chart(page, 'wt', 0.5)
    check(read_state(page, 'wt')['on'], '둘러보기에서도 그래프를 짚으면 값이 나옵니다')
    eq(page.evaluate(LS_KEYS), before, '둘러보는 중에는 이 기기에 아무것도 쓰지 않습니다')
    eq(writes(page), 0, '서버 쓰기 횟수')
    no_errors(page)


@test('분석 맨 위: 최근 7일 보기에서 "그 전 7일"의 횟수·시간을 숫자만 알려 주고, 판단하는 말은 하지 않으며, 이번 달 보기·기록 없음에서는 숨깁니다')
def t_summary_prev(env):
    t = today_kst()
    day = lambda i: iso(t - datetime.timedelta(days=i))
    recs = []
    # 최근 7일: 2회 60분 / 그 전 7일: 유산소 3회(40+40+15=95분) + 근력 1 + 쉼 1(세지 않아요)
    for i, dur in ((0, 30), (3, 30)):
        recs.append(blank('w_a%d' % i, day(i), '훌라후프', dur))
    for i, dur in ((7, 40), (9, 40), (13, 15)):
        recs.append(blank('w_b%d' % i, day(i), '걷기', dur))
    st_ = blank('w_s1', day(10), '근력', 0); st_['exercises'] = [{'name': '푸시업', 'unit': '회', 'sets': [10, 10]}]
    recs.append(st_)
    recs.append(blank('r_1', day(11), '휴식', 0))
    recs.append(blank('w_old', day(14), '러닝', 50))       # 14일 전은 '그 전 7일'에 들어가지 않아요
    page = env.new_page(db={'logs/' + UID: make_doc(recs, [])})
    page.evaluate("plGoTab('stats')")
    txt = page.inner_text('#pl-summary-prev')
    eq(txt, f'그 전 7일({ko_date(t - datetime.timedelta(days=13))}~{ko_date(t - datetime.timedelta(days=7))})은 3회, 95분이었어요.', '그 전 7일 문장')
    for bad in ('줄', '늘', '모자', '더 많', '더 적', '부족', '나쁘', '좋', '▲', '▼'):
        check(bad not in txt, f'판단하는 말이 있으면 안 됩니다({bad}): {txt}')
    # 위쪽 4칸은 최근 7일 값 그대로(2회 60분)
    check('2' in page.inner_text('#pl-summary-grid') and '60분' in page.inner_text('#pl-summary-grid'), page.inner_text('#pl-summary-grid'))
    # 이번 달 보기 → 숨김
    page.evaluate("plSetPeriod('month')")
    check(page.evaluate("document.getElementById('pl-summary-prev').hidden") and page.inner_text('#pl-summary-prev') == '', '월 보기에서는 숨김')
    page.evaluate("plSetPeriod('week')")
    check(not page.evaluate("document.getElementById('pl-summary-prev').hidden"), '7일 보기로 돌아오면 다시 보임')
    # 그 전 7일에 기록이 없으면 숨김
    only_now = [r for r in recs if r['date'] >= day(6)]
    page = env.new_page(db={'logs/' + UID: make_doc(only_now, [])})
    page.evaluate("plGoTab('stats')")
    check(page.evaluate("document.getElementById('pl-summary-prev').hidden"), '비교할 기록이 없으면 숨김')
    # 이번 7일은 비었고 그 전 7일만 있으면 → 숫자만 알려 줍니다
    only_prev = [r for r in recs if day(13) <= r['date'] <= day(7)]
    page = env.new_page(db={'logs/' + UID: make_doc(only_prev, [])})
    page.evaluate("plGoTab('stats')")
    check('3회, 95분' in page.inner_text('#pl-summary-prev'), page.inner_text('#pl-summary-prev'))
    no_errors(page)


@test('분석 화면: 폭 390·375·320, 어두운 화면, 큰 글자에서 기간 단추·짚은 값 줄·그 전 7일 줄이 넘치거나 겹치지 않습니다')
def t_stats_layout_4(env):
    t = today_kst()
    body = daily_body(150, 0.03, 5)
    db = {'logs/' + UID: make_doc(make_records(80), body)}
    for vw, dark, big in ((390, False, None), (375, False, '23px'), (320, False, None), (320, True, '26px'), (390, True, None)):
        page = env.new_page(db=db, viewport=(vw, 900), dark=dark)
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        page.evaluate("plGoTab('stats')")
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        for r_ in ('30', 'all'):
            page.click(f'#pl-body-range button[data-range="{r_}"]')
            page.wait_for_timeout(80)
            # 가장 긴 값 줄(몸무게: 날짜 · 값 · 7일 평균)을 띄워 둔 채로 점검합니다
            hover_chart(page, 'wt', 0.5)
            check(read_state(page, 'wt')['on'], label + ' 값 줄이 떠야 합니다')
            page.evaluate("document.getElementById('pl-body-range').scrollIntoView({block:'start'})")
            audit(page, '#scr-stats', f'{label} {r_}')
            shot(page, f'stats4-{vw}{"-dark" if dark else ""}{"-big" if big else ""}-{r_}')
            ov = page.evaluate("""()=>{ const rd=document.querySelector('.ch-read[data-ch="wt"]'); const r=rd.getBoundingClientRect(), p=rd.parentElement.getBoundingClientRect();
              return { right:r.right, pr:p.right, h:r.height, lh:parseFloat(getComputedStyle(rd).lineHeight) } }""")
            check(ov['right'] <= ov['pr'] + 1, f'{label}: 값 줄이 카드 밖으로 나갑니다 {ov}')
        page.evaluate("document.getElementById('pl-summary-prev').scrollIntoView()")
        audit(page, '#scr-stats', label + ' 맨 위')
        no_errors(page, label)
        page.context.close()


@test('그래프 짚어 보기: 값 줄의 높이가 미리 맞춰져 있어서, 훑는 동안 값이 바뀌어도 그래프가 위아래로 움직이지 않습니다')
def t_chart_read_no_jitter(env):
    db = {'logs/' + UID: make_doc(make_records(80), daily_body(150, 0.03, 5))}
    for vw, big in ((390, None), (320, None), (375, '23px'), (320, '26px')):
        page = env.new_page(db=db, viewport=(vw, 900))
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        page.evaluate("plGoTab('stats')")
        page.evaluate("document.getElementById('pl-more-stats').open = true")
        label = f'폭 {vw} {big or "기본 글자"}'
        tops = {}
        for cid in ('wt', 'wa', 'lnw', 'ovr'):
            page.evaluate("(id)=>document.querySelector('.ch-plot[data-ch=\"'+id+'\"]').scrollIntoView({block:'center'})", cid)
            page.wait_for_timeout(50)
            def top():
                # 카드 맨 위에서 그래프까지의 거리(화면이 스크롤돼도 같은 값이라, 카드 안에서 위아래로 움직이는지만 보여요)
                return page.evaluate("(id)=>{ const p=document.querySelector('.ch-plot[data-ch=\"'+id+'\"]'); return p.getBoundingClientRect().top-p.closest('.chart-card').getBoundingClientRect().top }", cid)
            idle = top()
            hs = []
            for f in (0.03, 0.2, 0.37, 0.55, 0.72, 0.9, 0.99):
                hover_chart(page, cid, f)
                check(read_state(page, cid)['on'], f'{label} {cid}: 값이 나와야 합니다')
                check(abs(top() - idle) < 0.6, f'{label} {cid}: 값이 바뀌자 그래프가 움직였습니다({idle} → {top()}) f={f}')
                hs.append(page.evaluate("(id)=>document.querySelector('.ch-read[data-ch=\"'+id+'\"]').getBoundingClientRect().height", cid))
            check(max(hs) - min(hs) < 0.6, f'{label} {cid}: 값 줄 높이가 달라졌습니다 {hs}')
            tops[cid] = hs[0]
            page.mouse.move(2, 2)
            page.wait_for_timeout(30)
            check(abs(top() - idle) < 0.6, f'{label} {cid}: 지운 뒤에도 그대로여야 합니다')
        if vw == 390 and not big:
            lh = page.evaluate("parseFloat(getComputedStyle(document.querySelector('.ch-read')).lineHeight)")
            check(all(h <= lh * 1.05 for h in tops.values()), f'{label}: 보통 폭·글자에서는 한 줄만 차지해야 합니다 {tops} (줄 높이 {lh})')
        no_errors(page, label)
        page.context.close()


@test('그래프 아래 날짜: 화면이 좁거나 글자가 커도 보이는 날짜끼리 겹치지 않고, 가장 오른쪽(최근) 날짜는 늘 보입니다')
def t_chart_xlabels_no_overlap(env):
    db = {'logs/' + UID: make_doc(make_records(90), daily_body(100, 0.05, 7))}
    for vw, big, dark in ((390, None, False), (375, '23px', False), (320, None, False), (320, '26px', True)):
        page = env.new_page(db=db, viewport=(vw, 900), dark=dark)
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        page.evaluate("plGoTab('stats')")
        page.evaluate("document.getElementById('pl-more-stats').open = true")
        page.wait_for_timeout(80)
        label = f'폭 {vw} {big or "기본 글자"}'
        res = page.evaluate("""()=>Array.from(document.querySelectorAll('.ch-xs')).map(box=>{
          const spans = Array.from(box.children);
          const vis = spans.map((sp,i)=>({sp,i})).filter(o=>getComputedStyle(o.sp).visibility!=='hidden');
          const rects = vis.map(o=>{ const r=document.createRange(); r.selectNodeContents(o.sp); const b=r.getBoundingClientRect(); return {l:b.left,r:b.right,i:o.i,t:o.sp.textContent} });
          return { n:spans.length, lastShown: vis.length>0 && vis[vis.length-1].i===spans.length-1, rects, vw:window.innerWidth } })""")
        check(len(res) >= 3, f'{label}: 날짜 줄이 3개(12주·8주·8주) 있어야 합니다: {len(res)}')
        for box in res:
            check(box['lastShown'], f'{label}: 가장 오른쪽 날짜가 보여야 합니다')
            check(len(box['rects']) >= 2, f'{label}: 날짜가 둘 이상 보여야 합니다: {box["rects"]}')
            for a, b in zip(box['rects'], box['rects'][1:]):
                check(a['r'] + 2 <= b['l'], f'{label}: 날짜가 겹칩니다 "{a["t"]}"({a["l"]:.0f}~{a["r"]:.0f}) / "{b["t"]}"({b["l"]:.0f}~{b["r"]:.0f})')
            check(all(r['l'] >= -1 and r['r'] <= box['vw'] + 1 for r in box['rects']), f'{label}: 날짜가 화면 밖으로 나갑니다')
        no_errors(page, label)
        page.context.close()


# ════════════════════════════════════════════════════════════════════════════
# 5. 근력: 이번 주 쓴 부위(점수로 어림 계산) · 계산 기준 보기 / 새해에 발견한 날짜 줄 넘침
# ════════════════════════════════════════════════════════════════════════════
def str_rec(days_ago, exercises, n=0):
    """days_ago일 전의 가짜 근력 기록. exercises = [(이름, 세트 목록, 단위), …]"""
    d = iso(today_kst() - datetime.timedelta(days=days_ago))
    r = blank('w_1700000100%03d_%d' % (days_ago, n), d, '근력', 0)
    r['exercises'] = [{'name': nm, 'unit': unit, 'sets': sets} for nm, sets, unit in exercises]
    return r


def parts_page(env, recs, viewport=(390, 1800), dark=False, big=None, settings=None):
    """근력 기록 recs 로 앱을 열고 분석 탭으로 가요. (writes 를 재려면 직접 new_page 를 쓰세요)"""
    page = env.new_page(db={'logs/' + UID: make_doc(recs, [], settings)}, viewport=viewport, dark=dark)
    if big:
        page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
    page.evaluate("plGoTab('stats')")
    page.wait_for_timeout(120)
    return page


PARTS_JS = """()=>{
  const w = document.getElementById('pl-str-parts');
  const how = w.querySelector('.parts-how');
  const rows = Array.from(w.querySelectorAll('.part-row')).map(li => ({
    part: li.querySelector('.part-name').textContent.trim(),
    val: li.querySelector('.goal-row > span:last-child').textContent.replace(/\\s+/g, ' ').trim(),
    w: li.querySelector('.goal-bar > span').style.width,
    bg: li.querySelector('.goal-bar > span').style.background,
    say: li.querySelector('.sr-only').textContent.trim(),
    hidden: li.querySelector('.goal-row').getAttribute('aria-hidden') === 'true' && li.querySelector('.goal-bar').getAttribute('aria-hidden') === 'true'
  }));
  return { empty: w.innerHTML.trim() === '', rows, text: w.textContent,
    head: (w.querySelector('[role=heading]') || {}).textContent || '',
    level: (w.querySelector('[role=heading]') || { getAttribute(){ return null } }).getAttribute('aria-level'),
    foot: Array.from(w.querySelectorAll('.parts-foot')).map(e => e.textContent.trim()),
    caps: Array.from(w.querySelectorAll('.parts-cap')).map(e => e.textContent.trim()),
    hasHow: !!how, howOpen: !!(how && how.open),
    howItems: how ? Array.from(how.querySelectorAll('.parts-map li')).map(e => e.textContent.replace(/\\s+/g, ' ').trim()) : [],
    imgs: w.querySelectorAll('img').length,
    unk: Array.from(w.querySelectorAll('.parts-unk-list li')).map(li => li.querySelector('.parts-unk-name').textContent.trim()),
    unkLabels: Array.from(w.querySelectorAll('.parts-unk-list li button')).map(b => b.getAttribute('aria-label')),
    mine: Array.from(w.querySelectorAll('.parts-mine li')).map(li => li.textContent.replace(/\\s+/g, ' ').trim()),
    view: (w.querySelector('.parts-view button.sel') || { getAttribute(){ return null } }).getAttribute('data-view'),
    radar: !!w.querySelector('.parts-radar'),
    daily: !!w.querySelector('.parts-daily'),
    sub: (w.querySelector('.parts-sub') || {}).textContent || '' };
}"""


def read_parts(page):
    return page.evaluate(PARTS_JS)


def widths(r):
    """막대 길이(%)를 숫자로(어림 계산 때문에 글자가 '45.99999%'처럼 나올 수 있어요)."""
    return [round(float(x['w'].rstrip('%')), 2) for x in r['rows']]


PARTS_BANNED = ['부족', '나쁘', '위험', '경고', '모자라', '실패', '게으', '못 했', '더 해야', '해야 해요']    # 판단하는 말은 쓰지 않습니다(스트라바에서도 '기분 나쁘다'는 의견)
PART_NAMES = ['가슴', '어깨', '위팔 앞', '위팔 뒤', '등', '코어', '엉덩이', '허벅지']


@test('이번 주 쓴 부위: 최근 7일의 근력 기록을 부위별 점수(10회=1점)로 세어 근력 기록 위에 막대로 보이고, 계산 기준은 접어 둔 채 표로 알려 줍니다')
def t_parts_calc_display(env):
    recs = [str_rec(6, [('팔굽혀펴기', [20, 20, 10], '회')]),                                        # 50회 → 가슴 5 · 어깨 2.5 · 위팔 뒤 2.5
            str_rec(4, [('윗몸일으키기', [30, 30, 30], '회')]),                                     # 90회 → 코어 9
            str_rec(2, [('팔굽혀펴기', [20, 10], '회'), ('스쿼트', [20, 20, 20, 20], '회'), ('덤벨 컬', [5, 5], '회')]),   # 30회 → 가슴 3 · 어깨 1.5 · 위팔 뒤 1.5 / 80회 → 허벅지 8 · 엉덩이 4
            str_rec(8, [('스쿼트', [20] * 5, '회')]),                                               # 7일 밖 → 세지 않음
            blank('w_1700000100001_h', iso(today_kst() - datetime.timedelta(days=1)), '훌라후프', 30)]   # 유산소 → 세지 않음
    page = parts_page(env, recs)
    r = read_parts(page)
    check(not r['empty'], '최근 7일에 근력 기록이 있으면 칸이 보여야 합니다')
    eq(r['head'], '이번 주 쓴 부위', '구역 제목')
    eq(r['level'], '2', '제목 수준(화면 읽기)')
    eq(r['sub'], '근력 기록 기준 · 최근 7일 · 10회 = 주로 쓰는 부위 1점, 거드는 부위 0.5점', '카드 위 한 줄(점수 규칙)')
    eq([(x['part'], x['val']) for x in r['rows']], [
        ('가슴', '8점 ✓'), ('어깨', '4점'), ('위팔 앞', '0점'), ('위팔 뒤', '4점'),
        ('등', '0점'), ('코어', '9점 ✓'), ('엉덩이', '4점'), ('허벅지', '8점 ✓')], '부위별 점수')
    eq(widths(r), [100, 80, 0, 80, 0, 100, 80, 100], '막대 길이(끝 = 5점, 넘으면 끝까지)')
    check(all('var(--purple)' in x['bg'] for x in r['rows']), '막대는 근력 색(보라)이어야 합니다(초록은 목표 달성, 강도 색은 쓰지 않음)')
    eq([x['say'] for x in r['rows']][:3], ['가슴: 최근 7일 8점. 꽉 찬 5점을 채웠어요.', '어깨: 최근 7일 4점.', '위팔 앞: 최근 7일 0점.'], '화면 읽기 문장')
    check(all(x['hidden'] for x in r['rows']), '보이는 막대·숫자는 aria-hidden 이어야 합니다(말로 풀어 쓴 글을 따로 둠)')
    eq(r['foot'][0], '아직 쓰지 않은 부위: 위팔 앞, 등', '안 쓴 부위 줄')
    eq(r['unk'], ['덤벨 컬'], '부위를 몰라 뺀 종목')
    eq(r['unkLabels'], ['덤벨 컬 부위 정하기'], '부위 정하기 단추 이름표')
    check('부위를 몰라 계산에서 뺀 종목' in r['foot'][1], '뺀 종목 안내 글: ' + str(r['foot']))
    eq(r['caps'], ['막대 끝은 5점이에요. 5점이 넘으면 막대는 끝까지 차고, 숫자는 그대로 보여요.'], '막대 아래 글')
    eq(r['view'], 'bars', '처음 보기 방식은 막대')
    for w_ in PARTS_BANNED:
        check(w_ not in r['text'], f'판단하는 말("{w_}")을 쓰면 안 됩니다: {r["text"][:80]}')
    check('운동 효과를 잰 값은 아니에요' in r['text'], '효과를 잰 값이 아니라는 안내가 있어야 합니다')
    check('꽉 찬 상태' in r['text'] and '처음 잡은 눈금' in r['text'], '5점은 근거 있는 기준이 아니라 처음 잡은 눈금이라고 적혀 있어야 합니다')
    check('주 2일' in r['text'] and '세계보건기구' in r['text'] and '한국인을 위한 신체활동지침' in r['text'], '참고로 든 기준(주 2일)의 출처가 적혀 있어야 합니다')
    check('10회를 하면 주로 쓰는 부위에는 1점' in r['text'] and '30초를 10회로' in r['text'], '계산 규칙(10회=1점, 초는 30초=10회)이 글로 적혀 있어야 합니다')
    # 계산 기준: 접혀 있고, 표에는 기본 종목이 모두 나옵니다
    check(r['hasHow'] and not r['howOpen'], '계산 기준은 접힌 채로 시작해야 합니다')
    eq(len(r['howItems']), 9, '계산 기준 표 줄 수')
    eq(r['howItems'][0], '팔굽혀펴기 주로 가슴 · 거드는 부위 어깨·위팔 뒤', '표 첫 줄')
    eq(r['howItems'][-3:], ['턱걸이 주로 등 · 거드는 부위 위팔 앞', '덤벨 로우 주로 등 · 거드는 부위 어깨·위팔 앞', '슈퍼맨 주로 등 · 거드는 부위 엉덩이'], '등 운동 표 줄')
    presets = page.evaluate("PL_STR_PRESETS.map(p=>p.name)")
    check(all(any(it.startswith(n) for it in r['howItems']) for n in presets), '기본 종목이 계산 기준 표에 모두 있어야 합니다: ' + str(presets))
    # 자리: 근력 기록 바로 위
    order = page.evaluate("()=>{const a=document.getElementById('pl-str-parts'), b=document.getElementById('pl-strength-stats'); return { before: !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING), sameParent: a.parentElement===b.parentElement, next: a.nextElementSibling===b }}")
    check(order['before'] and order['sameParent'] and order['next'], f'"이번 주 쓴 부위"는 "근력 기록" 바로 위에 있어야 합니다: {order}')
    # 펼치면 본문이 보이고, 기간 단추를 눌러 다시 그려도 펼친 채로 남습니다
    page.click('.parts-how > summary')
    check(read_parts(page)['howOpen'], '누르면 펼쳐져야 합니다')
    before = read_parts(page)['rows']
    for per in ('month', 'week'):
        page.click(f'button[data-period="{per}"]')
        page.wait_for_timeout(80)
        after = read_parts(page)
        check(after['howOpen'], f'기간({per})을 바꿔 다시 그려도 펼친 계산 기준이 닫히면 안 됩니다')
        eq(after['rows'], before, f'기간({per})과 상관없이 같은 값이어야 합니다')
    no_errors(page, '쓴 부위')
    page.context.close()


@test('이번 주 쓴 부위: 점수 규칙(하루 기록은 합산, 초는 30초=10회, 7일 경계, 이름 표기 차이, 잘못된 값, 종목 표)이 맞고 저장은 건드리지 않습니다')
def t_parts_rules(env):
    # ① 규칙: 팔굽혀펴기 20회 = 가슴 2·어깨 1·위팔 뒤 1 / 플랭크 75초 = 코어 2.5·어깨 1.25(→1.3) / 같은 날 기록 둘은 합산 / 7일 경계(6일 전 포함·7일 전 제외)
    recs = [str_rec(6, [('팔굽혀펴기', [20], '회')]),
            str_rec(7, [('스쿼트', [20, 20, 20], '회')]),
            str_rec(0, [('플랭크', [40, 35], '초')]),
            str_rec(1, [('스쿼트', [10, 10], '회')], n=1), str_rec(1, [('런지', [10, 10], '회')], n=2)]
    page = env.new_page(db={'logs/' + UID: make_doc(recs, [], None)}, viewport=(390, 1800))
    w0 = writes(page)
    page.evaluate("plGoTab('stats')")
    page.wait_for_timeout(120)
    r = read_parts(page)
    eq([(x['part'], x['val']) for x in r['rows']], [
        ('가슴', '2점'), ('어깨', '2.3점'), ('위팔 앞', '0점'), ('위팔 뒤', '1점'),
        ('등', '0점'), ('코어', '2.5점'), ('엉덩이', '3점'), ('허벅지', '4점')], '규칙에 따른 점수')
    eq(widths(r), [40, 46, 0, 20, 0, 50, 60, 80], '막대 길이(끝은 5점)')
    eq(r['rows'][1]['say'], '어깨: 최근 7일 2.3점.', '소수 점수 화면 읽기 문장')
    eq(r['foot'], ['아직 쓰지 않은 부위: 위팔 앞, 등'], '안 쓴 부위')
    cells = page.evaluate("plStrengthParts().rows.map(x => [x.part, x.cells, x.total, x.full])")
    eq([c for c in cells if c[0] in ('어깨', '허벅지', '엉덩이')],
       [['어깨', [1, 0, 0, 0, 0, 0, 1.3], 2.3, False], ['엉덩이', [0, 0, 0, 0, 0, 3, 0], 3, False], ['허벅지', [0, 0, 0, 0, 0, 4, 0], 4, False]], '하루 점수(오래된 날부터 오늘까지)와 합계')
    eq(page.evaluate("plStrengthParts().days"), [iso(today_kst() - datetime.timedelta(days=i)) for i in range(6, -1, -1)], '날짜 7칸(오래된 날부터 오늘까지)')
    # 보기만 하고 저장하지 않습니다(서버에 쓰는 것 없음, 보내지 못한 변경 없음)
    page.click('.parts-how > summary')
    page.click('button[data-period="month"]')
    page.wait_for_timeout(80)
    eq(writes(page), w0, '서버에 쓴 횟수')
    eq(page.evaluate("PL_PENDING.length"), 0, '보내지 못한 변경')
    # ② 이름 표기: 띄어쓰기·하이픈·대소문자가 달라도 같은 종목, 모르는 이름·프로토타입 이름은 null
    m = page.evaluate("""()=>['푸시업','푸쉬업','PushUp','push-up','팔굽혀 펴기','싯업','Sit_Up','힙브릿지','힙 브릿지','힙-브릿지','  스쿼트 ','런지','플랭크',
        '풀업','Pull-up','친업','로우','덤벨로우','백 익스텐션','덤벨 컬','','런지2','constructor','__proto__','toString','hasOwnProperty'].map(n=>[n,(plStrPartsOf(n)||{}).name||null])""")
    eq(dict((a, b) for a, b in m), {'푸시업': '팔굽혀펴기', '푸쉬업': '팔굽혀펴기', 'PushUp': '팔굽혀펴기', 'push-up': '팔굽혀펴기', '팔굽혀 펴기': '팔굽혀펴기',
                                    '싯업': '윗몸일으키기', 'Sit_Up': '윗몸일으키기', '힙브릿지': '힙 브릿지', '힙 브릿지': '힙 브릿지', '힙-브릿지': '힙 브릿지',
                                    '  스쿼트 ': '스쿼트', '런지': '런지', '플랭크': '플랭크',
                                    '풀업': '턱걸이', 'Pull-up': '턱걸이', '친업': '턱걸이', '로우': '덤벨 로우', '덤벨로우': '덤벨 로우', '백 익스텐션': '슈퍼맨',
                                    '덤벨 컬': None, '': None, '런지2': None, 'constructor': None, '__proto__': None, 'toString': None, 'hasOwnProperty': None}, '이름 → 표의 종목')
    # ③ 표 자체: 종목별 부위가 정해 둔 그대로이고, 기본 종목이 모두 있으며, 부위 이름이 정해진 8개 안에 있고, 이름·별칭이 서로 겹치지 않습니다
    t_ = page.evaluate("""()=>{
      const keys = []; PL_STR_PARTS.forEach(p => { keys.push(plStrKey(p.name)); (p.alias||[]).forEach(a => keys.push(plStrKey(a))); });
      return { presets: PL_STR_PRESETS.map(p => [p.name, !!plStrPartsOf(p.name)]),
               table: PL_STR_PARTS.map(p => [p.name, p.main, p.help]),
               parts: PL_PARTS, partsOk: PL_STR_PARTS.every(p => p.main.length>=1 && p.main.concat(p.help).every(x => PL_PARTS.indexOf(x)>=0) && p.main.every(x => p.help.indexOf(x)<0)),
               uniq: keys.length === new Set(keys).size,
               k: [PL_PART_FULL_POINTS, PL_PART_REPS_PER_POINT, PL_PART_SECS_PER_POINT, PL_PART_HELP_RATIO] }; }""")
    check(all(ok for _, ok in t_['presets']), '기본 종목이 계산 기준 표에 없습니다(PL_STR_PRESETS에 종목을 더하면 PL_STR_PARTS에도 더하세요): ' + str(t_['presets']))
    eq(t_['table'], [['팔굽혀펴기', ['가슴'], ['어깨', '위팔 뒤']], ['윗몸일으키기', ['코어'], []], ['스쿼트', ['허벅지'], ['엉덩이']], ['런지', ['허벅지', '엉덩이'], []],
                     ['힙 브릿지', ['엉덩이'], ['허벅지']], ['플랭크', ['코어'], ['어깨']], ['턱걸이', ['등'], ['위팔 앞']],
                     ['덤벨 로우', ['등'], ['어깨', '위팔 앞']], ['슈퍼맨', ['등'], ['엉덩이']]], '종목별 부위 표(바꿨다면 이 시험과 CLAUDE.md 를 함께 고치세요)')
    eq(t_['parts'], PART_NAMES, '부위 목록(위에서 시계 방향으로 8각형 꼭짓점 순서)')
    check(t_['partsOk'], '표의 종목마다 주로 쓰는 부위가 하나 이상이고, 부위 이름이 목록 안에 있고, 주로·거드는 부위가 겹치지 않아야 합니다')
    check(t_['uniq'], '종목 이름·별칭이 서로 겹칩니다')
    eq(t_['k'], [5, 10, 30, 0.5], '점수 규칙 상수(꽉 찬 점수·10회당·30초당·거드는 부위 비율)')
    no_errors(page, '쓴 부위 규칙')
    page.context.close()

    # ④ 잘못된 세트 값은 세지 않고(모르는 종목으로도 안 치고), 숫자 문자열은 셉니다
    page = parts_page(env, [str_rec(1, [('스쿼트', ['a', -1, 0, None], '회')])])
    check(read_parts(page)['empty'], '세트 값이 모두 잘못됐으면 칸이 보이면 안 됩니다')
    r = page.evaluate("""()=>{ PL_STRENGTH.length = 0;
      PL_STRENGTH.push({ id:'x1', date:plToday(), type:'근력', exercises:[ { name:'스쿼트', unit:'회', sets:['a', 15, '5', -3, null] }, { name:'', unit:'회', sets:[5] }, null, { name:'런지' } ] });
      return plStrengthParts(); }""")
    eq([(x['part'], x['total']) for x in r['rows'] if x['total']], [('엉덩이', 1), ('허벅지', 2)], '잘못된 값은 빼고 20회(허벅지 2점·엉덩이 1점)')
    eq(r['unknown'], [], '이름이 없는 종목·세트 없는 종목은 "모르는 종목"으로 치지 않습니다')
    page.context.close()

    # ⑤ 칸이 숨는 경우: 근력 기록이 없을 때, 7일 전 기록뿐일 때 — 바로 6일 전이면 보임
    page = parts_page(env, [blank('w_1700000100002_h', iso(today_kst()), '훌라후프', 30)])
    check(read_parts(page)['empty'], '근력 기록이 없으면 칸이 보이면 안 됩니다')
    page.context.close()
    page = parts_page(env, [str_rec(7, [('스쿼트', [20, 20], '회')]), str_rec(12, [('팔굽혀펴기', [10], '회')])])
    check(read_parts(page)['empty'], '7일보다 오래된 기록뿐이면 칸이 보이면 안 됩니다')
    page.context.close()
    page = parts_page(env, [str_rec(6, [('스쿼트', [20, 20], '회')])])
    check(not read_parts(page)['empty'], '6일 전 기록은 최근 7일에 들어갑니다')
    page.context.close()

    # ⑥ 모르는 종목뿐이면 막대 없이 종목 목록만(표는 볼 수 있음), 많으면 10개까지만 보이고 "외 N개"
    names = ['덤벨 컬'] + ['A%d' % i for i in range(2, 13)]
    page = parts_page(env, [str_rec(1, [(n, [5, 5], '회') for n in names])])
    r = read_parts(page)
    eq(len(r['rows']), 0, '모르는 종목뿐이면 막대가 없어야 합니다')
    eq(r['unk'], names[:10], '종목 목록(10개까지)')
    check(r['foot'] and r['foot'][-1] == '외 2개', '나머지 개수 안내: ' + str(r['foot']))
    check(r['hasHow'], '그래도 계산 기준은 볼 수 있어야 합니다')
    check(not page.is_visible('.parts-view'), '막대가 없으면 보기 방식 단추도 없어야 합니다')
    page.context.close()

    # ⑦ 종목 이름에 HTML 이 들어 있어도 글자로만 보입니다
    bad = '<img src=x onerror="window.__xss=1">'
    page = parts_page(env, [str_rec(1, [(bad, [5], '회')])])
    r = read_parts(page)
    eq(r['imgs'], 0, '칸 안에 그림 요소가 생기면 안 됩니다')
    eq(r['unk'], [bad], '이름이 글자 그대로 보여야 합니다')
    eq(r['unkLabels'], [bad + ' 부위 정하기'], '단추 이름표(속성)에도 글자 그대로 들어가야 합니다')
    eq(page.evaluate("document.querySelectorAll('#pl-str-parts [onerror]').length"), 0, 'onerror 속성이 생기면 안 됩니다')
    eq(page.evaluate("window.__xss"), None, '이름 속 코드가 실행되면 안 됩니다')
    page.evaluate("plOpenPartsEdit('u', 0)")
    eq(page.evaluate("document.getElementById('pl-parts-name').textContent"), bad, '부위 정하기 화면의 이름도 글자 그대로')
    eq(page.evaluate("document.querySelectorAll('#pl-parts-overlay img, #pl-parts-overlay [onerror]').length"), 0, '부위 정하기 화면에 그림·onerror 가 생기면 안 됩니다')
    eq(page.evaluate("window.__xss"), None, '이름 속 코드가 실행되면 안 됩니다(부위 정하기 화면)')
    no_errors(page, '쓴 부위 이름')
    page.context.close()


def ref_parts(table, recs, days):
    """시험용 '독립 계산': 앱과 따로 파이썬으로 같은 규칙(10회=1점·거드는 0.5·초 30초=1점, 하루 점수 소수 첫째 자리)을 계산해요."""
    import math
    r1 = lambda x: math.floor(x * 10 + 0.5) / 10
    raw = {p: [0.0] * len(days) for p in PART_NAMES}
    for rec in recs:
        if rec['date'] not in days:
            continue
        di = days.index(rec['date'])
        if rec.get('type') != '근력':                                   # 유산소 기록은 세지 않아요
            continue
        for e in rec['exercises']:
            sets = [float(v) for v in e['sets'] if isinstance(v, (int, float)) and v > 0]
            if not sets or e['name'] not in table:
                continue
            main, help_ = table[e['name']]
            pts = sum(sets) / (30 if e['unit'] == '초' else 10)
            for p in main:
                raw[p][di] += pts
            for p in help_:
                raw[p][di] += pts * 0.5
    out = {}
    for p in PART_NAMES:
        cells = [r1(v) for v in raw[p]]
        out[p] = (cells, r1(sum(cells)))
    return out


@test('부위 점수 계산: 10회=1점(거드는 부위 절반)·초는 30초=1점, 세트·기록을 나눠도 같고, 5점에서 꽉 차며, 독립 계산과 무작위 기록 40벌이 모두 같고 화면에 보이는 숫자끼리 합이 맞습니다')
def t_parts_points_math(env):
    import random
    page = env.new_page(db={'logs/' + UID: make_doc([str_rec(1, [('스쿼트', [10], '회')])], [], None)}, viewport=(390, 2600))
    calc = """(recs)=>{ PL_STRENGTH.length = 0; recs.forEach((ex, i) => PL_STRENGTH.push({ id:'x'+i, date:plToday(), type:'근력', exercises: ex }));
        const o = {}; plStrengthParts().rows.forEach(x => { if(x.total) o[x.part] = x.total; }); return o; }"""
    one = lambda name, sets, unit='회': [[{'name': name, 'unit': unit, 'sets': sets}]]
    eq(page.evaluate(calc, one('스쿼트', [10])), {'허벅지': 1, '엉덩이': 0.5}, '10회 = 주로 1점·거드는 0.5점')
    eq(page.evaluate(calc, one('스쿼트', [4, 3, 3])), {'허벅지': 1, '엉덩이': 0.5}, '세트를 나눠도 같은 점수')
    eq(page.evaluate(calc, [[{'name': '스쿼트', 'unit': '회', 'sets': [5]}, {'name': '스쿼트', 'unit': '회', 'sets': [5]}]]), {'허벅지': 1, '엉덩이': 0.5}, '한 기록 안에 같은 종목이 둘이어도 합산')
    eq(page.evaluate(calc, [[{'name': '스쿼트', 'unit': '회', 'sets': [5]}], [{'name': '스쿼트', 'unit': '회', 'sets': [5]}]]), {'허벅지': 1, '엉덩이': 0.5}, '같은 날 기록이 둘이어도 합산(아침·저녁에 나눠 해도 같음)')
    eq(page.evaluate(calc, one('플랭크', [30], '초')), {'코어': 1, '어깨': 0.5}, '30초 = 1점')
    eq(page.evaluate(calc, one('플랭크', [60], '초')), {'코어': 2, '어깨': 1}, '60초 = 2점')
    eq(page.evaluate(calc, one('플랭크', [10], '회')), {'코어': 1, '어깨': 0.5}, '플랭크도 회로 적으면 10회 = 1점(단위를 따라가요)')
    eq(page.evaluate(calc, one('스쿼트', [7])), {'허벅지': 0.7, '엉덩이': 0.4}, '소수 첫째 자리로(0.35 → 0.4)')
    eq(page.evaluate(calc, one('스쿼트', [1])), {'허벅지': 0.1, '엉덩이': 0.1}, '1회라도 쌓인 점수는 0으로 사라지지 않습니다(0.05 → 0.1)')
    eq(page.evaluate(calc, one('런지', [10])), {'허벅지': 1, '엉덩이': 1}, '주로 쓰는 부위가 둘이면 둘 다 1점')
    # 5점에서 꽉 참: 49회 4.9점, 50회 5점(✓), 70회 7점(막대는 끝까지·숫자는 7점)
    for reps, total, full in ((49, 4.9, False), (50, 5, True), (70, 7, True)):
        res = page.evaluate("(n)=>{ PL_STRENGTH.length = 0; PL_STRENGTH.push({ id:'x', date:plToday(), type:'근력', exercises:[{name:'스쿼트', unit:'회', sets:[n]}] }); plRenderStrengthParts(); const x = plStrengthParts().rows.find(r => r.part==='허벅지'); return [x.total, x.full]; }", reps)
        eq(res, [total, full], f'스쿼트 {reps}회의 허벅지 점수·꽉 참')
    r = read_parts(page)
    eq([(x['part'], x['val'], x['w']) for x in r['rows'] if x['part'] == '허벅지'], [('허벅지', '7점 ✓', '100%')], '5점을 넘으면 막대는 끝까지, 숫자는 그대로')
    # 무작위 기록 40벌: 독립 계산과 같고, 합계 = 화면에 보이는 하루 점수의 합, 막대 글자·일별 표 글자도 같은 값
    table = dict((p[0], (p[1], p[2])) for p in page.evaluate("PL_STR_PARTS.map(p => [p.name, p.main, p.help])"))
    rng = random.Random(20270101)
    names = list(table) + ['덤벨 컬']
    days = [iso(today_kst() - datetime.timedelta(days=i)) for i in range(6, -1, -1)]
    bad = []
    for trial in range(40):
        recs = []
        for k in range(rng.randint(1, 8)):
            ex = []
            for _ in range(rng.randint(1, 4)):
                nm = rng.choice(names)
                unit = '초' if (nm == '플랭크' and rng.random() < 0.6) else '회'
                ex.append((nm, [rng.choice([1, 2, 3, 5, 7, 8, 10, 12, 15, 20, 25, 30, 45, 60]) for _ in range(rng.randint(1, 5))] + ([0, -2] if rng.random() < 0.2 else []), unit))
            recs.append(str_rec(rng.randint(0, 9), ex, n=k))
        want = ref_parts(table, recs, days)
        got = page.evaluate("""(recs)=>{ PL_STRENGTH.length = 0; recs.forEach(r => PL_STRENGTH.push(r)); plRenderStrengthParts();
            const r = plStrengthParts(); const o = {}; r.rows.forEach(x => { o[x.part] = [x.cells, x.total]; });
            const bars = Array.from(document.querySelectorAll('#pl-str-parts .part-row')).map(li => li.querySelector('.goal-row > span:last-child').textContent.replace(/\\s+/g, ' ').trim());
            return { o, bars, known: r.known }; }""", recs)
        if not got['known']:
            continue
        for p in PART_NAMES:
            cells, total = got['o'][p]
            if [round(c, 6) for c in cells] != [round(c, 6) for c in want[p][0]] or abs(total - want[p][1]) > 1e-9:
                bad.append(f'시도 {trial} {p}: 앱 {cells} {total} / 독립 계산 {want[p][0]} {want[p][1]}')
            if abs(total - round(sum(cells) * 10) / 10) > 1e-9:
                bad.append(f'시도 {trial} {p}: 합계 {total} 가 보이는 하루 점수의 합과 다릅니다 {cells}')
            if any(abs(c * 10 - round(c * 10)) > 1e-9 for c in cells):
                bad.append(f'시도 {trial} {p}: 소수 첫째 자리를 넘는 값 {cells}')
        shown = [b.replace(' ✓', '') for b in got['bars']]
        check(shown == [('%g' % got['o'][p][1]) + '점' for p in PART_NAMES], f'시도 {trial}: 막대 옆 글자 {shown}')
    check(not bad, '; '.join(bad[:4]))
    no_errors(page, '점수 계산')
    page.context.close()


@test('이번 주 쓴 부위: 폭 390·375·320, 어두운 화면, 큰 글자에서 넘치거나 겹치지 않고, 계산 기준을 펼친 글자도 12px 이상이며 누르는 곳이 44px 이상입니다')
def t_parts_layout(env):
    recs = [str_rec(6, [('팔굽혀펴기', [20, 20, 10], '회')]), str_rec(4, [('윗몸일으키기', [30, 30, 30], '회')]),
            str_rec(2, [('팔굽혀펴기', [20, 10], '회'), ('스쿼트', [20, 20, 20, 20], '회'), ('가짜로 아주 길게 지어 본 직접 입력 종목 이름입니다', [5, 5], '회')])]
    geo = """()=>{
      const card = document.querySelector('#pl-str-parts .chart-card'), c = card.getBoundingClientRect();
      const bad = [], inter = (a, b) => a.right > b.left + 1 && a.left < b.right - 1 && a.bottom > b.top + 1 && a.top < b.bottom - 1;
      let prev = -1;
      document.querySelectorAll('#pl-str-parts .part-row').forEach(li => {
        const nm = li.querySelector('.part-name').getBoundingClientRect(), vl = li.querySelector('.goal-row > span:last-child').getBoundingClientRect();
        const tr = li.querySelector('.goal-bar').getBoundingClientRect(), fl = li.querySelector('.goal-bar > span').getBoundingClientRect();
        const pct = parseFloat(li.querySelector('.goal-bar > span').style.width) / 100;
        const part = li.querySelector('.part-name').textContent;
        if(inter(nm, vl)) bad.push(part + ': 이름과 값이 겹칩니다');
        [nm, vl, tr].forEach(b => { if(b.left < c.left - 1 || b.right > c.right + 1) bad.push(part + ': 카드 밖으로 나갑니다'); });
        if(tr.height < 6) bad.push(part + ': 막대가 너무 얇습니다 ' + tr.height);
        if(Math.abs(fl.width - tr.width * pct) > 1.5) bad.push(part + ': 채운 길이가 다릅니다 ' + fl.width + ' / ' + tr.width * pct);
        if(li.getBoundingClientRect().top < prev) bad.push(part + ': 순서가 뒤집혔습니다');
        prev = li.getBoundingClientRect().top;
      });
      const sm = document.querySelector('#pl-str-parts .parts-how > summary').getBoundingClientRect();
      return { bad, cardOverflow: card.scrollWidth > card.clientWidth + 1, summaryH: sm.height, summaryW: sm.width, cw: c.width };
    }"""
    for vw, dark, big in ((390, False, None), (375, False, '23px'), (320, False, None), (320, True, '26px'), (390, True, None)):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = parts_page(env, recs, viewport=(vw, 1400), dark=dark, big=big)
        for opened in (False, True):
            page.evaluate("(o)=>{document.querySelector('#pl-str-parts .parts-how').open = o}", opened)
            page.evaluate("document.getElementById('pl-str-parts').scrollIntoView({block:'start'})")
            page.wait_for_timeout(60)
            lab = f'{label} 계산기준 {"펼침" if opened else "접힘"}'
            audit(page, '#scr-stats', lab)
            g = page.evaluate(geo)
            check(not g['bad'], f'{lab}: ' + '; '.join(g['bad'][:4]))
            check(not g['cardOverflow'], f'{lab}: 카드 안에서 가로로 넘칩니다')
            check(g['summaryH'] >= 43.5 and g['summaryW'] >= 43.5, f'{lab}: "계산 기준 보기"가 44px보다 작습니다 {g["summaryW"]:.0f}x{g["summaryH"]:.0f}')
            shot(page, f'parts-{vw}{"-dark" if dark else ""}{"-big" if big else ""}-{"open" if opened else "closed"}')
        # 키보드: 계산 기준 줄에 Tab 으로 닿고 Enter 로 펴집니다(포커스 표시는 공통 :focus-visible)
        page.evaluate("(o)=>{const d=document.querySelector('#pl-str-parts .parts-how'); d.open=false; d.querySelector('summary').focus()}", False)
        page.keyboard.press('Enter')
        check(read_parts(page)['howOpen'], f'{label}: 키보드 Enter 로 펼쳐져야 합니다')
        no_errors(page, label)
        page.context.close()


# ════════════════════════════════════════════════════════════════════════════
# 5-2. 이번 주 쓴 부위 2단계 이후(2027-01-01): 등 운동 기본 종목 · 직접 입력 종목의 부위 정하기(설정에 저장) · 8각형·일별 보기
# ════════════════════════════════════════════════════════════════════════════
def unk_recs():
    """최근 7일 기록: 스쿼트(표에 있는 종목)와 직접 입력한 '덤벨 컬'(표에 없는 종목)."""
    return [str_rec(2, [('스쿼트', [20, 20, 20], '회'), ('덤벨 컬', [10, 10, 10], '회')]),
            str_rec(1, [('덤벨 컬', [10, 10], '회')], n=1)]


def sheet_state(page):
    """'부위 정하기' 화면의 지금 모습."""
    return page.evaluate("""()=>({
      open: document.getElementById('pl-parts-overlay').classList.contains('open'),
      name: document.getElementById('pl-parts-name').textContent,
      main: Array.from(document.querySelectorAll('#pl-parts-main [aria-pressed=true]')).map(b => b.dataset.part),
      help: Array.from(document.querySelectorAll('#pl-parts-help [aria-pressed=true]')).map(b => b.dataset.part),
      chips: document.querySelectorAll('#pl-parts-main .chip, #pl-parts-help .chip').length,
      delHidden: document.getElementById('pl-parts-del').hidden,
      err: document.getElementById('pl-parts-err').classList.contains('show') ? document.getElementById('pl-parts-err').textContent : '' })""")


def rows_of(r):
    return [(x['part'], x['val']) for x in r['rows']]


def zero_rows(**kw):
    """8부위 모두 '0점'인 줄 목록에, kw 로 준 부위(공백은 _)만 값을 바꿔서 돌려줘요."""
    vals = dict((p, '0점') for p in PART_NAMES)
    for k, v in kw.items():
        vals[k.replace('_', ' ')] = v
    return [(p, vals[p]) for p in PART_NAMES]


@test('이번 주 쓴 부위: 등 운동(턱걸이·덤벨 로우·슈퍼맨)이 기본 종목에 들어 있어 등 점수가 쌓이고, 기록하기 화면에도 단추로 나옵니다')
def t_parts_back_presets(env):
    # 턱걸이 20회 = 등 2점·위팔 앞 1점 / 덤벨 로우 20회 = 등 2점·어깨 1점·위팔 앞 1점 / 슈퍼맨 40회 = 등 4점·엉덩이 2점
    recs = [str_rec(5, [('턱걸이', [10, 10], '회')]), str_rec(3, [('덤벨 로우', [12, 8], '회')]), str_rec(1, [('슈퍼맨', [15, 15, 10], '회')])]
    page = parts_page(env, recs)
    r = read_parts(page)
    eq(rows_of(r), zero_rows(어깨='1점', 위팔_앞='2점', 등='8점 ✓', 엉덩이='2점'), '등 운동으로 센 점수')
    eq(widths(r), [0, 20, 40, 0, 100, 0, 40, 0], '막대 길이(등은 기준을 넘어도 막대는 끝까지)')
    eq(r['foot'], ['아직 쓰지 않은 부위: 가슴, 위팔 뒤, 코어, 허벅지'], '안 쓴 부위 줄(표에 있는 종목이라 "몰라서 뺀 종목"은 없어야 합니다)')
    eq(r['unk'], [], '부위를 몰라 뺀 종목')
    # 기록하기 → 근력: 등 운동 단추와 직접 입력 예시
    page.evaluate("plGoTab('add')")
    page.evaluate("plSelectType('근력')")
    chips = page.evaluate("Array.from(document.querySelectorAll('#pl-str-chips .chip')).map(b => b.textContent.trim())")
    for nm in ('턱걸이', '덤벨 로우', '슈퍼맨'):
        check(nm in chips, f'기록하기에 "{nm}" 단추가 있어야 합니다: {chips}')
    check('+ 직접 입력' in chips, '직접 입력 단추는 그대로 있어야 합니다')
    eq(page.evaluate("document.getElementById('f-str-name').getAttribute('placeholder')"), '종목 이름 (예: 덤벨 컬)', '직접 입력 칸 예시(턱걸이는 이제 기본 종목)')
    page.click('#pl-str-chips .chip:has-text("턱걸이")')
    eq(page.evaluate("Array.from(document.querySelectorAll('#pl-str-list .str-name')).map(e => e.textContent.replace(/\\s+/g, ' ').trim())"), ['턱걸이 (회)'], '누르면 종목 카드가 생기고 단위는 회')
    no_errors(page, '등 운동 기본 종목')
    page.context.close()
    # 가장 좁은 화면·큰 글자·어두운 화면에서도 단추 줄이 넘치지 않아요(기본 종목이 6개 → 9개로 늘었으므로)
    page = env.new_page(db={'logs/' + UID: make_doc(recs, [], None)}, viewport=(320, 1500), dark=True)
    page.evaluate("document.documentElement.style.fontSize='26px'")
    page.evaluate("plGoTab('add')")
    page.evaluate("plSelectType('근력')")
    page.wait_for_timeout(80)
    audit(page, '#scr-add', '근력 기록하기(320·26px·어둡게)')
    shot(page, 'str-form-320-dark-big')
    no_errors(page, '근력 기록하기 화면')
    page.context.close()


@test('부위 정하기: 직접 입력한 종목의 부위를 골라 저장하면 설정에 들어가고(다른 설정은 그대로), 다시 열어도 남으며, 고치기·지우기로 처음 상태까지 돌아옵니다')
def t_parts_assign_flow(env):
    settings = dict(DEFAULT_SETTINGS, mainType='훌라후프', bodyGoal='lose')
    recs = unk_recs()                         # 스쿼트 60회 = 허벅지 6·엉덩이 3 / 덤벨 컬 30회 + 20회 = 50회
    page = env.new_page(db={'logs/' + UID: make_doc(recs, [], settings)}, viewport=(390, 1800))
    page.evaluate("plGoTab('stats')")
    page.wait_for_timeout(120)
    first = read_parts(page)
    eq(first['unk'], ['덤벨 컬'], '처음에는 부위를 모르는 종목')
    eq(rows_of(first), zero_rows(엉덩이='3점', 허벅지='6점 ✓'), '처음 값(스쿼트만 셈)')
    page.evaluate("window.__fake.resetLog()")
    # ① 열기: 제목·안내·칩 16개(주로 8 + 거드는 8), 지우기 단추는 숨김, 포커스는 화면 안으로
    page.click('#pl-str-parts .parts-unk-list li button')
    s = sheet_state(page)
    eq((s['open'], s['name'], s['main'], s['help'], s['chips'], s['delHidden']), (True, '덤벨 컬', [], [], 16, True), '처음 열었을 때')
    check('10회를 하면 주로 쓰는 부위는 1점, 거드는 부위는 0.5점' in page.inner_text('#pl-parts-overlay') and '30초가 10회' in page.inner_text('#pl-parts-overlay'), '부위 정하기 화면의 점수 규칙 안내')
    page.wait_for_function("document.getElementById('pl-parts-overlay').contains(document.activeElement)")
    # ② 주로 쓰는 부위 없이 저장하면 안내만 하고 서버에는 쓰지 않아요
    page.click('#pl-parts-overlay .btn-primary')
    s = sheet_state(page)
    eq(s['err'], '주로 쓰는 부위를 하나 이상 골라 주세요', '안내 글')
    check(s['open'], '안내만 하고 화면은 그대로 열려 있어야 합니다')
    eq(writes(page), 0, '서버에 쓴 횟수')
    eq(page.evaluate("PL_PENDING.length"), 0, '쌓인 변경')
    # ③ 고르기: 같은 부위는 '주로'와 '거드는'에 함께 들 수 없어요(나중에 누른 쪽으로 옮겨 가요)
    page.click('#pl-parts-help [data-part="어깨"]')
    s = sheet_state(page); eq((s['main'], s['help']), ([], ['어깨']), '거드는 부위에 어깨')
    page.click('#pl-parts-main [data-part="어깨"]')
    s = sheet_state(page); eq((s['main'], s['help']), (['어깨'], []), '어깨를 주로 쓰는 쪽으로 누르면 옮겨 가야 합니다')
    page.click('#pl-parts-main [data-part="위팔 앞"]')
    s = sheet_state(page); eq((s['main'], s['help']), (['어깨', '위팔 앞'], []), '주로 쓰는 부위는 화면 순서대로')
    page.click('#pl-parts-help [data-part="어깨"]')
    s = sheet_state(page); eq((s['main'], s['help'], s['err']), (['위팔 앞'], ['어깨'], ''), '다시 거드는 쪽으로 옮기고, 안내는 사라져야 합니다')
    eq(page.evaluate("({p: document.activeElement.dataset.part, g: document.activeElement.parentElement.id})"), {'p': '어깨', 'g': 'pl-parts-help'}, '다시 그려도 누르던 단추에 포커스가 남아야 합니다')
    # ④ 저장 → 서버 설정에 strParts 만 더해지고 다른 설정·기록은 그대로
    page.click('#pl-parts-overlay .btn-primary')
    settle(page)
    page.wait_for_timeout(100)
    check(not overlay_open(page, 'pl-parts-overlay'), '저장하면 화면이 닫혀야 합니다')
    sv = server(page)
    eq(sv['settings'].get('strParts'), [{'name': '덤벨 컬', 'main': ['위팔 앞'], 'help': ['어깨']}], '서버 설정의 strParts')
    eq({k: v for k, v in sv['settings'].items() if k != 'strParts'}, settings, '다른 설정은 그대로여야 합니다')
    eq(sorted(w['id'] for w in sv['workouts']), sorted(x['id'] for x in recs), '기록은 그대로여야 합니다')
    eq(writes(page), 1, '서버에 쓴 횟수')
    check('덤벨 컬의 부위를 저장했어요' in toast_text(page), '저장 안내: ' + toast_text(page))
    r = read_parts(page)
    saved_rows = zero_rows(어깨='2.5점', 위팔_앞='5점 ✓', 엉덩이='3점', 허벅지='6점 ✓')
    eq(rows_of(r), saved_rows, '정한 부위로 다시 센 점수(덤벨 컬 50회: 주로 위팔 앞 5점, 거드는 어깨 2.5점)')
    eq(r['unk'], [], '더는 "몰라서 뺀 종목"이 아니어야 합니다')
    check(page.locator('#pl-str-parts .parts-unk').count() == 0, '안내 덩어리가 남았습니다')
    eq(r['foot'], ['아직 쓰지 않은 부위: 가슴, 위팔 뒤, 등, 코어'], '안 쓴 부위 줄')
    check(len(r['mine']) == 1 and r['mine'][0].startswith('덤벨 컬 주로 위팔 앞 · 거드는 부위 어깨'), '"내가 정한 종목"에 나와야 합니다: ' + str(r['mine']))
    # ⑤ 다시 열어도 남아 있어요
    page.reload()
    wait_ready(page)
    page.evaluate("plGoTab('stats')")
    page.wait_for_timeout(120)
    r2 = read_parts(page)
    eq((rows_of(r2), r2['unk'], r2['mine']), (saved_rows, [], r['mine']), '다시 열어도 같은 값')
    # ⑥ 고치기: 같은 종목을 고치면 하나만 남아요
    page.evaluate("window.__fake.resetLog()")
    page.click('#pl-str-parts .parts-how > summary')
    page.click('#pl-str-parts .parts-mine li button')
    s = sheet_state(page)
    eq((s['open'], s['name'], s['main'], s['help'], s['delHidden']), (True, '덤벨 컬', ['위팔 앞'], ['어깨'], False), '고치기로 열었을 때(저장된 값·지우기 단추)')
    page.click('#pl-parts-main [data-part="위팔 앞"]')
    page.click('#pl-parts-main [data-part="코어"]')
    page.click('#pl-parts-overlay .btn-primary')
    settle(page)
    eq(server(page)['settings'].get('strParts'), [{'name': '덤벨 컬', 'main': ['코어'], 'help': ['어깨']}], '고친 뒤 서버 목록(중복 없음)')
    r = read_parts(page)
    eq(rows_of(r), zero_rows(어깨='2.5점', 코어='5점 ✓', 엉덩이='3점', 허벅지='6점 ✓'), '고친 부위로 다시 센 점수')
    check(r['howOpen'], '다시 그려도 펼친 계산 기준은 그대로여야 합니다')
    # ⑦ 지우기 → 처음 화면으로 돌아와요
    page.click('#pl-str-parts .parts-mine li button')
    check(not sheet_state(page)['delHidden'], '고치기로 열면 지우기 단추가 보여야 합니다')
    page.click('#pl-parts-del')
    settle(page)
    sv = server(page)
    eq(sv['settings'].get('strParts'), [], '지운 뒤 서버 목록')
    eq({k: v for k, v in sv['settings'].items() if k != 'strParts'}, settings, '지운 뒤에도 다른 설정은 그대로여야 합니다')
    check('정한 부위를 지웠어요' in toast_text(page), '지움 안내: ' + toast_text(page))
    r = read_parts(page)
    eq((rows_of(r), r['unk'], r['mine']), (rows_of(first), ['덤벨 컬'], []), '지우면 처음 화면과 같아야 합니다(되돌리기)')
    no_errors(page, '부위 정하기')
    page.context.close()


@test('부위 정하기 저장: 같은 변경을 두 번 적용해도 결과가 같고(지우기는 되돌리기), 다른 기기가 그사이 바꾼 설정·기록은 지우지 않습니다')
def t_parts_op_merge(env):
    settings = dict(DEFAULT_SETTINGS, bodyGoal='lose')
    page = env.new_page(db={'logs/' + UID: make_doc(unk_recs(), [], settings)}, viewport=(390, 1800))
    res = page.evaluate("""() => {
      const op = {t:'settings', value:{strParts:[{name:'덤벨 컬', main:['위팔 앞'], help:['어깨']}]}};
      const undo = {t:'settings', value:{strParts:[]}};
      const mk = () => ({ workouts: JSON.parse(JSON.stringify(PL_ALL)), bodyLogs: JSON.parse(JSON.stringify(PL_BODYLOGS)), settings: JSON.parse(JSON.stringify(PL_SETTINGS)) });
      const a = mk(); const start = JSON.stringify(a);
      plApplyOp(a, op); const once = JSON.stringify(a);
      plApplyOp(a, op); const twice = JSON.stringify(a);
      plApplyOp(a, undo); const undone = JSON.stringify(a);
      plApplyOp(a, undo); const undone2 = JSON.stringify(a);
      const st = JSON.parse(start), un = JSON.parse(undone);
      const rest = s => JSON.stringify(Object.assign({}, s, { strParts: undefined }));
      return { valid: plValidOp(op), validUndo: plValidOp(undo), changed: once !== start, same: once === twice, undoSame: undone === undone2,
               strParts: JSON.parse(once).settings.strParts, undoneParts: un.settings.strParts,
               restSame: rest(un.settings) === rest(st.settings), workoutsSame: JSON.stringify(un.workouts) === JSON.stringify(st.workouts),
               bodySame: JSON.stringify(un.bodyLogs) === JSON.stringify(st.bodyLogs) };
    }""")
    check(res['valid'] and res['validUndo'], 'plValidOp 가 올바른 변경을 거절했습니다')
    check(res['changed'], '변경이 아무 일도 하지 않았습니다(시험 자료 확인 필요)')
    check(res['same'], '같은 변경을 두 번 적용하면 결과가 달라집니다')
    check(res['undoSame'], '지우는 변경을 두 번 적용하면 결과가 달라집니다')
    eq(res['strParts'], [{'name': '덤벨 컬', 'main': ['위팔 앞'], 'help': ['어깨']}], '적용한 목록')
    eq(res['undoneParts'], [], '지운 목록')
    check(res['restSame'] and res['workoutsSame'] and res['bodySame'], '지우면 다른 설정·기록까지 원래와 같아야 합니다(되돌리기)')
    # 다른 기기가 그사이에 바꾼 나이·몸무게 목표·기록이 있어도 서버의 최신 내용 위에 strParts 만 더해져야 해요
    doc = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    s2 = json.loads(doc['settingsJson']); s2['age'] = 51; s2['bodyGoal'] = 'gain'
    other = blank('w_1700000100999_other', iso(today_kst()), '걷기', 25)
    doc['settingsJson'] = compact_json(s2)
    doc['workoutsJson'] = compact_json(json.loads(doc['workoutsJson']) + [other])
    page.evaluate("(d)=>window.__fake.setDoc('logs/test-uid', d)", doc)
    page.evaluate("plGoTab('stats')")
    page.wait_for_timeout(120)
    page.click('#pl-str-parts .parts-unk-list li button')
    page.click('#pl-parts-main [data-part="위팔 앞"]')
    page.click('#pl-parts-overlay .btn-primary')
    settle(page)
    sv = server(page)
    eq((sv['settings'].get('age'), sv['settings'].get('bodyGoal')), (51, 'gain'), '다른 기기가 바꾼 설정이 되돌아가면 안 됩니다')
    eq(sv['settings'].get('strParts'), [{'name': '덤벨 컬', 'main': ['위팔 앞'], 'help': []}], '서버 설정의 strParts')
    check(any(w['id'] == other['id'] for w in sv['workouts']), '다른 기기가 더한 기록이 사라졌습니다')
    no_errors(page, '부위 정하기 저장(서버 합치기)')
    page.context.close()


@test('부위 정하기 저장: 예전 버전 앱(되돌리기)이 열어도 오류가 없고, 예전 앱이 설정을 저장해도 정해 둔 부위는 지워지지 않습니다')
def t_parts_old_app_keeps_strparts(env):
    old = env.old_root()
    if old is None:
        print('      (건너뜀) git 기록에서 예전 버전을 꺼내지 못했습니다: ' + OLD_COMMIT)
        return
    mine = [{'name': '덤벨 컬', 'main': ['팔'], 'help': ['어깨']}]
    doc = make_doc(unk_recs() + make_records(20), make_body(20), dict(DEFAULT_SETTINGS, strParts=mine))
    # 새 앱: 정해 둔 부위로 센 값
    p_new = env.new_page(db={'logs/' + UID: doc}, viewport=(390, 1800))
    p_new.evaluate("plGoTab('stats')")
    p_new.wait_for_timeout(120)
    r = read_parts(p_new)
    check('덤벨 컬' not in r['unk'] and len(r['mine']) == 1, '새 앱이 정해 둔 부위를 읽어야 합니다: ' + str(r['mine']))
    check(r['mine'][0].startswith('덤벨 컬 주로 위팔 앞·위팔 뒤 · 거드는 부위 어깨'), '예전 이름("팔")을 새 이름으로 풀어 읽어야 합니다: ' + str(r['mine']))
    no_errors(p_new, '새 앱')
    # 예전 앱: 정해 둔 부위가 든 문서를 열어 네 화면을 다 봐도 오류가 없어요
    p_old = env.new_page(db={'logs/' + UID: doc}, root=old)
    for tab in ('history', 'stats', 'today'):
        p_old.evaluate(f"plGoTab('{tab}')")
    no_errors(p_old, '예전 앱(정해 둔 부위가 든 문서)')
    # 예전 앱이 설정 화면에서 저장해도(나이만 바꿈) strParts 는 서버에 남아야 해요
    p_old.evaluate("plOpenSettings()")
    p_old.fill('#s-age', '41')
    p_old.evaluate("plSaveSettings()")
    settle(p_old)
    sv = server(p_old)
    eq(sv['settings'].get('age'), 41, '예전 앱이 저장한 나이')
    eq(sv['settings'].get('strParts'), mine, '예전 앱이 저장한 뒤에도 정해 둔 부위가 남아 있어야 합니다')
    no_errors(p_old, '예전 앱(설정 저장)')
    # 그 문서를 새 앱으로 다시 열면 같은 값이에요
    doc2 = p_old.evaluate("window.__fake.getDoc('logs/test-uid')")
    p_new2 = env.new_page(db={'logs/' + UID: doc2}, viewport=(390, 1800))
    p_new2.evaluate("plGoTab('stats')")
    p_new2.wait_for_timeout(120)
    eq(read_parts(p_new2)['rows'], r['rows'], '예전 앱을 거친 뒤 새 앱의 값')
    no_errors(p_new2, '새 앱(예전 앱을 거친 문서)')


@test('부위 정하기: 둘러보기 중에는 저장·지우기가 막히고, 불러오기에 실패한 동안에는 서버 목록을 덮어쓰지 않으며, 30개를 넘기지 않습니다')
def t_parts_assign_guards(env):
    # ① 둘러보기: 막고 안내, 서버·이 기기에 아무것도 쓰지 않아요(보기 방식도 저장 안 함)
    page = enter_demo(env)
    keys_before = page.evaluate(LS_KEYS)
    page.evaluate("PL_PARTS_UNK = ['덤벨 컬']; plOpenPartsEdit('u', 0); plPartsEditToggle('main', '위팔 앞')")
    page.evaluate("async () => { await plSavePartsEdit(); }")
    check('저장하지 않아요' in toast_text(page), '둘러보기에서 저장을 막았다는 안내가 없습니다: ' + toast_text(page))
    page.evaluate("document.getElementById('pl-toast').textContent = ''")
    page.evaluate("PL_PARTS_EDIT = {name:'덤벨 컬', main:['위팔 앞'], help:[], saved:true}")
    page.evaluate("async () => { await plDeletePartsEdit(); }")
    check('저장하지 않아요' in toast_text(page), '둘러보기에서 지우기를 막았다는 안내가 없습니다(저장 쪽 막기만으로 끝나면 안 됩니다): ' + toast_text(page))
    page.evaluate("plSetPartsView('radar'); plSetPartsView('daily')")
    eq((writes(page), page.evaluate("PL_PENDING.length"), page.evaluate("PL_SETTINGS.strParts || null")), (0, 0, None), '서버 쓰기·쌓인 변경·설정')
    eq(page.evaluate(LS_KEYS), keys_before, '이 기기 저장소의 키(보기 방식도 저장하면 안 됩니다)')
    no_errors(page, '둘러보기')
    page.context.close()
    # ② 불러오기에 실패한 동안: 화면의 '직접 정한 종목'이 비어 있어서 저장하면 서버 목록을 덮어써요 → 막아요
    server_list = [{'name': '케틀벨 스윙', 'main': ['엉덩이', '허벅지'], 'help': ['코어']}]
    db = {'logs/' + UID: make_doc(unk_recs(), [], dict(DEFAULT_SETTINGS, strParts=server_list))}
    page = env.new_page(db=db)
    before = page.evaluate("window.__fake.getDoc('logs/test-uid')")
    page.evaluate("window.__fake.resetLog(); window.__fake.failNext('get', 'unavailable', 1)")
    page.evaluate("plLoad()")
    page.wait_for_function("PL_LOAD_FAILED===true")
    page.evaluate("PL_PARTS_EDIT = {name:'덤벨 컬', main:['위팔 앞'], help:[], saved:false}")
    page.evaluate("async () => { await plSavePartsEdit(); }")
    check('불러오지 못해서' in toast_text(page), '불러오기 실패 중 저장을 막았다는 안내가 없습니다: ' + toast_text(page))
    page.evaluate("PL_PARTS_EDIT = {name:'케틀벨 스윙', main:['엉덩이','허벅지'], help:['코어'], saved:true}")
    page.evaluate("async () => { await plDeletePartsEdit(); }")
    page.wait_for_timeout(300)
    eq(writes(page), 0, '불러오기 실패 중 서버에 쓴 횟수')
    eq(page.evaluate("window.__fake.getDoc('logs/test-uid')"), before, '서버 문서')
    eq(page.evaluate("PL_PENDING.length"), 0, '쌓인 변경')
    page.errors = [e for e in page.errors if 'load failed' not in e]
    no_errors(page, '불러오기 실패')
    page.context.close()
    # ③ 30개 한도: 31번째는 저장하지 않고 안내, 이미 있는 종목을 고치는 것은 30개여도 돼요
    full = [{'name': 'X%02d' % i, 'main': ['위팔 앞'], 'help': []} for i in range(1, 31)]
    page = env.new_page(db={'logs/' + UID: make_doc(unk_recs(), [], dict(DEFAULT_SETTINGS, strParts=full))}, viewport=(390, 1800))
    page.evaluate("plGoTab('stats')")
    page.wait_for_timeout(120)
    page.evaluate("window.__fake.resetLog()")
    page.click('#pl-str-parts .parts-unk-list li button')
    page.click('#pl-parts-main [data-part="위팔 앞"]')
    page.click('#pl-parts-overlay .btn-primary')
    page.wait_for_timeout(200)
    check('30개까지' in toast_text(page), '한도 안내: ' + toast_text(page))
    check(overlay_open(page, 'pl-parts-overlay'), '한도에 걸리면 화면은 열려 있어야 합니다(고른 것을 잃지 않게)')
    eq((writes(page), page.evaluate("PL_PENDING.length")), (0, 0), '한도에 걸린 저장은 서버로 나가면 안 됩니다')
    page.click('#pl-parts-overlay .ov-close')
    page.click('#pl-str-parts .parts-how > summary')
    page.click('#pl-str-parts .parts-mine li:first-child button')
    eq(sheet_state(page)['name'], 'X01', '고치려는 종목')
    page.click('#pl-parts-main [data-part="코어"]')
    page.click('#pl-parts-main [data-part="위팔 앞"]')
    page.click('#pl-parts-overlay .btn-primary')
    settle(page)
    lst = server(page)['settings']['strParts']
    eq(len(lst), 30, '고친 뒤에도 30개')
    eq([x for x in lst if x['name'] == 'X01'], [{'name': 'X01', 'main': ['코어'], 'help': []}], '고친 종목')
    no_errors(page, '30개 한도')
    page.context.close()


def main_parts_recs():
    """일별·8각형 시험에서 같이 쓰는 기록(7일 안: 6일 전·4일 전·2일 전 근력, 7일 밖 스쿼트, 1일 전 유산소)."""
    return [str_rec(6, [('팔굽혀펴기', [20, 20, 10], '회')]),                                          # 50회 → 가슴 5 · 어깨 2.5 · 위팔 뒤 2.5
            str_rec(4, [('윗몸일으키기', [30, 30, 30], '회')]),                                       # 90회 → 코어 9
            str_rec(2, [('팔굽혀펴기', [20, 10], '회'), ('스쿼트', [20, 20, 20, 20], '회'), ('덤벨 컬', [5, 5], '회')]),   # 가슴 3 · 어깨 1.5 · 위팔 뒤 1.5 / 허벅지 8 · 엉덩이 4 / 덤벨 컬은 부위를 모름
            str_rec(8, [('스쿼트', [20] * 5, '회')]),                                                 # 7일 밖 → 세지 않음
            blank('w_1700000100001_h', iso(today_kst() - datetime.timedelta(days=1)), '훌라후프', 30)]   # 유산소 → 세지 않음


@test('직접 정한 부위 목록: 서버에 이상한 값이 들어 있어도 걸러서 쓰고(예전 이름은 새 이름으로 풀어 읽음), 글자는 그대로 보여 주며, 표에 있는 이름도 내가 정한 쪽이 먼저입니다')
def t_parts_clean_garbage(env):
    html_name = '<img src=x onerror="window.__xss=1">'
    junk = [None, 7, 'x', [], {}, {'name': ''}, {'name': '   ', 'main': ['위팔 앞']}, {'name': 'A', 'main': []}, {'name': 'A', 'main': ['목']},
            {'name': 'B1', 'main': ['위팔 앞', '위팔 앞', '없는부위'], 'help': ['위팔 앞', '어깨', '어깨', 7]},
            {'name': ' b 1 ', 'main': ['가슴']},                                      # B1과 같은 이름(띄어쓰기·대소문자 차이) → 뒤의 것은 버림
            {'name': '__proto__', 'main': ['코어']}, {'name': 'constructor', 'main': ['등']},
            {'name': html_name, 'main': ['하체'], 'help': 'not-a-list'},              # 예전 이름 '하체' → 엉덩이·허벅지
            {'name': 'Z' * 100, 'main': ['등'], 'help': None},
            {'name': 'H1', 'main': ['constructor', '__proto__', 'toString', 'hasOwnProperty', '팔']},     # 부위 이름 자리의 프로토타입 이름은 버리고 '팔'만 풀어 읽음
            {'name': 'L1', 'main': ['팔'], 'help': ['하체', '어깨']}]
    recs = [str_rec(2, [('__proto__', [10, 10], '회'), ('constructor', [10], '회'), (html_name, [5], '회'), ('스쿼트', [20, 20], '회')])]
    page = parts_page(env, recs, settings=dict(DEFAULT_SETTINGS, strParts=junk))
    res = page.evaluate("""(junk) => {
      const bad = [null, 7, 'x', {}, { length: 3 }, true, 'abc'].map(v => plCleanStrParts(v).length);
      const many = []; for(let i=0;i<40;i++) many.push({ name:'N'+i, main:['위팔 앞'] });
      return { cleaned: plCleanStrParts(junk), bad, many: plCleanStrParts(many).map(x => x.name), custom: plStrPartsOf('스쿼트') };
    }""", junk)
    eq(res['cleaned'], [{'name': 'B1', 'main': ['위팔 앞'], 'help': ['어깨']}, {'name': '__proto__', 'main': ['코어'], 'help': []},
                        {'name': 'constructor', 'main': ['등'], 'help': []}, {'name': html_name, 'main': ['엉덩이', '허벅지'], 'help': []},
                        {'name': 'Z' * 60, 'main': ['등'], 'help': []}, {'name': 'H1', 'main': ['위팔 앞', '위팔 뒤'], 'help': []},
                        {'name': 'L1', 'main': ['위팔 앞', '위팔 뒤'], 'help': ['어깨', '엉덩이', '허벅지']}], '걸러 낸 목록(이름은 60자까지, 겹치는 부위는 주로 쪽만, 예전 이름은 새 이름으로)')
    eq(res['bad'], [0] * 7, '목록이 아닌 값은 빈 목록으로')
    eq(res['many'], ['N%d' % i for i in range(30)], '30개까지만')
    # 화면: 이상한 값이 있어도 오류 없이 그려지고, 이름은 글자 그대로 보입니다
    page.wait_for_timeout(120)
    r = read_parts(page)
    eq(r['unk'], [], '정해 둔 이름(__proto__·constructor·HTML)은 모르는 종목이 아니어야 합니다')
    eq([(x['part'], x['val']) for x in r['rows'] if x['part'] in ('등', '코어', '엉덩이', '허벅지')],
       [('등', '1점'), ('코어', '2점'), ('엉덩이', '2.5점'), ('허벅지', '4.5점')],
       '정해 둔 부위로 센 점수(__proto__ 20회 = 코어 2, constructor 10회 = 등 1, HTML 이름 5회 = 엉덩이·허벅지 0.5씩 + 스쿼트 40회 = 허벅지 4·엉덩이 2)')
    check(any(html_name in m for m in r['mine']), '내가 정한 종목에 글자 그대로 나와야 합니다: ' + str(r['mine']))
    eq(r['imgs'], 0, '칸 안에 그림 요소가 생기면 안 됩니다')
    eq(page.evaluate("document.querySelectorAll('#pl-str-parts [onerror]').length"), 0, 'onerror 속성이 생기면 안 됩니다')
    eq(page.evaluate("window.__xss"), None, '이름 속 코드가 실행되면 안 됩니다')
    # 표에 있는 이름도 내가 정한 것이 먼저(서버에 그렇게 들어 있다면): 스쿼트를 코어로 정한 사람
    page.evaluate("PL_SETTINGS.strParts = [{name:'스쿼트', main:['코어'], help:[]}]")
    info = page.evaluate("plStrPartsOf('스쿼트')")
    eq((info['main'], info['custom']), (['코어'], True), '내가 정한 종목이 표보다 먼저')
    info = page.evaluate("plStrPartsOf('런지')")
    eq((info['main'], info.get('custom')), (['허벅지', '엉덩이'], None), '정하지 않은 종목은 표대로')
    no_errors(page, '이상한 strParts')
    page.context.close()


@test('이번 주 쓴 부위 예전 이름: 6부위 때 저장한 "팔"·"하체"는 읽을 때만 새 이름(위팔 앞·뒤 / 엉덩이·허벅지)으로 풀어 쓰고, 서버 값은 다음에 저장할 때까지 그대로이며, 저장하면 모두 새 이름이 됩니다')
def t_parts_legacy_names(env):
    legacy = [{'name': '덤벨 컬', 'main': ['팔'], 'help': ['어깨']},
              {'name': '케틀벨 스윙', 'main': ['하체'], 'help': ['코어', '등']},
              {'name': '푸시 프레스', 'main': ['어깨'], 'help': ['팔']}]
    recs = [str_rec(1, [('덤벨 컬', [10, 10], '회'), ('케틀벨 스윙', [10, 10, 10], '회'), ('푸시 프레스', [10], '회'), ('스쿼트', [10], '회')])]
    settings = dict(DEFAULT_SETTINGS, strParts=legacy)
    page = parts_page(env, recs, settings=settings)
    res = page.evaluate("""()=>({
      clean: plCleanStrParts(PL_SETTINGS.strParts),
      lists: [['팔'], ['하체'], ['팔', '하체', '가슴'], ['가슴', '가슴'], ['constructor', '__proto__', 'toString'], 'x', null, [7, null, {}], ['어깨', '가슴']].map(a => plPartList(a)),
      raw: JSON.stringify(PL_SETTINGS.strParts) })""")
    eq(res['clean'], [{'name': '덤벨 컬', 'main': ['위팔 앞', '위팔 뒤'], 'help': ['어깨']},
                      {'name': '케틀벨 스윙', 'main': ['엉덩이', '허벅지'], 'help': ['등', '코어']},
                      {'name': '푸시 프레스', 'main': ['어깨'], 'help': ['위팔 앞', '위팔 뒤']}], '예전 이름을 새 이름으로 풀어 읽은 목록(부위는 정해진 순서로)')
    eq(res['lists'], [['위팔 앞', '위팔 뒤'], ['엉덩이', '허벅지'], ['가슴', '위팔 앞', '위팔 뒤', '엉덩이', '허벅지'], ['가슴'], [], [], [], [], ['가슴', '어깨']], '부위 이름 풀기')
    eq(json.loads(res['raw']), legacy, '읽기만 했으니 화면 안의 설정 값 자체는 예전 이름 그대로여야 합니다(읽을 때만 풀어 씀)')
    r = read_parts(page)
    eq(rows_of(r), zero_rows(어깨='2점', 위팔_앞='2.5점', 위팔_뒤='2.5점', 등='1.5점', 코어='1.5점', 엉덩이='3.5점', 허벅지='4점'),
       '풀어 읽은 부위로 센 점수(덤벨 컬 20회 = 위팔 앞·뒤 2씩·어깨 1 / 케틀벨 30회 = 엉덩이·허벅지 3씩·등·코어 1.5씩 / 푸시 프레스 10회 = 어깨 1·위팔 0.5씩 / 스쿼트 10회)')
    eq(r['mine'][0].startswith('덤벨 컬 주로 위팔 앞·위팔 뒤 · 거드는 부위 어깨'), True, '"내가 정한 종목"에도 새 이름으로 보입니다: ' + str(r['mine']))
    eq(server(page)['settings'].get('strParts'), legacy, '서버 값은 보기만 해서는 바뀌지 않습니다')
    eq(writes(page), 0, '서버에 쓴 횟수')
    # 한 종목을 고쳐 저장하면 목록 전체가 새 이름으로 저장돼요(의미는 같음 → 점수도 그대로)
    page.click('#pl-str-parts .parts-how > summary')
    page.click('#pl-str-parts .parts-mine li:first-child button')
    s = sheet_state(page)
    eq((s['name'], s['main'], s['help']), ('덤벨 컬', ['위팔 앞', '위팔 뒤'], ['어깨']), '고치기 화면에는 새 이름으로 나옵니다')
    page.click('#pl-parts-overlay .btn-primary')
    settle(page)
    want = [{'name': '케틀벨 스윙', 'main': ['엉덩이', '허벅지'], 'help': ['등', '코어']},
            {'name': '푸시 프레스', 'main': ['어깨'], 'help': ['위팔 앞', '위팔 뒤']},
            {'name': '덤벨 컬', 'main': ['위팔 앞', '위팔 뒤'], 'help': ['어깨']}]
    sv = server(page)
    eq(sv['settings'].get('strParts'), want, '저장한 뒤 서버 목록(모두 새 이름, 고친 종목은 맨 뒤)')
    check('"팔"' not in sv['raw']['settingsJson'] and '"하체"' not in sv['raw']['settingsJson'], '서버 설정에 예전 이름이 남아 있으면 안 됩니다: ' + sv['raw']['settingsJson'][:200])
    eq(rows_of(read_parts(page)), rows_of(r), '저장해도 점수는 그대로여야 합니다')
    no_errors(page, '예전 이름')
    page.context.close()


@test('8각형 보기: 막대와 같은 값을 꼭짓점 거리로 그리고, 보기 방식(막대·8각형·일별)은 이 기기에만 저장하며, 눌러도 펼친 계산 기준·포커스가 유지됩니다')
def t_parts_radar(env):
    page = parts_page(env, main_parts_recs())
    bars = read_parts(page)
    eq(bars['view'], 'bars', '처음 보기 방식')
    eq(rows_of(bars), [('가슴', '8점 ✓'), ('어깨', '4점'), ('위팔 앞', '0점'), ('위팔 뒤', '4점'), ('등', '0점'), ('코어', '9점 ✓'), ('엉덩이', '4점'), ('허벅지', '8점 ✓')], '막대 값')
    btns = page.evaluate("Array.from(document.querySelectorAll('#pl-str-parts .parts-view button')).map(b => [b.textContent.trim(), b.dataset.view, b.getAttribute('aria-pressed'), b.classList.contains('sel')])")
    eq(btns, [['막대', 'bars', 'true', True], ['8각형', 'radar', 'false', False], ['일별', 'daily', 'false', False]], '보기 방식 단추(누른 것 표시)')
    eq(page.evaluate("localStorage.getItem('pl-parts-view')"), None, '보기만 해서는 저장하지 않습니다')
    page.evaluate("plSetPartsView('hexagon'); plSetPartsView('<b>'); plSetPartsView(null)")
    eq((read_parts(page)['view'], page.evaluate("localStorage.getItem('pl-parts-view')")), ('bars', None), '모르는 보기 방식 이름은 무시하고 저장도 안 합니다')
    # 계산 기준을 펼쳐 두고 8각형으로
    page.click('.parts-how > summary')
    page.click('#pl-str-parts button[data-view="radar"]')
    r = read_parts(page)
    eq((r['view'], r['radar'], r['daily'], len(r['rows'])), ('radar', True, False, 0), '8각형으로 바뀌고 막대는 사라집니다')
    check(r['howOpen'], '보기 방식을 바꿔도 펼친 계산 기준은 그대로여야 합니다')
    eq(page.evaluate("({v: document.activeElement.dataset.view, p: document.activeElement.getAttribute('aria-pressed')})"), {'v': 'radar', 'p': 'true'}, '눌렀던 단추에 포커스가 남아야 합니다')
    eq(page.evaluate("localStorage.getItem('pl-parts-view')"), 'radar', '이 기기에 저장')
    eq((writes(page), page.evaluate("PL_PENDING.length")), (0, 0), '서버에는 아무것도 보내지 않습니다')
    eq(r['sub'], '근력 기록 기준 · 최근 7일 · 10회 = 주로 쓰는 부위 1점, 거드는 부위 0.5점', '8각형에서도 점수 규칙 한 줄')
    eq(r['caps'], ['바깥쪽일수록 최근 7일에 그 부위를 많이 썼어요. 바깥 테두리는 5점이에요.'], '8각형 아래 글')
    # 모양: 꼭짓점 거리 = 합계 ÷ 5점(최대 1), 순서·방향은 위에서 시계 방향(가슴·어깨·위팔 앞·위팔 뒤·등·코어·엉덩이·허벅지), 가운데 (50, 50)
    g = page.evaluate("""()=>{
      const f = ([x, y]) => ({ r: Math.hypot(x - 50, y - 50) / 50, a: Math.round(Math.atan2(y - 50, x - 50) * 180 / Math.PI) });
      const pts = el => el.getAttribute('points').trim().split(/\\s+/).map(s => s.split(',').map(Number));
      const rings = Array.from(document.querySelectorAll('#pl-str-parts .pr-ring')).map(e => pts(e).map(f));
      const svg = document.querySelector('#pl-str-parts .pr-svg');
      return { area: pts(document.querySelector('#pl-str-parts .pr-area')).map(f),
               dots: Array.from(document.querySelectorAll('#pl-str-parts .pr-dot')).map(c => f([Number(c.getAttribute('cx')), Number(c.getAttribute('cy'))])),
               axes: document.querySelectorAll('#pl-str-parts .pr-axis').length,
               outer: rings[0], inner: rings[1], nRings: rings.length, texts: document.querySelectorAll('#pl-str-parts svg text').length,
               svgHidden: svg.getAttribute('aria-hidden'), vb: svg.getAttribute('viewBox') };
    }""")
    want_r = [1, 0.8, 0, 0.8, 0, 1, 0.8, 1]
    want_a = [-90, -45, 0, 45, 90, 135, 180, -135]
    for name, pts_ in (('값 다각형', g['area']), ('점', g['dots'])):
        eq(len(pts_), 8, name + ' 꼭짓점 수')
        for k, p in enumerate(pts_):
            check(abs(p['r'] - want_r[k]) < 0.01, f'{name} {PART_NAMES[k]}의 꼭짓점 거리가 {p["r"]:.3f}, 기대 {want_r[k]}')
            if want_r[k] > 0:
                d = ((p['a'] - want_a[k] + 540) % 360) - 180
                check(abs(d) <= 1, f'{name} {PART_NAMES[k]} 꼭짓점 방향이 {p["a"]}°, 기대 {want_a[k]}°')
    eq((g['nRings'], g['axes'], g['vb']), (2, 8, '0 0 100 100'), '기준 테두리 수(바깥 = 5점, 안쪽 = 2.5점)·축 8개·그림 크기')
    check(len(g['outer']) == 8 and all(abs(p['r'] - 1) < 0.01 for p in g['outer']) and all(abs(p['r'] - 0.5) < 0.01 for p in g['inner']), '바깥 테두리는 1, 안쪽은 0.5 거리여야 합니다')
    eq((g['texts'], g['svgHidden']), (0, 'true'), '그림 안에 글자(SVG text)를 두지 않고, 그림은 화면 읽기에서 숨깁니다')
    # 이름·값 글자는 HTML, 값은 막대와 같아요
    lbls = page.evaluate("Array.from(document.querySelectorAll('#pl-str-parts .pr-lbl')).map(l => [l.querySelector('b').textContent, l.querySelector('.nb').textContent.replace(/\\s+/g, ' ').trim()])")
    eq(lbls, [['가슴', '8점 ✓'], ['어깨', '4점'], ['위팔 앞', '0점'], ['위팔 뒤', '4점'], ['등', '0점'], ['코어', '9점 ✓'], ['엉덩이', '4점'], ['허벅지', '8점 ✓']], '꼭짓점 이름·값')
    say = page.evaluate("document.querySelector('#pl-str-parts .parts-radar').getAttribute('aria-label')")
    for x in bars['rows']:
        check(x['say'] in say, f'8각형 설명 글에 "{x["say"]}"가 있어야 합니다(막대의 화면 읽기 문장과 같은 말)')
    check('바깥 테두리는 5점이에요' in say and say.startswith('부위별로 최근 7일 점수를 8각형으로 나타낸 그림이에요.')
          and page.evaluate("document.querySelector('#pl-str-parts .parts-radar').getAttribute('role')") == 'img', '그림 설명(role=img)에 기준이 적혀 있어야 합니다')
    for w_ in PARTS_BANNED:
        check(w_ not in r['text'], f'판단하는 말("{w_}")을 쓰면 안 됩니다')
    # 각 이름표는 자기 꼭짓점에 가장 가까워요
    near = page.evaluate("""()=>{
      const svg = document.querySelector('#pl-str-parts .pr-svg'), ctm = svg.getScreenCTM();
      const verts = Array.from(document.querySelectorAll('#pl-str-parts .pr-ring'))[0].getAttribute('points').trim().split(/\\s+/).map(s => { const [x, y] = s.split(',').map(Number); const p = svg.createSVGPoint(); p.x = x; p.y = y; const q = p.matrixTransform(ctm); return [q.x, q.y]; });
      return Array.from(document.querySelectorAll('#pl-str-parts .pr-lbl')).map(l => { const b = l.getBoundingClientRect(), c = [(b.left + b.right) / 2, (b.top + b.bottom) / 2];
        const d = verts.map(v => Math.hypot(v[0] - c[0], v[1] - c[1])); return d.indexOf(Math.min(...d)); });
    }""")
    eq(near, [0, 1, 2, 3, 4, 5, 6, 7], '이름표가 가장 가까운 꼭짓점(번호)')
    # 일별로: 저장도 일별
    page.click('#pl-str-parts button[data-view="daily"]')
    r = read_parts(page)
    eq((r['view'], r['daily'], r['radar'], page.evaluate("localStorage.getItem('pl-parts-view')")), ('daily', True, False, 'daily'), '일별로 바뀌고 저장도 일별')
    check(r['howOpen'], '일별로 바꿔도 펼친 계산 기준은 그대로여야 합니다')
    eq(page.evaluate("document.activeElement.dataset.view"), 'daily', '눌렀던 단추에 포커스가 남아야 합니다')
    # 다시 열어도 일별, 이상한 저장값은 막대로(읽기만 하고 고쳐 쓰지 않음), 막대로 돌아가면 저장값도 바뀜
    page.reload(); wait_ready(page); page.evaluate("plGoTab('stats')"); page.wait_for_timeout(120)
    eq(read_parts(page)['view'], 'daily', '다시 열어도 고른 보기 방식')
    page.click('#pl-str-parts button[data-view="bars"]')
    eq((read_parts(page)['view'], page.evaluate("localStorage.getItem('pl-parts-view')")), ('bars', 'bars'), '막대로 돌아가면 저장값도 막대')
    page.evaluate("localStorage.setItem('pl-parts-view', 'junk<script>')")
    page.reload(); wait_ready(page); page.evaluate("plGoTab('stats')"); page.wait_for_timeout(120)
    eq((read_parts(page)['view'], page.evaluate("localStorage.getItem('pl-parts-view')")), ('bars', 'junk<script>'), '이상한 저장값은 막대로 보이고, 읽기만 합니다')
    page.evaluate("localStorage.setItem('pl-parts-view', 'hexagon')")     # 예전 6각형 시절의 값이 남아 있어도 막대
    page.reload(); wait_ready(page); page.evaluate("plGoTab('stats')"); page.wait_for_timeout(120)
    eq(read_parts(page)['view'], 'bars', '모르는 값("hexagon")도 막대')
    # 저장소를 못 쓰는 브라우저에서도 동작(저장만 건너뜀)
    page.evaluate("()=>{ Storage.prototype.setItem = function(){ throw new Error('quota') }; }")
    page.click('#pl-str-parts button[data-view="radar"]')
    eq(read_parts(page)['view'], 'radar', '저장이 막혀도 보기는 바뀝니다')
    page.click('#pl-str-parts button[data-view="daily"]')
    eq(read_parts(page)['view'], 'daily', '저장이 막혀도 일별로도 바뀝니다')
    no_errors(page, '8각형 보기')
    page.context.close()


@test('이번 주 쓴 부위 일별 표: 부위 8줄 × 최근 7일 칸에 그날 점수·합계·진하기가 맞게 나오고, 날짜를 누르면 그날 쓴 부위가 아래 글에 나오며(다시 누르면 처음 글), 저장하는 것은 없습니다')
def t_parts_daily(env):
    recs = main_parts_recs() + [str_rec(1, [('스쿼트', [4], '회')], n=5)]       # 1일 전 4회 = 허벅지 0.4 · 엉덩이 0.2 (가장 옅은 칸)
    page = parts_page(env, recs)
    table = dict((p[0], (p[1], p[2])) for p in page.evaluate("PL_STR_PARTS.map(p => [p.name, p.main, p.help])"))
    days = [iso(today_kst() - datetime.timedelta(days=i)) for i in range(6, -1, -1)]
    want = ref_parts(table, recs, days)
    eq(want['가슴'], ([5, 0, 0, 0, 3, 0, 0], 8), '독립 계산 자체의 점검(가슴)')
    eq(want['허벅지'], ([0, 0, 0, 0, 8, 0.4, 0], 8.4), '독립 계산 자체의 점검(허벅지)')
    w0 = writes(page)
    page.click('#pl-str-parts button[data-view="daily"]')
    DAILY_JS = """()=>{
      const w = document.getElementById('pl-str-parts'), g = w.querySelector('.pd-grid');
      const txt = e => e.textContent.replace(/\\s+/g, ' ').trim();
      const lvl = c => ((c.className.match(/\\bl([1-4])\\b/) || [])[1]) || '';
      return { has: !!g, hidden: g ? g.getAttribute('aria-hidden') : null,
        heads: Array.from(g.querySelectorAll('.pd-h[data-d]')).map(h => ({ wd: txt(h.querySelector('.pd-wd')), dt: txt(h.querySelector('.pd-dt')), today: h.classList.contains('today'), d: h.dataset.d })),
        sum: txt(g.querySelector('.pd-sum')), corner: g.querySelectorAll('.pd-corner').length,
        rows: Array.from(g.querySelectorAll('.pd-row')).map(r => ({ name: txt(r.querySelector('.pd-n')),
          cells: Array.from(r.querySelectorAll('.pd-c')).map(c => ({ t: txt(c), l: lvl(c), d: c.dataset.d })),
          total: txt(r.querySelector('.pd-t')), z: r.querySelector('.pd-t').classList.contains('z'), o: r.style.getPropertyValue('--o') })),
        label: (w.querySelector('.parts-daily [role=img]') || { getAttribute(){ return null } }).getAttribute('aria-label'),
        cap: txt(w.querySelector('.pd-cap')), sel: Array.from(g.querySelectorAll('.sel')).map(e => e.className.split(' ').filter(c => c !== 'sel').join('.') + '#' + (e.dataset.d || '')),
        view: (w.querySelector('.parts-view button.sel') || { getAttribute(){ return null } }).getAttribute('data-view'),
        bars: w.querySelectorAll('.part-row').length, radar: w.querySelectorAll('.parts-radar').length };
    }"""
    d = page.evaluate(DAILY_JS)
    check(d['has'], '일별 표가 없습니다')
    eq((d['view'], d['bars'], d['radar'], d['hidden']), ('daily', 0, 0, 'true'), '일별 보기(막대·8각형은 사라지고, 보이는 표는 화면 읽기에서 숨김)')
    wd = ['일', '월', '화', '수', '목', '금', '토']                      # 자바스크립트 getDay() 순서(일요일 = 0)
    dts = [today_kst() - datetime.timedelta(days=i) for i in range(6, -1, -1)]
    eq([(h['wd'], h['dt']) for h in d['heads']], [(wd[(x.weekday() + 1) % 7], str(x.day)) for x in dts], '날짜 머리글(요일·일, 오래된 날부터 오늘까지)')
    eq([h['today'] for h in d['heads']], [False] * 6 + [True], '오늘 표시')
    eq([h['d'] for h in d['heads']], [str(i) for i in range(7)], '머리글 번호')
    eq((d['sum'], d['corner']), ('합계', 1), '맨 오른쪽 머리글·왼쪽 빈 칸')
    eq([r['name'] for r in d['rows']], PART_NAMES, '부위 순서')
    eq([r['o'].strip() for r in d['rows']], [str(i) for i in range(1, 9)], '줄 순서 번호(좁은 배치에서 쓰는 값)')

    def fmt(v):
        return '%g' % v

    def level(v):
        return '' if v <= 0 else '1' if v < 1 else '2' if v < 2 else '3' if v < 3 else '4'
    for row in d['rows']:
        cells, total = want[row['name']]
        eq([c['t'] for c in row['cells']], [fmt(v) if v > 0 else '' for v in cells], f'{row["name"]} 하루 점수 칸')
        eq([c['l'] for c in row['cells']], [level(v) for v in cells], f'{row["name"]} 칸의 진하기(1점 미만·2점 미만·3점 미만·3점 이상)')
        eq([c['d'] for c in row['cells']], [str(i) for i in range(7)], f'{row["name"]} 칸 번호')
        eq(row['total'], fmt(total) + (' ✓' if total >= 5 else ''), f'{row["name"]} 합계')
        eq(row['z'], total == 0, f'{row["name"]} 합계가 0이면 옅은 글자')
        check(abs(total - round(sum(cells), 1)) < 1e-9, f'{row["name"]} 합계가 보이는 하루 점수의 합과 다릅니다')
    eq([(r['name'], r['total']) for r in d['rows']][:3], [('가슴', '8 ✓'), ('어깨', '4'), ('위팔 앞', '0')], '합계 줄(앞 3줄)')
    levels = sorted(set(c['l'] for r in d['rows'] for c in r['cells']))
    eq(levels, ['', '1', '2', '3', '4'], '시험 자료에 네 가지 진하기가 모두 들어 있어야 합니다(그래야 색 시험이 의미 있음)')
    # 화면 읽기: 표 전체를 한 문장으로
    lab = d['label']
    check(lab.startswith('부위별로 최근 7일 하루 점수예요. '), '그림 설명 머리: ' + str(lab)[:60])
    for p in PART_NAMES:
        cells, total = want[p]
        used = ', '.join(f'{day_label(6 - i)} {fmt(v)}점' for i, v in enumerate(cells) if v > 0)
        piece = f'{p}: 합계 {fmt(total)}점({used})' + (', 꽉 찬 5점을 채웠어요' if total >= 5 else '') + '.' if total > 0 else f'{p}: 0점.'
        check(piece in lab, f'화면 읽기 문장에 "{piece}"가 있어야 합니다: {lab[:200]}')
    eq(d['cap'], '칸의 숫자는 그날 쌓인 점수예요(합계가 5점이 되면 ✓). 날짜를 누르면 그날 쓴 부위가 나와요.', '표 아래 글(처음)')
    eq(d['sel'], [], '처음에는 골라진 날이 없습니다')
    eq(page.evaluate("localStorage.getItem('pl-parts-view')"), 'daily', '보기 방식은 이 기기에 저장')
    # 날짜 머리글을 누르면: 그날 머리글·칸이 골라지고 아래 글이 그날 쓴 부위로(안쪽 글자를 눌러도 같음)
    def said(i):
        items = [f'{p} {fmt(want[p][0][i])}점' for p in PART_NAMES if want[p][0][i] > 0]
        return f'{day_label(6 - i)}: ' + (' · '.join(items) if items else '쓴 부위 없음')
    page.click('#pl-str-parts .pd-h[data-d="4"] .pd-dt')
    d = page.evaluate(DAILY_JS)
    eq(d['cap'], said(4), '4번째 날(2일 전) 글')
    check('가슴 3점 · 어깨 1.5점 · 위팔 뒤 1.5점 · 엉덩이 4점 · 허벅지 8점' in d['cap'], '2일 전 내용이 부위 순서대로 나와야 합니다: ' + d['cap'])
    sel = page.evaluate("Array.from(document.querySelectorAll('#pl-str-parts .pd-grid .sel')).map(e => [e.classList.contains('pd-h') ? 'h' : e.classList.contains('pd-c') ? 'c' : '?', e.dataset.d])")
    eq(sorted(sel), sorted([['h', '4']] + [['c', '4']] * 8), '골라진 곳(머리글 1 + 그날 칸 8)')
    # 같은 날을 다시 누르면 처음 상태
    page.click('#pl-str-parts .pd-h[data-d="4"]')
    d = page.evaluate(DAILY_JS)
    eq((d['cap'], d['sel']), ('칸의 숫자는 그날 쌓인 점수예요(합계가 5점이 되면 ✓). 날짜를 누르면 그날 쓴 부위가 나와요.', []), '같은 날을 다시 누르면 처음 글·선택 해제')
    # 칸을 눌러도 그 날짜(아무것도 안 쓴 칸이어도), 다른 날을 누르면 옮겨 감
    page.click('#pl-str-parts .pd-row:nth-of-type(5) .pd-c[data-d="0"]')      # 등 줄의 6일 전 칸(빈 칸)
    d = page.evaluate(DAILY_JS)
    eq(d['cap'], said(0), '빈 칸을 눌러도 그 날짜의 글')
    page.click('#pl-str-parts .pd-h[data-d="1"]')
    d = page.evaluate(DAILY_JS)
    eq((d['cap'], d['sel'].count('pd-h#1'), len([s for s in d['sel'] if s.endswith('#0')])), (said(1), 1, 0), '다른 날을 누르면 옮겨 가고, 전에 고른 날은 풀립니다')
    check(d['cap'].endswith('쓴 부위 없음'), '쓴 부위가 없는 날: ' + d['cap'])
    # 이름·합계·'합계' 머리글·빈 자리를 눌러도 아무 일도 없음(고른 날 그대로)
    for sel_ in ('.pd-row:nth-of-type(1) .pd-n', '.pd-row:nth-of-type(1) .pd-t', '.pd-sum', '.pd-corner'):
        page.click('#pl-str-parts .pd-grid ' + sel_, force=True)
        d2 = page.evaluate(DAILY_JS)
        eq((d2['cap'], d2['sel']), (d['cap'], d['sel']), f'{sel_}를 눌러도 그대로여야 합니다')
    # 오늘(6번째) 머리글: 1일 전(5번째)의 허벅지 0.4·엉덩이 0.2는 5번째 날 글에 소수로
    page.click('#pl-str-parts .pd-h[data-d="5"]')
    eq(page.evaluate(DAILY_JS)['cap'], said(5), '1일 전(스쿼트 4회) 글')
    check('엉덩이 0.2점 · 허벅지 0.4점' in page.evaluate(DAILY_JS)['cap'], '소수 점수 글: ' + page.evaluate(DAILY_JS)['cap'])
    # 보기를 바꿨다 돌아오면 고른 날은 풀리고, 펼친 계산 기준은 그대로
    page.click('.parts-how > summary')
    page.click('#pl-str-parts button[data-view="bars"]')
    page.click('#pl-str-parts button[data-view="daily"]')
    d = page.evaluate(DAILY_JS)
    eq((d['sel'], d['cap'].startswith('칸의 숫자는')), ([], True), '다시 그리면 고른 날이 풀립니다')
    check(read_parts(page)['howOpen'], '보기를 바꿔도 펼친 계산 기준이 닫히면 안 됩니다')
    # 저장하는 것은 없어요
    eq(writes(page), w0, '서버에 쓴 횟수')
    eq(page.evaluate("PL_PENDING.length"), 0, '보내지 못한 변경')
    r = read_parts(page)
    for w_ in PARTS_BANNED:
        check(w_ not in r['text'], f'판단하는 말("{w_}")을 쓰면 안 됩니다')
    # 기간 단추(월 보기·달 넘기기)와 상관없이 늘 '오늘 기준 최근 7일'
    before = page.evaluate(DAILY_JS)['rows']
    page.click('button[data-period="month"]')
    page.wait_for_timeout(80)
    eq(page.evaluate(DAILY_JS)['rows'], before, '월 보기에서도 같은 값(늘 오늘 기준 최근 7일)')
    no_errors(page, '일별 표')
    page.context.close()


@test('이번 주 쓴 부위 일별 표: 폭 390·375·320, 어두운 화면, 큰 글자에서 넘치거나 겹치지 않고(좁으면 두 줄 배치·안 들어가는 숫자는 숨김), 칸 숫자·머리글·합계 글자가 대비 4.5:1 이상입니다')
def t_parts_daily_layout(env):
    recs = main_parts_recs() + [str_rec(1, [('스쿼트', [4], '회')], n=5), str_rec(3, [('스쿼트', [50, 50, 25], '회')], n=6)]     # 3일 전 125회 = 허벅지 12.5 (네 글자 숫자)
    geo = """()=>{
      const card = document.querySelector('#pl-str-parts .chart-card'), c = card.getBoundingClientRect();
      const g = document.querySelector('#pl-str-parts .pd-grid'), gr = g.getBoundingClientRect();
      const inter = (a, b) => a.right > b.left + 1 && a.left < b.right - 1 && a.bottom > b.top + 1 && a.top < b.bottom - 1;
      const shown = e => getComputedStyle(e).display !== 'none';
      const bad = [], compact = g.classList.contains('compact');
      const cells = Array.from(g.querySelectorAll('.pd-c')), names = Array.from(g.querySelectorAll('.pd-n')), tots = Array.from(g.querySelectorAll('.pd-t')), heads = Array.from(g.querySelectorAll('.pd-h')).filter(shown);
      const all = [].concat(cells, names, tots, heads);
      all.forEach(e => { const r = e.getBoundingClientRect(), t = (e.textContent || '').trim().slice(0, 8);
        if(r.width <= 0 || r.height <= 0) bad.push('크기가 없는 칸: ' + t);
        if(r.left < c.left - 1 || r.right > c.right + 1) bad.push('카드 밖으로 나감: ' + t + ' ' + Math.round(r.left) + '~' + Math.round(r.right)); });
      for(let i = 0; i < all.length; i++) for(let j = i + 1; j < all.length; j++){
        if(inter(all[i].getBoundingClientRect(), all[j].getBoundingClientRect())) bad.push('겹침: ' + all[i].textContent.trim().slice(0, 6) + ' / ' + all[j].textContent.trim().slice(0, 6)); }
      let nonum = 0, fitFail = 0;
      cells.forEach(e => { const s = e.querySelector('span'); if(!s) return;
        if(e.classList.contains('nonum')) { nonum++; if(getComputedStyle(s).visibility !== 'hidden') bad.push('숨기기로 한 숫자가 보입니다: ' + s.textContent); return; }
        if(s.offsetWidth > e.clientWidth + 1) fitFail++; });
      if(fitFail) bad.push('칸보다 넓은 숫자가 ' + fitFail + '개 보입니다');
      names.forEach(n => { if(n.scrollWidth > n.clientWidth + 1) bad.push('이름이 잘림: ' + n.textContent); });
      tots.forEach(n => { if(n.scrollWidth > n.clientWidth + 1) bad.push('합계가 잘림: ' + n.textContent); });
      heads.forEach(h => { ['.pd-wd', '.pd-dt'].forEach(q => { const e = h.querySelector(q); if(e && shown(e) && e.offsetWidth > h.clientWidth + 1) bad.push('머리글 글자가 칸보다 넓음: ' + h.textContent.trim()); }); });
      const nodate = heads.filter(h => h.classList.contains('nodate')).length;
      // 줄 순서: 이름 위치가 위에서 아래로 차례대로
      let prev = -1; names.forEach(n => { const t = n.getBoundingClientRect().top; if(t <= prev) bad.push('줄 순서가 뒤집힘: ' + n.textContent); prev = t; });
      if(compact){
        if(shown(g.querySelector('.pd-corner')) || shown(g.querySelector('.pd-sum'))) bad.push('좁은 배치인데 빈 칸·합계 머리글이 보입니다');
        Array.from(g.querySelectorAll('.pd-row')).forEach(r => { const n = r.querySelector('.pd-n').getBoundingClientRect(), t = r.querySelector('.pd-t').getBoundingClientRect(), cs = Array.from(r.querySelectorAll('.pd-c')).map(x => x.getBoundingClientRect());
          if(Math.abs(n.top - t.top) > 3) bad.push('이름과 합계가 한 줄이 아님: ' + r.querySelector('.pd-n').textContent);
          if(cs.some(b => b.top < n.bottom - 1)) bad.push('칸이 이름보다 위에 있음: ' + r.querySelector('.pd-n').textContent);
          const tops = cs.map(b => Math.round(b.top)); if(new Set(tops).size !== 1) bad.push('칸 7개가 한 줄이 아님: ' + r.querySelector('.pd-n').textContent); });
      } else {
        const hd = heads[0].getBoundingClientRect();
        Array.from(g.querySelectorAll('.pd-row')).forEach(r => { const n = r.querySelector('.pd-n').getBoundingClientRect(), cs = Array.from(r.querySelectorAll('.pd-c')).map(x => x.getBoundingClientRect()), t = r.querySelector('.pd-t').getBoundingClientRect();
          if(!(n.right <= cs[0].left + 1 && cs[6].right <= t.left + 1)) bad.push('이름·칸·합계 순서가 아님: ' + r.querySelector('.pd-n').textContent);
          if(new Set(cs.map(b => Math.round(b.top))).size !== 1) bad.push('칸 7개가 한 줄이 아님: ' + r.querySelector('.pd-n').textContent);
          if(cs[0].top < hd.bottom - 1) bad.push('칸이 머리글보다 위에 있음'); });
      }
      const minCell = Math.min.apply(null, cells.map(e => e.getBoundingClientRect().width));
      return { bad, compact, nonum, nodate, minCell, gridOverflow: g.scrollWidth > g.clientWidth + 1, cardOverflow: card.scrollWidth > card.clientWidth + 1, gridW: gr.width,
               fs: parseFloat(getComputedStyle(cells[0]).fontSize) };
    }"""
    contrast = """()=>{
      const parse = s => { const m = s.match(/rgba?\\(([^)]+)\\)/); const p = m[1].split(/[ ,\\/]+/).filter(Boolean).map(Number); return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1]; };
      const lin = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
      const lum = c => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
      const cr = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
      const effBg = el => { let e = el; while(e){ const b = parse(getComputedStyle(e).backgroundColor); if(b[3] > 0.99) return b.slice(0, 3); e = e.parentElement; } return [255, 255, 255]; };
      const out = {}, root = document.querySelector('#pl-str-parts');
      ['l1', 'l2', 'l3', 'l4'].forEach(k => {
        const c = root.querySelector('.pd-c.' + k + ' > span'); if(!c) { out['칸 ' + k] = null; return; }
        const cell = c.parentElement, bg = parse(getComputedStyle(cell).backgroundColor), pb = getComputedStyle(cell, '::before'), op = parseFloat(pb.opacity), ov = parse(pb.backgroundColor);
        const mix = [0, 1, 2].map(i => bg[i] * (1 - op) + ov[i] * op);
        out['칸 ' + k] = cr(parse(getComputedStyle(c).color), mix);
      });
      [['이름', '.pd-n'], ['머리글', '.pd-h[data-d]:not(.today)'], ['오늘 머리글', '.pd-h.today'], ['합계', '.pd-t:not(.z)'], ['0점 합계', '.pd-t.z'], ['표 아래 글', '.pd-cap']].forEach(a => {
        const e = root.querySelector(a[1]); if(!e) { out[a[0]] = null; return; }
        out[a[0]] = cr(parse(getComputedStyle(e).color), effBg(e));
      });
      return out;
    }"""
    seen = {'compact': set(), 'nonum': 0}
    for vw, dark, big in ((390, False, None), (375, False, '23px'), (320, False, None), (320, True, '26px'), (390, True, None)):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = parts_page(env, recs, viewport=(vw, 1500), dark=dark, big=big)
        page.click('#pl-str-parts button[data-view="daily"]')
        page.evaluate("document.getElementById('pl-str-parts').scrollIntoView({block:'start'})")
        page.wait_for_timeout(80)
        audit(page, '#scr-stats', label + ' 일별')
        g = page.evaluate(geo)
        check(not g['bad'], f'{label}: ' + '; '.join(g['bad'][:5]))
        check(not g['gridOverflow'] and not g['cardOverflow'], f'{label}: 표가 카드 안에서 가로로 넘칩니다')
        check(g['minCell'] >= 16, f'{label}: 칸이 너무 좁습니다 {g["minCell"]:.1f}px')
        seen['compact'].add((vw, bool(big), g['compact']))
        seen['nonum'] += g['nonum']
        # 글자가 커지고 칸이 좁을수록 좁은 배치로 바뀌어야 하고, 넓고 기본 글자면 한 줄 배치
        if vw == 390 and not big:
            check(not g['compact'] and g['nonum'] == 0, f'{label}: 넓은 화면·기본 글자에서는 한 줄 배치(숫자 숨김 없음)여야 합니다 {g["compact"]} {g["nonum"]}')
        if big:
            check(g['compact'], f'{label}: 큰 글자·좁은 화면에서는 두 줄 배치여야 합니다(칸 {g["minCell"]:.1f}px, 글자 {g["fs"]:.1f}px)')
        # 글자 대비(4.5:1)
        cr = page.evaluate(contrast)
        low = {k: round(v, 2) for k, v in cr.items() if v is not None and v < 4.5}
        check(not low, f'{label}: 글자 대비가 4.5:1보다 낮습니다 {low}')
        check(all(cr.get(k) is not None for k in ('칸 l1', '칸 l2', '칸 l3', '칸 l4', '이름', '머리글', '오늘 머리글', '합계', '0점 합계', '표 아래 글')), f'{label}: 대비를 잰 항목이 빠졌습니다 {cr}')
        shot(page, f'parts-daily-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        # 날짜를 눌러 글이 길어져도 넘치지 않음
        page.click('#pl-str-parts .pd-h[data-d="4"]')
        audit(page, '#scr-stats', label + ' 일별(날짜 고름)')
        g2 = page.evaluate(geo)
        check(not g2['bad'] and not g2['gridOverflow'], f'{label} 날짜를 고른 뒤: ' + '; '.join(g2['bad'][:4]))
        cap = page.evaluate("(()=>{const c=document.querySelector('#pl-str-parts .pd-cap'); return { over: c.scrollWidth > c.clientWidth + 1, right: c.getBoundingClientRect().right, card: document.querySelector('#pl-str-parts .chart-card').getBoundingClientRect().right }})()")
        check(not cap['over'] and cap['right'] <= cap['card'] + 1, f'{label}: 아래 글이 카드 밖으로 나갑니다 {cap}')
        # 큰 글자·어두운 화면에서 다른 보기로 갔다 와도 같은 모양
        page.click('#pl-str-parts button[data-view="radar"]')
        page.click('#pl-str-parts button[data-view="daily"]')
        g3 = page.evaluate(geo)
        check(not g3['bad'] and g3['compact'] == g['compact'], f'{label}: 다른 보기에 갔다 돌아온 뒤 모양이 달라졌습니다 {g3["bad"][:3]} {g3["compact"]} / {g["compact"]}')
        no_errors(page, label)
        page.context.close()
    check(seen['nonum'] >= 1, '가장 좁은 화면·가장 큰 글자에서 "안 들어가는 숫자를 숨기는 길"이 한 번은 쓰여야 합니다(시험 자료의 12.5): ' + str(seen))


@test('8각형·부위 정하기·직접 정한 종목 줄: 폭 390·375·320, 어두운 화면, 큰 글자에서 글자가 겹치거나 넘치지 않고 누르는 곳이 44px 이상입니다')
def t_parts_layout_radar_sheet(env):
    long_nm = '가짜로 아주 길게 지어 본 직접 입력 종목 이름입니다'
    recs = [str_rec(6, [('팔굽혀펴기', [20, 20, 10], '회')]), str_rec(4, [('윗몸일으키기', [30, 30, 30], '회')]),
            str_rec(2, [('팔굽혀펴기', [20, 10], '회'), ('스쿼트', [20, 20, 20, 20], '회'), (long_nm, [5, 5], '회'), ('덤벨 컬', [5], '회')])]
    settings = dict(DEFAULT_SETTINGS, strParts=[{'name': '내가 아주 길게 정해 본 종목 이름입니다', 'main': ['가슴', '어깨'], 'help': ['위팔 앞', '코어', '등']}])
    geo = """()=>{
      const card = document.querySelector('#pl-str-parts .chart-card'), c = card.getBoundingClientRect();
      const inter = (a, b) => a.right > b.left + 1 && a.left < b.right - 1 && a.bottom > b.top + 1 && a.top < b.bottom - 1;
      const bad = [], L = Array.from(document.querySelectorAll('#pl-str-parts .pr-lbl')), S = document.querySelector('#pl-str-parts .pr-svg');
      const sr = S ? S.getBoundingClientRect() : null;
      L.forEach((a, i) => {
        const ra = a.getBoundingClientRect(), nm = a.querySelector('b').textContent;
        if(ra.left < c.left - 1 || ra.right > c.right + 1) bad.push(nm + ': 카드 밖으로 나갑니다');
        if(sr && inter(ra, sr)) bad.push(nm + ': 그림과 겹칩니다');
        L.slice(i + 1).forEach(b => { if(inter(ra, b.getBoundingClientRect())) bad.push(nm + ': ' + b.querySelector('b').textContent + '과 겹칩니다'); });
        if(a.scrollWidth > a.clientWidth + 1) bad.push(nm + ': 글자가 칸보다 깁니다');
      });
      document.querySelectorAll('#pl-str-parts .parts-unk-list li, #pl-str-parts .parts-mine li').forEach(li => {
        const kids = Array.from(li.children).map(e => e.getBoundingClientRect()), r = li.getBoundingClientRect();
        if(kids.length > 1 && inter(kids[0], kids[1])) bad.push('줄 안의 이름과 단추가 겹칩니다: ' + li.textContent.slice(0, 12));
        if(r.left < c.left - 1 || r.right > c.right + 1) bad.push('줄이 카드 밖으로 나갑니다: ' + li.textContent.slice(0, 12));
      });
      const seg = document.querySelector('#pl-str-parts .parts-view'), sb = seg ? Array.from(seg.querySelectorAll('button')).map(b => b.getBoundingClientRect()) : [];
      sb.forEach((b, i) => { if(b.right > c.right + 1 || b.left < c.left - 1) bad.push('보기 단추가 카드 밖으로 나갑니다'); sb.slice(i + 1).forEach(o => { if(inter(b, o)) bad.push('보기 단추끼리 겹칩니다'); }); });
      return { bad, cardOverflow: card.scrollWidth > card.clientWidth + 1, svgW: sr ? sr.width : 0, ratio: sr ? sr.width / sr.height : 0, labels: L.length, segBtns: sb.length };
    }"""
    for vw, dark, big in ((390, False, None), (375, False, '23px'), (320, False, None), (320, True, '26px'), (390, True, None)):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = parts_page(env, recs, viewport=(vw, 1500), dark=dark, big=big, settings=settings)
        page.evaluate("plSetPartsView('radar')")
        page.evaluate("document.querySelector('#pl-str-parts .parts-how').open = true")
        page.evaluate("document.getElementById('pl-str-parts').scrollIntoView({block:'start'})")
        page.wait_for_timeout(60)
        audit(page, '#scr-stats', label + ' 8각형')
        g = page.evaluate(geo)
        check(not g['bad'], f'{label}: ' + '; '.join(g['bad'][:4]))
        check(not g['cardOverflow'], f'{label}: 카드 안에서 가로로 넘칩니다')
        eq((g['labels'], g['segBtns']), (8, 3), '8각형 이름표 수·보기 단추 수')
        check(g['svgW'] >= 80 and abs(g['ratio'] - 1) < 0.02, f'{label}: 8각형 그림이 너무 작거나 찌그러졌습니다 너비 {g["svgW"]:.0f}px 비율 {g["ratio"]:.3f}')
        shot(page, f'parts-radar-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.evaluate("plSetPartsView('bars')")
        page.evaluate("document.getElementById('pl-str-parts').scrollIntoView({block:'start'})")
        audit(page, '#scr-stats', label + ' 막대')
        g = page.evaluate(geo)
        eq(g['labels'], 0, '막대 보기에는 8각형 이름표가 없어야 합니다')
        check(not g['bad'] and not g['cardOverflow'], f'{label} 막대: ' + '; '.join(g['bad'][:4]))
        # 부위 정하기 화면(칩 16개)
        page.click('#pl-str-parts .parts-unk-list li:first-child button')
        page.wait_for_timeout(60)
        audit(page, '#pl-parts-overlay', label + ' 부위 정하기')
        eq(sheet_state(page)['chips'], 16, '부위 정하기 칩 수(주로 8 + 거드는 8)')
        sg = page.evaluate("""()=>{
          const o = document.getElementById('pl-parts-overlay'), n = document.getElementById('pl-parts-name'), bad = [];
          if(o.scrollWidth > o.clientWidth + 1) bad.push('화면이 가로로 넘칩니다');
          if(n.scrollWidth > n.clientWidth + 1) bad.push('종목 이름이 칸보다 깁니다');
          document.querySelectorAll('#pl-parts-main .chip, #pl-parts-help .chip').forEach(b => { const r = b.getBoundingClientRect(); if(r.height < 43.5 || r.width < 43.5) bad.push(b.textContent + ' ' + Math.round(r.width) + 'x' + Math.round(r.height)); if(r.right > window.innerWidth + 1) bad.push(b.textContent + ' 화면 밖'); });
          const sv = document.querySelector('#pl-parts-overlay .btn-primary').getBoundingClientRect();
          if(sv.right > window.innerWidth + 1 || sv.left < -1) bad.push('저장 단추가 화면 밖입니다');
          return bad; }""")
        check(not sg, f'{label} 부위 정하기: ' + '; '.join(sg[:4]))
        shot(page, f'parts-sheet-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.click('#pl-parts-overlay .ov-close')
        check(not overlay_open(page, 'pl-parts-overlay'), f'{label}: × 를 누르면 닫혀야 합니다')
        no_errors(page, label)
        page.context.close()


@test('몸 변화 그래프 아래 날짜: 처음 날짜에 연도가 붙어 길어져도 가장 좁은 화면·큰 글자에서 화면 밖으로 나가지 않습니다(새해 첫날 시험이 찾아낸 문제)')
def t_chart_dates_with_year(env):
    t = today_kst()
    # 가장 오래된 기록이 420일 전이라 언제 돌려도 '작년 이전' → 처음 날짜가 "2025년 …"처럼 길어집니다
    body = [{'id': 'y%d' % i, 'date': iso(t - datetime.timedelta(days=i)), 'weight': round(70.0 + i * 0.01, 2),
             'waist': 80.0 if i % 60 == 0 else None, 'restingHr': 60 + i % 3} for i in range(0, 421, 3)]
    db = {'logs/' + UID: make_doc(make_records(30), body)}
    for vw, dark, big in ((320, True, '26px'), (320, False, '26px'), (375, False, '23px'), (390, False, None)):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = env.new_page(db=db, viewport=(vw, 900), dark=dark)
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        page.evaluate("plGoTab('stats')")
        page.click('#pl-body-range button[data-range="all"]')
        page.wait_for_timeout(100)
        firsts = page.evaluate("Array.from(document.querySelectorAll('#pl-weight-trend-chart .chart-dates span:first-child, #pl-waist-trend-chart .chart-dates span:first-child, #pl-hr-trend-chart .chart-dates span:first-child')).map(e=>e.textContent)")
        eq(len(firsts), 3, '날짜 줄이 있는 몸 변화 그래프 수')
        check(all('년' in f for f in firsts), f'시험 전제: 처음 날짜에 연도가 붙어야 합니다: {firsts}')
        page.evaluate("document.getElementById('pl-weight-trend-chart').scrollIntoView({block:'start'})")
        audit(page, '#scr-stats', label)
        # 두 줄로 나뉘어도 오른쪽(오늘) 날짜는 오른쪽 끝에 붙어 있어야 합니다
        ok = page.evaluate("""()=>Array.from(document.querySelectorAll('.chart-dates')).every(row => {
            const a = row.children[0].getBoundingClientRect(), b = row.children[1].getBoundingClientRect(), r = row.getBoundingClientRect();
            return Math.abs(b.right - r.right) <= 1 && (b.left >= a.right - 1 || b.top >= a.bottom - 1); })""")
        check(ok, f'{label}: 오른쪽 날짜가 오른쪽 끝에 붙어 있고 왼쪽 날짜와 겹치지 않아야 합니다')
        shot(page, f'chart-dates-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        no_errors(page, label)
        page.context.close()


# ════════════════════════════════════════════════════════════════════════════
# 5-3. 근력 1단계(2027-01-01): 날 수 문구 · 종목별 하루 합계 블록 쌓기 · 오늘 기록에 이어서 쓰기
# ════════════════════════════════════════════════════════════════════════════
def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def day_label(days_ago):
    d = today_kst() - datetime.timedelta(days=days_ago)
    return f'{d.month}월 {d.day}일'


@test('근력 문구: "최근 7일 중 N일 (목표 2일)"·"n월에 N일"로 날 수를 알리고(같은 날 여러 번은 1일), 오늘 화면·저장 알림·설정 글·공유 그림도 같은 말입니다')
def t_str_week_labels(env):
    t = today_kst()
    recs = [str_rec(0, [('팔굽혀펴기', [10], '회')], 1), str_rec(0, [('팔굽혀펴기', [10], '회')], 2),      # 같은 날 두 번 → 1일
            str_rec(2, [('윗몸일으키기', [10], '회')], 3), str_rec(9, [('스쿼트', [10], '회')], 4)]         # 9일 전은 7일 밖
    page = parts_page(env, recs)
    head = norm(page.inner_text('#pl-strength-stats .goal-card'))
    this_month = {r['date'] for r in recs if r['date'][:7] == iso(t)[:7]}
    eq(head, f'최근 7일 중 2일 (목표 2일) {t.month}월에 {len(this_month)}일', '분석의 근력 요약 줄')
    eq(page.get_attribute('#pl-strength-stats .sec-label', 'role'), 'heading', '구역 제목 역할')
    eq(page.get_attribute('#pl-strength-stats .sec-label', 'aria-level'), '2', '구역 제목 수준')
    check('이번 주' not in page.inner_text('#pl-strength-stats'), '"이번 주"라는 말이 남아 있습니다')
    # 오늘 화면: 목표를 채우면 ✅, 못 채웠으면 없음
    page.evaluate("plGoTab('today')")
    goal = norm(page.inner_text('#pl-goal-wrap'))
    check('💪 근력 최근 7일 중 2일 (목표 2일) ✅' in goal, f'오늘 화면 근력 줄: {goal}')
    check('근력 이번 주' not in goal and '회' not in goal.split('💪')[1], f'오늘 화면에 옛 문구가 남아 있습니다: {goal}')
    p2 = env.new_page(db={'logs/' + UID: make_doc([str_rec(3, [('팔굽혀펴기', [10], '회')])], [])})
    goal2 = norm(p2.inner_text('#pl-goal-wrap'))
    check('💪 근력 최근 7일 중 1일 (목표 2일)' in goal2 and '✅' not in goal2, f'목표 전 오늘 화면 근력 줄: {goal2}')
    # 저장해서 목표를 채우면 알림 문구도 '최근 7일'
    p2.evaluate("plStartStrength()")
    p2.click('#pl-str-chips .chip:nth-child(1)')
    p2.fill('#pl-str-list input[data-i="0"][data-j="0"]', '10')
    p2.click('#pl-save-btn')
    settle(p2)
    toast = p2.inner_text('#pl-toast')
    check('저장했어요' in toast and '🎯 최근 7일 근력 목표 달성!' in toast and '이번 주' not in toast, f'저장 알림: {toast}')
    # 설정 글과 범위 안내
    p2.evaluate("plOpenSettings()")
    lab = norm(p2.text_content('label[for="s-strength-weekly"]'))
    check(lab.startswith('주간 근력 목표 (일)') and '운동한 날 수' in lab, f'설정 이름표: {lab}')
    p2.fill('#s-strength-weekly', '0')
    p2.click('#pl-settings-save-btn')
    check('1~14일' in p2.inner_text('#pl-toast'), '범위 안내 문구에 "일"이 들어 있어야 합니다')
    # 공유 그림의 숫자 칸: 근력 운동은 '일 / 7일'(날 수)
    p3 = env.new_page(db={'logs/' + UID: make_doc(recs, [])},
                      extra_init="window.__drawn=[]; (function(){ var f=CanvasRenderingContext2D.prototype.fillText; CanvasRenderingContext2D.prototype.fillText=function(t){ try{window.__drawn.push(String(t));}catch(e){} return f.apply(this, arguments); }; })();")
    p3.evaluate("async()=>{ await plShareWeekImage(); }")
    drawn = p3.evaluate("window.__drawn")
    k = drawn.index('근력 운동')
    eq(drawn[k + 1:k + 3], ['2', '일 / 7일'], '공유 그림 근력 운동 칸의 숫자와 단위')
    for p in (page, p2, p3):
        no_errors(p)


BLK_JS = """()=>Array.from(document.querySelectorAll('#pl-strength-stats .chart-card')).map(card=>{
  const ch = card.querySelector('.blk-chart');
  return {
    name: card.querySelector('.goal-row > span:first-child').textContent.trim(),
    best: card.querySelector('.goal-row > span:last-child').textContent.trim(),
    cap: card.querySelector('.blk-sum').textContent.trim(),
    hasChart: !!ch,
    role: ch ? ch.getAttribute('role') : null,
    label: ch ? ch.getAttribute('aria-label') : null,
    colsHidden: ch ? ch.querySelector('.blk-cols').getAttribute('aria-hidden') : null,
    cols: ch ? Array.from(ch.querySelectorAll('.blk-col')).map(c => ({
      tot: (c.querySelector('.blk-tot') || {}).textContent || '',
      blocks: Array.from(c.querySelectorAll('.blk')).map(b => ({ n: b.textContent.trim(), h: parseFloat(b.style.height) })),
      say: c.getAttribute('data-say'), sel: c.classList.contains('sel') })) : [],
    dates: ch ? Array.from(ch.querySelectorAll('.blk-dates span')).map(s => s.textContent) : [],
    boldInside: !!card.querySelector('b')
  };
})"""


def blk_recs():
    return [
        str_rec(20, [('팔굽혀펴기', [15], '회'), ('스쿼트', [20, 20], '회')], 1),          # 14일 밖
        str_rec(6, [('팔굽혀펴기', [10, 10], '회')], 2),                                    # 한 기록에 세트 둘
        str_rec(5, [('플랭크', [60], '초')], 3),
        str_rec(4, [('팔굽혀펴기', [20, 10], '회')], 4),                                    # 세트 크기가 서로 다름
        str_rec(3, [('윗몸일으키기', [30, 25], '회'), ('플랭크', [30, 45], '초')], 5),
        str_rec(2, [('팔굽혀펴기', [10, 10, 10], '회')], 6),
        str_rec(1, [('팔굽혀펴기', [10], '회')], 7),                                        # 같은 날 두 번(따로 저장)
        str_rec(1, [('팔굽혀펴기', [10], '회'), ('<b>굵게</b>', [12], '회')], 8),
        str_rec(0, [('팔굽혀펴기', [10], '회'), ('윗몸일으키기', [10], '회')], 9),
    ]


@test('근력 블록 쌓기: 종목마다 최근 14일을 하루 기둥으로 합치고(같은 날 두 기록·한 기록의 여러 세트가 같은 그림), 세트마다 블록·높이는 횟수에 비례하며 단위를 섞지 않습니다')
def t_blk_chart_data(env):
    page = parts_page(env, blk_recs(), viewport=(390, 2400))
    cards = page.evaluate(BLK_JS)
    eq([c['name'] for c in cards], ['팔굽혀펴기', '윗몸일으키기', '<b>굵게</b>', '플랭크', '스쿼트'], '종목 순서(최근에 한 종목이 앞)')
    check(not any(c['boldInside'] for c in cards), '종목 이름 속 HTML이 그대로 그려졌습니다')
    check(page.evaluate("document.querySelectorAll('.sbar, .sbar-wrap').length") == 0, '옛 막대 그래프가 남아 있습니다')
    push = cards[0]
    eq(push['best'], '한 세트 최고 20회', '한 세트 최고')
    eq(len(push['cols']), 14, '기둥 수(14일)')
    eq(len(push['dates']), 14, '날짜 글 수')
    eq(push['dates'][-1], iso(today_kst())[5:].replace('-', '/'), '가장 오른쪽 날짜는 오늘')
    col = lambda c, days_ago: c['cols'][13 - days_ago]
    shape = lambda c: ([b['n'] for b in c['blocks']], c['tot'])
    eq(shape(col(push, 0)), (['10'], '10'), '오늘')
    eq(shape(col(push, 1)), (['10', '10'], '20'), '어제(따로 저장한 두 기록)')
    eq(shape(col(push, 6)), (['10', '10'], '20'), '6일 전(한 기록의 두 세트)')
    eq([b['h'] for b in col(push, 1)['blocks']], [b['h'] for b in col(push, 6)['blocks']], '두 입력 방식의 블록 높이')
    eq(shape(col(push, 2)), (['10', '10', '10'], '30'), '그제(세 세트)')
    eq(shape(col(push, 4)), (['20', '10'], '30'), '4일 전(크기가 다른 두 세트)')
    hs = [b['h'] for b in col(push, 4)['blocks']]
    check(abs(hs[0] - 2 * hs[1]) <= 1, f'20회 블록은 10회 블록의 두 배 높이여야 합니다: {hs}')
    for dago in (3, 5, 7, 8, 9, 10, 11, 12, 13):
        eq(shape(col(push, dago)), ([], ''), f'{dago}일 전(기록 없음)')
    check(all('15' != b['n'] for c in push['cols'] for b in c['blocks']), '14일 밖(20일 전) 기록이 그려졌습니다')
    eq(push['cap'], f'최근 {day_label(0)}: 10회 (합계 10회)', '처음 아래 글')
    eq(push['role'], 'img', '그래프 이름표 역할')
    eq(push['colsHidden'], 'true', '기둥 그림은 화면 읽기에서 숨김')
    check(push['label'].startswith('팔굽혀펴기, 최근 14일 하루 합계.') and f'{day_label(1)} 20회(2세트)' in push['label']
          and f'{day_label(2)} 30회(3세트)' in push['label'] and push['label'].rstrip().endswith('나머지 날은 기록이 없어요.'), f'이름표: {push["label"]}')
    # 윗몸일으키기
    sit = cards[1]
    eq(sit['best'], '한 세트 최고 30회', '윗몸 최고')
    eq(shape(col(sit, 3)), (['30', '25'], '55'), '윗몸 3일 전')
    # 이름에 HTML이 든 종목도 글자 그대로
    eq(shape(col(cards[2], 1)), (['12'], '12'), '이름에 태그가 든 종목')
    # 플랭크: 단위는 초, 합계도 초
    plank = cards[3]
    eq(plank['best'], '한 세트 최고 60초', '플랭크 최고')
    eq(shape(col(plank, 3)), (['30', '45'], '75'), '플랭크 3일 전')
    eq(shape(col(plank, 5)), (['60'], '60'), '플랭크 5일 전')
    h30, h45, h60 = col(plank, 3)['blocks'][0]['h'], col(plank, 3)['blocks'][1]['h'], col(plank, 5)['blocks'][0]['h']
    check(abs(h45 / h30 - 1.5) < 0.08 and abs(h60 / h30 - 2) < 0.08, f'초 단위 블록도 길이에 비례해야 합니다: {h30} {h45} {h60}')
    check(plank['cap'].startswith(f'최근 {day_label(3)}: 30 · 45초 (합계 75초)'), f'플랭크 아래 글: {plank["cap"]}')
    check('초(' in plank['label'] and '회(' not in plank['label'], f'플랭크 이름표에 단위가 섞였습니다: {plank["label"]}')
    # 14일 안에 기록이 없는 종목: 그래프 대신 안내
    sq = cards[4]
    check(not sq['hasChart'], '14일 밖 종목은 그래프가 없어야 합니다')
    eq(sq['cap'], f'최근 14일에는 기록이 없어요. 마지막 기록은 {day_label(20)}: 20 · 20회 (합계 40회)', '14일 밖 종목 안내')
    no_text = page.inner_text('#pl-strength-stats')
    check('NaN' not in no_text and 'undefined' not in no_text, '이상한 글자가 보입니다')
    # 나쁜 값이 끼어도 계산이 무너지지 않아요(불러올 때 걸러지지만, 그려 주는 쪽도 걸러요)
    eq(page.evaluate("plCleanSets([12,'x',-5,0,null,'7',Infinity,NaN,2.5])"), [12, 7, 2.5], '세트 값 거르기')
    page.evaluate("PL_STRENGTH.push({id:'w_bad',date:plToday(),type:'근력',exercises:[{name:'가짜',unit:'회',sets:['x',-1,null]},null,{name:'짝꿍',unit:'회'}]}); plRenderStrengthStats(); plChartFit();")
    check(page.evaluate("document.querySelectorAll('#pl-strength-stats .chart-card').length") == 5, '쓸 수 없는 세트만 있는 종목이 카드로 나왔습니다')
    no_errors(page)


@test('근력 블록 쌓기: 날짜 쪽을 누르면 그날 내용이 아래 글에 나오고, 같은 날을 다시 누르면 돌아오며, 아무것도 저장하지 않습니다')
def t_blk_chart_pick(env):
    page = parts_page(env, blk_recs(), viewport=(390, 2400))
    box = lambda i: page.evaluate("(i)=>{const r=document.querySelectorAll('#pl-strength-stats .chart-card')[0].querySelectorAll('.blk-col')[i].getBoundingClientRect(); return {x:r.left+r.width/2, y:r.top+r.height*0.5}}", i)
    sel = lambda: page.evaluate(BLK_JS)[0]
    default = sel()['cap']
    b = box(12)                                       # 어제
    page.mouse.click(b['x'], b['y'])
    c = sel()
    eq([i for i, x in enumerate(c['cols']) if x['sel']], [12], '눌린 기둥')
    eq(c['cap'], f'{day_label(1)}: 10 · 10회 (합계 20회)', '어제를 눌렀을 때 아래 글')
    page.mouse.click(b['x'], b['y'])
    c = sel()
    check(not any(x['sel'] for x in c['cols']) and c['cap'] == default, f'같은 날을 다시 누르면 처음으로 돌아와야 합니다: {c["cap"]}')
    b3 = box(10)                                      # 기록 없는 날(3일 전 팔굽혀펴기는 없음)
    page.mouse.click(b3['x'], b3['y'])
    eq(sel()['cap'], f'{day_label(3)}: 기록 없음', '기록 없는 날')
    b9 = box(9)                                       # 4일 전 [20, 10]
    page.mouse.click(b9['x'], b9['y'])
    c = sel()
    eq(c['cap'], f'{day_label(4)}: 20 · 10회 (합계 30회)', '세트 순서대로')
    eq([i for i, x in enumerate(c['cols']) if x['sel']], [9], '한 번에 한 기둥만 눌림')
    eq(state(page)['pending'], 0, '보내야 할 변경')
    no_errors(page)


def blk_geometry(page):
    return page.evaluate("""()=>{
      const bad = [];
      const inter = (a, b) => a.right > b.left + 0.5 && a.left < b.right - 0.5 && a.bottom > b.top + 0.5 && a.top < b.bottom - 0.5;
      document.querySelectorAll('#pl-strength-stats .blk-chart').forEach((ch, ci) => {
        const card = ch.closest('.chart-card').getBoundingClientRect(), plot = ch.querySelector('.blk-cols').getBoundingClientRect();
        const vis = Array.from(ch.querySelectorAll('.blk-tot')).filter(t => t.style.visibility !== 'hidden');
        vis.forEach((t, i) => {
          const r = t.getBoundingClientRect();
          if(r.left < card.left - 1 || r.right > card.right + 1) bad.push(ci + ': 합계가 카드 밖 ' + t.textContent);
          if(r.top < plot.top - 1) bad.push(ci + ': 합계가 그래프 위로 나갑니다 ' + t.textContent);
          for(let j = i + 1; j < vis.length; j++) if(inter(r, vis[j].getBoundingClientRect())) bad.push(ci + ': 합계가 겹칩니다 ' + t.textContent + '/' + vis[j].textContent);
        });
        ch.querySelectorAll('.blk').forEach(b => {
          const r = b.getBoundingClientRect(), s = b.firstChild;
          if(r.top < plot.top - 1) bad.push(ci + ': 블록이 그래프 위로 나갑니다');
          if(!b.classList.contains('nonum') && s && (s.offsetWidth > b.clientWidth || s.offsetHeight > b.clientHeight)) bad.push(ci + ': 블록 숫자가 블록보다 큽니다 ' + b.textContent);
        });
        const dv = Array.from(ch.querySelectorAll('.blk-dates span')).filter(s => s.style.visibility !== 'hidden');
        dv.forEach((s, i) => {
          const r = s.getBoundingClientRect();
          if(r.right > card.right + 1 || r.left < card.left - 1) bad.push(ci + ': 날짜가 카드 밖 ' + s.textContent);
          if(i + 1 < dv.length && r.right > dv[i + 1].getBoundingClientRect().left + 0.5) bad.push(ci + ': 날짜가 겹칩니다 ' + s.textContent);
        });
        const last = ch.querySelectorAll('.blk-col')[13].querySelector('.blk-tot');
        if(last && last.style.visibility === 'hidden') bad.push(ci + ': 오늘 합계는 늘 보여야 합니다');
        const cap = ch.closest('.chart-card').querySelector('.blk-sum').getBoundingClientRect();
        if(cap.right > card.right + 1 || cap.left < card.left - 1) bad.push(ci + ': 아래 글이 카드 밖');
      });
      return { bad, n: document.querySelectorAll('#pl-strength-stats .blk-chart').length, nonum: document.querySelectorAll('#pl-strength-stats .blk.nonum').length };
    }""")


@test('근력 블록 쌓기: 폭 390·375·320, 어두운 화면, 큰 글자에서 넘치거나 겹치지 않고(안 들어가는 숫자는 숨김) 12px 이상이며, 큰 합계(세 자리)가 이웃해도 오늘 합계는 남습니다')
def t_blk_layout(env):
    recs = blk_recs() + [str_rec(0, [('덤벨 로우', [100, 50], '회')], 20), str_rec(1, [('덤벨 로우', [120], '회')], 21),
                         str_rec(2, [('덤벨 로우', [100], '회')], 22), str_rec(3, [('덤벨 로우', [90, 9], '회')], 23)]
    hidden_seen = False
    for vw, dark, big in ((390, False, None), (375, False, '23px'), (320, False, None), (320, True, '26px'), (390, True, None)):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = parts_page(env, recs, viewport=(vw, 1800), dark=dark, big=big)
        page.evaluate("document.getElementById('pl-strength-stats').scrollIntoView({block:'start'})")
        page.wait_for_timeout(80)
        audit(page, '#scr-stats', label)
        g = blk_geometry(page)
        eq(g['n'], 5, label + ' 그래프 수')
        check(not g['bad'], f'{label}: ' + '; '.join(g['bad'][:4]))
        hidden_seen = hidden_seen or g['nonum'] > 0
        # 글자 크기를 바꾸거나 창 크기가 바뀌어도 다시 맞춰져요
        page.set_viewport_size({'width': vw, 'height': 1700})
        page.wait_for_timeout(80)
        g2 = blk_geometry(page)
        check(not g2['bad'], f'{label} 크기 변경 뒤: ' + '; '.join(g2['bad'][:4]))
        shot(page, f'blk-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        no_errors(page, label)
        page.context.close()
    check(hidden_seen, '시험 전제: 가장 좁은 화면·큰 글자에서는 들어가지 않는 숫자를 숨기는 경로를 지나야 합니다')


@test('근력 이어서 쓰기: 오늘 기록이 있으면 안내 줄과 "이어서 쓰기"가 나오고, 누르면 그 기록에 세트를 더해 같은 기록으로 저장합니다(적어 둔 것도 잃지 않음)')
def t_str_resume(env):
    # 1) 오늘 기록이 없으면 안내 줄이 없어요
    p0 = env.new_page(db={'logs/' + UID: make_doc([str_rec(2, [('팔굽혀펴기', [10], '회')])], [])})
    p0.evaluate("plStartStrength()")
    eq(p0.inner_html('#pl-str-resume').strip(), '', '오늘 기록이 없을 때 안내 줄')
    # 2) 오늘 기록 두 건: 가장 마지막 것에 이어서
    a, b = str_rec(0, [('팔굽혀펴기', [10], '회')], 1), str_rec(0, [('팔굽혀펴기', [10], '회'), ('윗몸일으키기', [10, 10], '회')], 2)
    page = env.new_page(db={'logs/' + UID: make_doc([a, b], [])}, viewport=(390, 1000))
    page.evaluate("plStartStrength()")
    txt = norm(page.inner_text('#pl-str-resume'))
    check('오늘 근력 기록이 이미 있어요' in txt and '2건' in txt and '팔굽혀펴기 10회 · 윗몸일으키기 20회' in txt and '이어서 쓰기' in txt, f'안내 줄: {txt}')
    # 먼저 다른 종목(스쿼트)에 15를 적고 메모도 남긴 뒤 눌러도 잃지 않아요
    page.click('#pl-str-chips .chip:nth-child(3)')
    page.fill('#pl-str-list input[data-i="0"][data-j="0"]', '15')
    page.fill('#f-str-memo', '적어 둔 메모')
    page.click('#pl-str-resume button')
    eq(page.inner_text('#pl-add-title'), '근력 기록에 이어서 쓰기', '제목')
    eq(page.inner_text('#pl-save-btn'), '저장하기', '저장 단추')
    eq(page.inner_text('#pl-cancel-edit-btn'), '이어서 쓰기 취소', '취소 단추')
    eq(page.inner_html('#pl-str-resume').strip(), '', '이어 쓰는 중에는 안내 줄을 숨김')
    eq(page.evaluate("PL_STR_DRAFT"), [{'name': '팔굽혀펴기', 'unit': '회', 'sets': ['10', '']},
                                        {'name': '윗몸일으키기', 'unit': '회', 'sets': ['10', '10', '']},
                                        {'name': '스쿼트', 'unit': '회', 'sets': ['15', '']}], '이어 쓰는 입력 목록(마지막에 빈 칸)')
    eq(page.input_value('#f-str-memo'), '적어 둔 메모', '메모')
    # 팔굽혀펴기 2세트에만 10 적고 저장(윗몸·스쿼트의 빈 칸은 무시)
    page.fill('#pl-str-list input[data-i="0"][data-j="1"]', '10')
    page.click('#pl-save-btn')
    settle(page)
    toast = page.inner_text('#pl-toast')
    check('저장했어요' in toast and '수정했어요' not in toast, f'이어서 쓰기 저장 알림: {toast}')
    sv = [r for r in server(page)['workouts'] if r['date'] == iso(today_kst())]
    eq(sorted(r['id'] for r in sv), sorted([a['id'], b['id']]), '오늘 기록 수(새로 생기지 않음)')
    cont = next(r for r in sv if r['id'] == b['id'])
    eq(cont['exercises'], [{'name': '팔굽혀펴기', 'unit': '회', 'sets': [10, 10]}, {'name': '윗몸일으키기', 'unit': '회', 'sets': [10, 10]},
                           {'name': '스쿼트', 'unit': '회', 'sets': [15]}], '이어 쓴 기록')
    eq(cont['memo'], '적어 둔 메모', '이어 쓴 기록의 메모')
    eq(next(r for r in sv if r['id'] == a['id'])['exercises'][0]['sets'], [10], '다른 기록은 그대로')
    # 그래프는 오늘 기둥 하나에 합쳐져요: 팔굽혀펴기 = 첫 기록 10 + 이어 쓴 기록 10·10 → 블록 3개
    page.evaluate("plGoTab('stats')")
    push = page.evaluate(BLK_JS)[0]
    eq(([b['n'] for b in push['cols'][13]['blocks']], push['cols'][13]['tot']), (['10', '10', '10'], '30'), '오늘 기둥')
    # 3) 취소하면 기록은 그대로고 단추 글자가 원래대로
    page.evaluate("plStartStrength()")
    page.click('#pl-str-resume button')
    page.click('#pl-cancel-edit-btn')
    eq(page.evaluate("PL_EDIT_ID"), None, '취소 뒤 수정 상태')
    page.evaluate("plStartStrength()")
    txt2 = norm(page.inner_text('#pl-str-resume'))
    check('오늘 근력 기록이 이미 있어요' in txt2, '취소하면 다시 안내 줄이 나와야 합니다')
    eq((page.inner_text('#pl-add-title'), page.inner_text('#pl-save-btn')), ('기록하기', '저장하기'), '처음 화면 글자')
    eq(page.evaluate("document.getElementById('pl-cancel-edit-btn').textContent"), '수정 취소', '취소 단추 원래 글자')
    # 4) 예전 기록을 '수정하기'로 열면 옛 글자 그대로(수정 완료·수정했어요), 안내 줄은 숨김
    page.evaluate("(id)=>plStartEdit(id)", a['id'])
    eq((page.inner_text('#pl-add-title'), page.inner_text('#pl-save-btn'), page.inner_text('#pl-cancel-edit-btn')), ('근력 기록 수정', '수정 완료', '수정 취소'), '수정 화면 글자')
    eq(page.inner_html('#pl-str-resume').strip(), '', '수정 중에는 안내 줄 없음')
    page.click('#pl-save-btn')
    settle(page)
    check('수정했어요' in page.inner_text('#pl-toast'), '수정 알림은 그대로 "수정했어요"')
    for p in (p0, page):
        no_errors(p)


@test('근력 이어서 쓰기: 안내 줄·이어 쓰는 화면이 폭 390·375·320, 어두운 화면, 큰 글자에서 넘치지 않고 누르는 곳이 44px 이상입니다')
def t_str_resume_layout(env):
    recs = [str_rec(0, [('팔굽혀펴기', [10], '회'), ('윗몸일으키기', [10, 10], '회'), ('스쿼트', [20], '회'), ('플랭크', [30], '초'),
                        ('가짜로 아주 길게 지어 본 직접 입력 종목 이름입니다', [5], '회')], 1)]
    for vw, dark, big in ((390, False, None), (375, False, '23px'), (320, False, None), (320, True, '26px'), (390, True, None)):
        label = f'폭 {vw} {"어둡게" if dark else "밝게"} {big or "기본 글자"}'
        page = env.new_page(db={'logs/' + UID: make_doc(recs, [])}, viewport=(vw, 1400), dark=dark)
        if big:
            page.evaluate("(s)=>{document.documentElement.style.fontSize=s}", big)
        page.evaluate("plStartStrength()")
        page.wait_for_timeout(60)
        audit(page, '#scr-add', label + ' 안내 줄')
        g = page.evaluate("""()=>{ const c = document.querySelector('#pl-str-resume .resume-card').getBoundingClientRect();
          const t = document.querySelector('.resume-txt').getBoundingClientRect(), b = document.querySelector('#pl-str-resume button').getBoundingClientRect();
          return { over: t.right > b.left + 1 && t.left < b.right - 1 && t.bottom > b.top + 1 && t.top < b.bottom - 1, out: b.right > c.right + 1 || t.left < c.left - 1 || t.right > c.right + 1, h: b.height, w: b.width } }""")
        check(not g['over'] and not g['out'], f'{label}: 안내 글과 단추가 겹치거나 줄 밖으로 나갑니다 {g}')
        check(g['h'] >= 43.5 and g['w'] >= 43.5, f'{label}: 이어서 쓰기 단추가 44px보다 작습니다 {g}')
        shot(page, f'resume-{vw}{"-dark" if dark else ""}{"-big" if big else ""}')
        page.click('#pl-str-resume button')
        page.wait_for_timeout(60)
        audit(page, '#scr-add', label + ' 이어 쓰는 화면')
        no_errors(page, label)
        page.context.close()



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
