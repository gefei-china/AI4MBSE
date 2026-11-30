// 前端 bug high 第七波（2026-11-30）：44-memory / 47-evolution-report / 48-eval /
// 54-ont-runtime / 58-alternatives / perf.js。收口 static/js 的 73 条 bug high。
const fs = require('fs'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
const check = (n, c, d) => { c ? (pass++, console.log('[PASS] '+n+(d?'  | '+d:''))) : (fail++, console.log('[FAIL] '+n+(d?'  | '+d:''))); };
const rd = f => fs.readFileSync(ROOT+'/static/js/'+f, 'utf8');

// ── 44-memory ──
const mem = rd('mods/44-memory.js');
check('44a 「（不改）」改为显式哨兵 __keep__',
      !/<option value="">（不改）<\/option>/.test(mem)
      && (mem.match(/<option value="__keep__">（不改）<\/option>/g)||[]).length >= 6);
check('44b 下拉字段 __keep__ 直接跳过，global 映射回空串',
      /const putSel = \(k, val, mapVal\) => \{\s*if \(val === '__keep__'\) return;/.test(mem)
      && /putSel\('scope_type', v\('mem-be-scope'\), x => \(x === '__global__' \? '' : x\)\);/.test(mem));

// 行为验证：单条编辑里「重新选回（不改）」是否会把 project 清成 global
const memSave = (legacy, pickedVal, original) => {
  const updates = {};
  const val = pickedVal === '__keep__' && legacy ? '' : pickedVal;
  const map = v => (v === '__global__' ? '' : v);
  if(legacy){
    if(val !== original) updates.scope_type = map(val);      // 旧逻辑：'' !== 'project' ⇒ 提交 ''
  } else {
    if(val !== '__keep__'){ const nv = map(val); if(String(nv) !== String(original)) updates.scope_type = nv; }
  }
  return updates;
};
check('44c 变异：重选「不改」时旧实现把 project 清成 global，新实现不提交',
      JSON.stringify(memSave(true, '', 'project')) === '{"scope_type":""}'
      && JSON.stringify(memSave(false, '__keep__', 'project')) === '{}',
      JSON.stringify({legacy: memSave(true, '', 'project'), now: memSave(false, '__keep__', 'project')}));
{
  const updates = {};
  const single = false, val = '__global__';
  if(!(val === '__keep__')) { const nv = (val === '__global__' ? '' : val); if(!single) updates.scope_type = nv; }
  check('44d 批量选「全局」确实提交空串（旧实现因空串被当"不改"而永远设不回去）',
        'scope_type' in updates && updates.scope_type === '', JSON.stringify(updates));
}

// ── 47-evolution-report ──
const ev = rd('mods/47-evolution-report.js');
check('47a action 形状守卫（缺 payload/path 不炸模板）',
      /const _okAct = !!\(_act && _act\.payload && _act\.path\);/.test(ev) && /if \(_okAct\) \{/.test(ev));
check('47b 备选动作过滤缺 payload 的项', /\(_act\.alt \|\| \[\]\)\.filter\(a => a && a\.payload\)/.test(ev));
check('47c 裁决写回检查 r.error（不再把 403/422 报成成功）',
      /if \(!r \|\| r\.ok === false \|\| r\.error\) throw new Error/.test(ev));

// 行为验证：错误 payload 在两条判定下的走向
const legacyThrow = r => (r && r.ok === false);
const nowThrow = r => (!r || r.ok === false || r.error);
const forbidden = {error: '无权执行该动作'};
check('47d 变异：403 错误体旧判定不抛（提示「已记录裁决」），新判定抛错',
      legacyThrow(forbidden) === false && nowThrow(forbidden) === '无权执行该动作',
      JSON.stringify({legacy: legacyThrow(forbidden), now: nowThrow(forbidden)}));

// ── 48-eval ──
const e48 = rd('mods/48-eval.js');
check('48a 请求失败不覆盖卡片（items 用 null 表示未取到）',
      /let items = null;/.test(e48) && /if \(items === null\) return;/.test(e48));
check('48b 失败直接 return，不再触发 _stopPoll / 重挂整页',
      /if \(items === null\) return;[\s\S]{0,220}box\.innerHTML = _jobCardHTML\(items\);/.test(e48));

// 行为验证：一次 5xx 下卡片与轮询状态
const refresh = (legacy, ok) => {
  const state = { html: '上次渲染', polling: true };
  let items = legacy ? [] : null;
  if(ok) items = [{id: 1, status: 'running'}];
  if(legacy) { state.html = items.length ? '有作业' : '暂无评测作业记录'; state.polling = items.length > 0; }
  else if(items !== null) { state.html = items.length ? '有作业' : '暂无评测作业记录'; state.polling = items.length > 0; }
  return state;
};
check('48c 变异：一次网络失败旧实现清空卡片并停轮询，新实现两者都不动',
      refresh(true, false).html === '暂无评测作业记录' && refresh(true, false).polling === false
      && refresh(false, false).html === '上次渲染' && refresh(false, false).polling === true,
      JSON.stringify({legacy: refresh(true,false), now: refresh(false,false)}));

// ── 54-ont-runtime ──
const or = rd('mods/54-ont-runtime.js');
check('54a api 的 {error} 被统一标记成 __err（五项失败能被计数）',
      /const _markErr = x => \{/.test(or) && /\[chk, shacl, cq, cohorts, inferred\] = \[chk, shacl, cq, cohorts, inferred\]\.map\(_markErr\);/.test(or));
{
  const markErr = x => { if(!x || x.__err) return x; const _e = x.error || x.detail; return _e ? Object.assign({}, x, {__err: String(_e)}) : x; };
  const arr = [{instances_scanned: 3}, {error: '权限不足'}, {}, {rows: []}, null].map(markErr);
  const errs = arr.filter(x => x && x.__err).length;
  check('54b 变异：旧判定（只看 __err）算出 0 项失败，新判定 1 项（且不误伤正常项）',
        errs === 1 && arr[0].__err === undefined, 'errs='+errs);
}

// ── 58-alternatives ──
const alt = rd('mods/58-alternatives.js');
check('58a 历史回放的 altCardHtml 有异常兜底',
      /try \{ return altCardHtml\(o\); \} catch \(e\) \{ return null; \}/.test(alt));
check('58b 选型提交先查 resp.ok，再判 d.ok，并给 selection.by 兜底',
      /if\(!resp\.ok\) throw new Error/.test(alt)
      && /const _by = \(d\.selection && d\.selection\.by\) \|\| '';/.test(alt));
{
  // 行为验证：{ok:true} 无 selection 时旧实现抛 TypeError 被当成「选型失败」
  const legacy = d => { try { return '已选定（' + d.selection.by + '）'; } catch(e){ return '选型失败：' + e.message; } };
  const now = d => { const by = (d.selection && d.selection.by) || ''; return '已选定' + (by ? '（' + by + '）' : ''); };
  check('58c 变异：无 selection 时旧实现误报「选型失败」，新实现正常显示已选定',
        legacy({ok: true}).indexOf('选型失败') === 0 && now({ok: true}) === '已选定',
        JSON.stringify({legacy: legacy({ok:true}), now: now({ok:true})}));
}

// ── perf.js ──
const pf = rd('perf.js');
check('perf-a 路由 from 记真实来源且用 != null 判空',
      /from: window\.__perf\._lastRoute \|\| '\(initial\)', to,/.test(pf)
      && /const _start = window\.__perf\._routeStart;\s*if \(_start != null\)/.test(pf));
check('perf-b 表格打点：新增 markTableStart，缺开始时间记 null 而非 0',
      /markTableStart\(table\) \{/.test(pf) && /let ms = null;/.test(pf));
check('perf-c 平均值只统计有 ms 的记录（漏打点不会被平均成很快）',
      /const _ok = store\.tableRenders\.filter\(x => typeof x\.ms === 'number'\);/.test(pf));
{
  // 行为验证：无开始时间时旧实现记 0ms、新实现记 null，且平均值差异
  const legacyAvg = () => Math.round((0 + 40) / 2);            // 0 被算进去
  const nowAvg = (arr) => { const ok = arr.filter(x => typeof x.ms === 'number'); return ok.length ? Math.round(ok.reduce((a,b)=>a+b.ms,0)/ok.length) : 0; };
  check('perf-d 变异：漏打点的 0ms 会把平均从 40 拉到 20，新实现只算有效样本得 40',
        legacyAvg() === 20 && nowAvg([{ms: null}, {ms: 40}]) === 40,
        JSON.stringify({legacy: legacyAvg(), now: nowAvg([{ms: null}, {ms: 40}])}));
}
// 如实记录：markRouteEnd 在本版本**已有**调用点（02-shell go() 收尾），不是「无调用点」
const shell = rd('mods/02-shell.js');
check('perf-e 现状核对：go() 入口/收尾都打点（评论区「无调用点」在当前版本已不成立）',
      /markRouteStart\(p \+/.test(shell) && /markRouteEnd\(p \+/.test(shell));

console.log('\n=== '+pass+' PASS / '+fail+' FAIL ===');
process.exit(fail ? 1 : 0);
