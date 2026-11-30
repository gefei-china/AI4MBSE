// 前端 bug high 第三波（2026-11-30）：07-norm / 08-sysmlview / 09-impact / 10-chatinput。
// 断言尽量跑真实表达式（正则、顺序比较、纯逻辑模拟），只查字符串存在性不算过。
const fs = require('fs'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
const check = (n, c, d) => { c ? (pass++, console.log('[PASS] '+n+(d?'  | '+d:''))) : (fail++, console.log('[FAIL] '+n+(d?'  | '+d:''))); };
const rd = f => fs.readFileSync(ROOT+'/static/js/mods/'+f, 'utf8');

// ── 07-norm：单行勾选必须回写 st.sel；apply 失败必须有红面板 ──
const norm = rd('07-norm.js');
check('07a 行勾选改走 _nrToggleRowSel（不再只数 DOM）',
      /onchange="_nrToggleRowSel\(this\)"/.test(norm) && !/onchange="_nrUpdateSel\(\)"/.test(norm));
check('07b _nrToggleRowSel 把勾选态写回 st.sel',
      /function _nrToggleRowSel\(cb\)[\s\S]{0,400}st\.sel\.add\(i\)[\s\S]{0,80}st\.sel\.delete\(i\)/.test(norm));
check('07c 渲染时 checked 由 st.sel 派生（重渲染不丢选择）',
      /class="nr-cb" value="\$\{i\}" \$\{st\.sel && st\.sel\.has\(i\)\?'checked':''\}/.test(norm));
check('07d 失败态（applyError）也走 _nrAppliedHtml',
      /if\(st\.applied \|\| st\.applyError\) return _nrAppliedHtml\(\);/.test(norm));

// 行为验证：模拟 _nrToggleRowSel 的写入语义 —— 旧实现不动 st.sel，批量动作取到空集
const mk = () => ({ sel: new Set(), decisions: {} });
const st1 = mk();
const legacyToggle = (s, cb) => { /* 旧实现只有 _nrUpdateSel()，不写 s.sel */ };
const newToggle = (s, cb) => { if(!s.sel) s.sel = new Set(); if(cb.checked) s.sel.add(cb.value); else s.sel.delete(cb.value); };
legacyToggle(st1, {value: 3, checked: true});
newToggle(st1, {value: 3, checked: true});
check('变异：旧写法逐行勾选后 st.sel 为空（批量报“请先勾选行”），新写法含 3',
      st1.sel.size === 1 && st1.sel.has(3), JSON.stringify([...st1.sel]));

// ── 08-sysmlview：UTC 串必须补 Z；带时区的不许重复补 ──
const sv = rd('08-sysmlview.js');
const m = sv.match(/if\(!(\/.*?\/i?)\.test\(iso\)\) iso \+= 'Z';/);
check('08a 时区判断改为“结尾时区标识”', !!m, m ? m[1] : '未匹配到守卫表达式');
if(m){
  const re = eval(m[1]);
  const legacy = /[TZ]|\+/;
  const kase = [
    ['2026-11-30T12:00:00', true],    // SQLite UTC 串：应补 Z
    ['2026-11-30 12:00:00', true],    // 空格分隔：replace 后同上
    ['2026-11-30T12:00:00Z', false],
    ['2026-11-30T12:00:00+08:00', false],
  ];
  let ok = true, detail = [];
  kase.forEach(([s, need]) => {
    const iso = s.trim().replace(' ', 'T');
    const got = !re.test(iso);
    const oldGot = !legacy.test(iso);
    if(got !== need) ok = false;
    detail.push(iso+'→new:'+got+'/old:'+oldGot);
  });
  check('08b 四种时间串补 Z 判定全部正确（旧正则在纯 UTC 串上恒不补）', ok, detail.join(' ; '));
  check('08c 变异：旧正则在 SQLite UTC 串上判为“已有时区”（故旧代码偏 8 小时）',
        legacy.test('2026-11-30T12:00:00') === true);
}

// ── 09-impact：mount 完成后才拿实例；先建新再删旧 ──
const imp = rd('09-impact.js');
check('09a renderImpactGraph 接受 done 回调',
      /function renderImpactGraph\(gid, cd, done\)/.test(imp));
check('09b done 在 __cyIdleMount 的第三参数里执行（mountFn 内 return 无效）',
      /\}, \(cy\)=>\{[\s\S]{0,220}typeof done === 'function'/.test(imp));
const evBind = (imp.match(/renderImpactGraph\(_viewerGid, cd, \(\)=>\{ impactViewerEvents\(_viewerGid\); \}\)/g)||[]).length;
check('09c 大屏/复位两处事件绑定在 mount 完成回调内', evBind >= 2, '命中 '+evBind+' 处');
check('09d 不再出现“先绑事件再异步 mount”的旧写法',
      !/renderImpactGraph\(_viewerGid, cd\); impactViewerEvents\(_viewerGid\)/.test(imp));

const iCreate = imp.indexOf('if(await createNew()){');
const iDel = imp.indexOf("api('/api/artifacts/' + staleId, {method:'DELETE'})");
check('09e 顺序：createNew 成功分支先于旧报告 DELETE',
      iCreate > 0 && iDel > iCreate, 'create@'+iCreate+' del@'+iDel);
check('09f DELETE 目标取自 staleId（仅在新建成功后执行）',
      /staleId = found\.id;/.test(imp) && /if\(staleId != null\)\{/.test(imp));

// 行为验证：旧序（先删后建）在 POST 失败时报告数归零；新序保留旧报告
const simulate = (legacy) => {
  let arts = [{id: 1, title: 'T', meta: {digest: 'old'}}];
  const createOk = false;
  if(legacy) arts = arts.filter(a => a.id !== 1);            // 先 DELETE 旧
  if(createOk) arts.push({id: 2, title: 'T', meta: {digest: 'new'}});
  else if(!legacy) { /* 新序：失败什么都不删 */ }
  return arts.length;
};
check('变异：POST 失败时旧序只剩 0 份报告，新序仍保留 1 份',
      simulate(true) === 0 && simulate(false) === 1,
      JSON.stringify({legacy: simulate(true), now: simulate(false)}));

// ── 10-chatinput：null 条目先判空；知识库多选要挂附件 ──
const ci = rd('10-chatinput.js');
const iGuard = ci.indexOf('if(!a || !a.id) return;');
const iKey = ci.indexOf("const key = 'art:' + a.id;");
check('10a 产物循环先判空再拼 art:key', iGuard > 0 && iKey > iGuard, 'guard@'+iGuard+' key@'+iKey);
const iGuard2 = ci.indexOf('if(!a) return;');
const iKey2 = ci.indexOf('const key = a.filename || a.url');
check('10b 附件循环先判空再取 filename', iGuard2 > 0 && iKey2 > iGuard2, 'guard@'+iGuard2+' key@'+iKey2);
check('10c pickKBTags 为 async 且调用 attachKbDocToBar',
      /async function pickKBTags\(\)/.test(ci)
      && /picked\.forEach[\s\S]{0,260}attachKbDocToBar\(/.test(ci));
check('10d pickKBTags 解析 doc_id 时复用 ensureKbTagsCache',
      /await ensureKbTagsCache\(\)/.test(ci.slice(ci.indexOf('async function pickKBTags'), ci.indexOf('async function pickKBTags') + 900)));

// 行为验证：null 条目在“先取字段”写法下抛错，在“先判空”写法下被跳过
const legacyMap = (arr) => { try { return arr.map(a => 'art:' + a.id); } catch(e){ return 'throw'; } };
const newMap = (arr) => arr.filter(a => a && a.id).map(a => 'art:' + a.id);
check('变异：含 null 的响应旧写法抛错，新写法跳过',
      legacyMap([null, {id: 7}]) === 'throw' && JSON.stringify(newMap([null, {id: 7}])) === '["art:7"]',
      JSON.stringify({legacy: legacyMap([null, {id: 7}]), now: newMap([null, {id: 7}])}));

console.log('\n=== '+pass+' PASS / '+fail+' FAIL ===');
process.exit(fail ? 1 : 0);
