/* 박동일지 시험용 가짜 Firebase.
 * 메모리(+시험 브라우저의 localStorage) 안에서만 동작하고, 실제 서버(Firestore)와는 통신하지 않습니다.
 * 시험 실행기(run_tests.py)가 gstatic의 Firebase 스크립트 대신 이 파일을 끼워 넣습니다.
 *
 * 설정은 페이지가 열리기 전에 window.__TEST 로 들어옵니다:
 *   db        : { 'logs/<uid>': {workoutsJson, bodyLogsJson, settingsJson, updatedAt}, ... }  (처음 한 번만 사용)
 *   user      : { uid, email, displayName } | null   (이미 로그인된 상태로 시작)
 *   popupUser : 로그인 창으로 로그인할 때의 사용자
 *   rules     : { limit: 500000, allowDelete: false }  ← firestore.rules 에서 읽어 온 값
 *   requireRecentLogin : true 이면 본인 확인(reauthenticateWithPopup)을 하기 전까지 계정 삭제가 'auth/requires-recent-login' 으로 거절됨
 * 시험 도구 추가: __fake.reauthFail = '오류코드'(본인 확인 실패 흉내), __fake.failAuthDelete(코드, 횟수)(계정 삭제 실패 흉내)
 * 시험에서 쓰는 도구는 window.__fake 에 있습니다 (getDoc/setDoc/offline/failNext/log ...).
 * 새로고침해도 이어지도록 가짜 서버·로그인 상태는 localStorage 의 __fakeDB / __fakeAuth 에 보관합니다.
 */
(function(){
  if(window.firebase && window.firebase.__fake) return;
  var T = window.__TEST || {};
  var LS = window.localStorage;
  var DBKEY = '__fakeDB', AUTHKEY = '__fakeAuth';
  var clone = function(o){ return o==null ? o : JSON.parse(JSON.stringify(o)); };
  var load = function(k){ try{ var v = LS.getItem(k); return v ? JSON.parse(v) : null; }catch(e){ return null; } };
  var save = function(k, v){ try{ LS.setItem(k, JSON.stringify(v)); }catch(e){} };
  var RULES = T.rules || { limit: 500000, allowDelete: false };

  var store = load(DBKEY);
  if(!store){ store = clone(T.db || {}); save(DBKEY, store); }
  var persist = function(){ save(DBKEY, store); };

  var log = { reads: [], writes: [], deletes: [], commits: 0, authDeleted: [], signIns: 0, signOuts: 0, reauth: 0 };
  var failures = [];            // { op:'get'|'commit'|'delete', code, left }
  var offline = false;
  var hang = false;

  var mkErr = function(code, msg){ var e = new Error(msg || code); e.code = code; return e; };
  var takeFailure = function(op){
    if(offline) return mkErr('unavailable', 'offline');
    for(var i=0;i<failures.length;i++){
      var f = failures[i];
      if(f.op===op && f.left>0){ f.left--; return mkErr(f.code); }
    }
    return null;
  };
  var utf8 = function(s){ return new TextEncoder().encode(s).length; };

  // ── 로그인 ──
  var listeners = [];
  var mkUser = function(u){
    if(!u) return null;
    var o = Object.assign({}, u);
    o.getIdToken = function(){ return Promise.resolve('fake-token'); };
    o.reauthenticateWithPopup = function(){
      if(window.__fake.reauthFail) return Promise.reject(mkErr(window.__fake.reauthFail));      // 본인 확인 창을 닫음·차단 등
      log.reauth++;
      window.__fake.reauthed = true;
      return Promise.resolve({ user: o });
    };
    o['delete'] = function(){
      var af = window.__fake.authDeleteFail;                                                      // 계정 삭제 실패 흉내 { code, left }
      if(af && af.left>0){ af.left--; return Promise.reject(mkErr(af.code)); }
      if(T.requireRecentLogin && !window.__fake.reauthed) return Promise.reject(mkErr('auth/requires-recent-login'));
      log.authDeleted.push(u.uid);
      save(AUTHKEY, 'none');
      setUser(null);
      return Promise.resolve();
    };
    return o;
  };
  var savedAuth = load(AUTHKEY);
  var rawUser = (savedAuth==='none') ? null : (savedAuth || T.user || null);
  var curUser = mkUser(rawUser);
  var setUser = function(u){
    curUser = mkUser(u);
    setTimeout(function(){ listeners.forEach(function(f){ f(curUser); }); }, 10);
  };
  var auth = {
    get currentUser(){ return curUser; },
    onAuthStateChanged: function(f){
      listeners.push(f);
      setTimeout(function(){ f(curUser); }, 30);
      return function(){ listeners = listeners.filter(function(x){ return x!==f; }); };
    },
    getRedirectResult: function(){ return Promise.resolve({ user: null }); },
    signInWithPopup: function(){
      log.signIns++;
      var u = T.popupUser || { uid:'test-uid', email:'tester@example.test', displayName:'시험 사용자' };
      save(AUTHKEY, u);
      setUser(u);
      return Promise.resolve({ user: curUser });
    },
    signOut: function(){
      log.signOuts++;
      save(AUTHKEY, 'none');
      setUser(null);
      return Promise.resolve();
    }
  };

  // ── Firestore: firestore.rules 와 같은 규칙으로 읽기·쓰기를 허락/거절 ──
  var uidNow = function(){ return curUser ? curUser.uid : null; };
  var ownPath = function(path){ var m = /^logs\/(.+)$/.exec(path); return !!(m && uidNow() && m[1]===uidNow()); };
  var checkRead = function(path){ if(!ownPath(path)) throw mkErr('permission-denied', 'Missing or insufficient permissions.'); };
  var checkWrite = function(path, merged){
    if(!ownPath(path)) throw mkErr('permission-denied', 'Missing or insufficient permissions.');
    if(merged===null){                                   // 삭제: request.resource 가 없어서 아래 조건이 계산되지 않음 → allow delete 가 따로 있어야 허락
      if(!RULES.allowDelete) throw mkErr('permission-denied', 'Missing or insufficient permissions.');
      return;
    }
    if(typeof merged.workoutsJson!=='string' || !(merged.workoutsJson.length < RULES.limit)) throw mkErr('permission-denied', 'Missing or insufficient permissions.');
    if(utf8(JSON.stringify(merged)) > 1048576) throw mkErr('invalid-argument', 'Document exceeds the maximum size');
  };
  var snapOf = function(path){
    var has = Object.prototype.hasOwnProperty.call(store, path);
    var d = has ? clone(store[path]) : null;
    return { exists: has, id: path.split('/').pop(), data: function(){ return clone(d); } };
  };
  var delay = function(v){ return hang ? new Promise(function(){}) : new Promise(function(r){ setTimeout(function(){ r(v); }, 0); }); };
  var plan = function(path, kind, data, opts){
    // 쓰기 한 건을 '적용했을 때의 문서'로 계산(검사용)
    if(kind==='delete') return null;
    var cur = Object.prototype.hasOwnProperty.call(store, path) ? store[path] : {};
    return (opts && opts.merge) ? Object.assign({}, cur, clone(data)) : clone(data);
  };
  var apply = function(path, kind, merged){
    if(kind==='delete'){ delete store[path]; log.deletes.push(path); }
    else { store[path] = merged; log.writes.push({ path: path, keys: Object.keys(merged), bytes: utf8(JSON.stringify(merged)) }); }
    persist();
  };
  var docRef = function(col, id){
    var path = col + '/' + id;
    return {
      id: id, path: path,
      get: function(){
        log.reads.push(path);
        var f = takeFailure('get'); if(f) return Promise.reject(f);
        try{ checkRead(path); }catch(e){ return Promise.reject(e); }
        return delay(snapOf(path));
      },
      set: function(data, opts){
        var f = takeFailure('commit'); if(f) return Promise.reject(f);
        try{ var merged = plan(path, 'set', data, opts); checkWrite(path, merged); apply(path, 'set', merged); }catch(e){ return Promise.reject(e); }
        return delay();
      },
      'delete': function(){
        var f = takeFailure('delete'); if(f) return Promise.reject(f);
        try{ checkWrite(path, null); apply(path, 'delete', null); }catch(e){ return Promise.reject(e); }
        return delay();
      }
    };
  };
  var db = {
    collection: function(c){ return { doc: function(id){ return docRef(c, id); } }; },
    runTransaction: function(fn){
      var writes = [];
      var tx = {
        get: function(r){
          log.reads.push(r.path);
          var f = takeFailure('get'); if(f) return Promise.reject(f);
          try{ checkRead(r.path); }catch(e){ return Promise.reject(e); }
          return delay(snapOf(r.path));
        },
        set: function(r, d, o){ writes.push({ path: r.path, kind:'set', data:d, opts:o }); return tx; },
        'delete': function(r){ writes.push({ path: r.path, kind:'delete' }); return tx; }
      };
      return Promise.resolve().then(function(){ return fn(tx); }).then(function(result){
        var f = takeFailure('commit'); if(f) throw f;
        var planned = writes.map(function(w){ var m = plan(w.path, w.kind, w.data, w.opts); checkWrite(w.path, m); return { w:w, m:m }; });   // 하나라도 거절되면 아무것도 쓰지 않음
        planned.forEach(function(p){ apply(p.w.path, p.w.kind, p.m); });
        log.commits++;
        return delay(result);
      });
    }
  };

  var firebase = {
    __fake: true,
    initializeApp: function(){ return {}; },
    auth: function(){ return auth; },
    firestore: function(){ return db; }
  };
  firebase.auth.GoogleAuthProvider = function(){ this.setCustomParameters = function(){}; };
  window.firebase = firebase;

  window.__fake = {
    log: log,
    reauthed: false,
    reauthFail: null,
    authDeleteFail: null,
    failAuthDelete: function(code, times){ window.__fake.authDeleteFail = { code: code, left: times==null ? 1 : times }; },
    getDoc: function(path){ return Object.prototype.hasOwnProperty.call(store, path) ? clone(store[path]) : null; },
    setDoc: function(path, obj){ store[path] = clone(obj); persist(); },
    hasDoc: function(path){ return Object.prototype.hasOwnProperty.call(store, path); },
    paths: function(){ return Object.keys(store); },
    offline: function(on){ offline = !!on; },
    hang: function(on){ hang = !!on; },
    failNext: function(op, code, times){ failures.push({ op: op, code: code || 'unavailable', left: times==null ? 1 : times }); },
    clearFailures: function(){ failures = []; offline = false; hang = false; },
    resetLog: function(){ log.reads.length = 0; log.writes.length = 0; log.deletes.length = 0; log.commits = 0; }
  };
})();
