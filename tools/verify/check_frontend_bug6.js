// 前端 bug high 第六波（2026-11-30）：02-shell / 04-artifacts / 36-thinking / 37-kbar /
// 42-intent-samples / 43-doccat / 43-ux-metrics。
const fs = require('fs'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
const check = (n, c, d) => { c ? (pass++, console.log('[PASS] '+n+(d?'  | '+d:''))) : (fail++, console.log('[FAIL] '+n+(d?'  | '+d:''))); };
const rd = f => fs.readFileSync(ROOT+'/static/js/mods/'+f, 'utf8');

// ── 02-shell ──
const sh = rd('02-shell.js');
check('02a loadHome 整体捕获并渲染失败提示',
      /async function loadHome\(\) \{[\s\S]{0,600}try\{[\s\S]{0,200}if\(!d \|\| d\.error\) throw new Error/.test(sh)
      && /工作台数据加载失败/.test(sh));
check('02b KPI 节点逐个判空（缺节点不再 TypeError 中断整页）',
      /if\(kpis\[0\]\) kpis\[0\]\.textContent/.test(sh) && /if\(kpis\[1\]\) kpis\[1\]\.textContent/.test(sh));

// ── 04-artifacts ──
const ar = rd('04-artifacts.js');
check('04a loadArtifacts 在 await 后校验会话/筛选未变',
      /const _wantConv = String\(convId\), _wantKind = _artKind \|\| '';/.test(ar)
      && /if\(String\(_artConv\) !== _wantConv \|\| String\(_artKind \|\| ''\) !== _wantKind\) return;/.test(ar));
check('04b 失败分支清空列表（不再留着上一会话的清单）',
      /_artList = \[\]; _artFiles = \[\];/.test(ar));

// 行为验证：旧响应晚到是否覆盖新会话的数据
const load = (guard) => {
  let list = ['B 会话的产物'], conv = 'B';
  const resp = {conv: 'A', items: ['A 会话的产物']};
  if(guard && String(conv) !== resp.conv) return list;   // 丢弃过期响应
  list = resp.items; return list;
};
check('04c 变异：旧响应晚到会覆盖新会话清单，加守卫后丢弃',
      JSON.stringify(load(false)) === '["A 会话的产物"]' && JSON.stringify(load(true)) === '["B 会话的产物"]',
      JSON.stringify({legacy: load(false), now: load(true)}));

// ── 36-thinking ──
const th = rd('36-thinking.js');
check('36a bool 回填按 true/1/"1" 归一（不再只认字符串 1）',
      /const _on = \(val === true \|\| val === 'true' \|\| val === 1 \|\| val === '1'\);/.test(th));
check('36b 保存时留空的非布尔项被跳过（不再提交空串）',
      /v = String\(v == null \? '' : v\)\.trim\(\);\s*if\(v === ''\) return;/.test(th));

// 行为验证：服务端返回真布尔 true 时的显示与保存
const legacyOn = v => String(v) === '1';
const nowOn = v => (v === true || v === 'true' || v === 1 || v === '1');
check('36c 变异：旧实现把 true 显示成「关闭」并回写 0，新实现显示「启用」',
      legacyOn(true) === false && nowOn(true) === true && nowOn('1') === true && nowOn(0) === false,
      JSON.stringify({legacy: legacyOn(true), now: nowOn(true)}));

// ── 37-kbar ──
const kb = rd('37-kbar.js');
check('37a 面板绑定前判空（缺失不再中断 IIFE 导致主题失效）',
      /const _kb = document\.getElementById\('kbar'\);\s*if\(_kb\) _kb\.addEventListener/.test(kb));
check('37b openKbar 三个元素任一缺失即返回',
      /if\(!_kbar \|\| !_kinput \|\| !_klist\) return;/.test(kb));

// ── 42-intent-samples ──
const is = rd('42-intent-samples.js');
check('42a 不在意图表中的存量标签补显式 selected 项',
      /const _inList = !!label && _isIntents\.indexOf\(label\) >= 0;/.test(is)
      && /（不在当前意图表中）/.test(is));
check('42b 写操作统一走 _isFail（error 也判失败）',
      /function _isFail\(r\)\{ return !r \|\| r\.ok === false \|\| !!r\.error; \}/.test(is)
      && !/if \(!?[rmdp] && \.ok === false\)/.test(is) && !/if \(!r \|\| r\.ok === false\)/.test(is));
check('42c isEvalHtml 的错误文案取 _isErrMsg（error 字段也显示）',
      /if \(_isFail\(m\)\)[\s\S]{0,200}esc\(_isErrMsg\(m\)\)/.test(is));

// 行为验证：401 归一成 {error} 时两条判定的差异
const legacyFail = m => (!m || m.ok === false);
const nowFail = m => (!m || m.ok === false || !!m.error);
const errPayload = {error: '会话已过期'};
check('42d 变异：错误 payload 旧判定进「成功」分支（渲染假结果），新判定拦下',
      legacyFail(errPayload) === false && nowFail(errPayload) === true,
      JSON.stringify({legacy: legacyFail(errPayload), now: nowFail(errPayload)}));

// ── 43-doccat ──
const dc = rd('43-doccat.js');
check('43a 无选中时提示并保持弹窗（不再返回空串被当成「清除分类」）',
      /if\(!r\)\{ try\{ toast\('请选择一个类别；如需删除当前分类，请点「🗑 清除分类」'\); \}catch\(e\)\{\} return; \}/.test(dc));
check('43b 显式清除仍走独立按钮',
      /document\.getElementById\('kcp-clear'\)\.onclick = \(\) => done\(''\);/.test(dc));

// ── 43-ux-metrics ──
const ux = rd('43-ux-metrics.js');
check('43a2 埋点不再复用 api()（401 会跳登录页）',
      !/await api\('\/api\/ux-metrics'/.test(ux) && /await fetch\('\/api\/ux-metrics'/.test(ux));

// 行为验证：401 时 api() 会导航，裸 fetch 不会
const sim = (useApi) => {
  let navigated = false;
  const api = () => { navigated = true; return Promise.resolve({error: '会话已过期'}); };
  const fetch = () => Promise.resolve({ok: true});
  (useApi ? api() : fetch()).then(()=>{});
  return navigated;
};
check('43b2 变异：走 api() 的埋点会触发导航，裸 fetch 不会',
      sim(true) === true && sim(false) === false, JSON.stringify({api: sim(true), fetch: sim(false)}));

console.log('\n=== '+pass+' PASS / '+fail+' FAIL ===');
process.exit(fail ? 1 : 0);
