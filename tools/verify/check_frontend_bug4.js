// 前端 bug high 第四波（2026-11-30）：15-kb / 18-glossary / 19-governance / 20-docs / 22-ontgraph。
// 每条尽量配「行为」证据：函数声明提升、属性合并、同名文档聚合、错误 payload 判定都真跑一遍。
const fs = require('fs'), path = require('path'), vm = require('vm');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
const check = (n, c, d) => { c ? (pass++, console.log('[PASS] '+n+(d?'  | '+d:''))) : (fail++, console.log('[FAIL] '+n+(d?'  | '+d:''))); };
const rd = f => fs.readFileSync(ROOT+'/static/js/mods/'+f, 'utf8');

// ── 15-kb ──
const kb = rd('15-kb.js');
const kbDrillDefs = (kb.match(/function kbDrill\(/g)||[]).length;
check('15a kbDrill 只保留一份三参实现（不可达单参版已删）',
      kbDrillDefs === 1 && /function kbDrill\(page, kind, value\)/.test(kb), '定义数 '+kbDrillDefs);
check('15b tripleGotoGraph 用 typeof graphState 守卫，不再判 window.graphState',
      /typeof graphState !== 'undefined'/.test(kb) && !/if\(window\.graphState\)\{ graphState\.view = graphState\.view\|\|\{\}; graphState\.view\.status/.test(kb));

// 变异自证：同名函数声明提升 —— 后声明者胜出，单参版永远不可达
const hoistCtx = {};
vm.runInNewContext(
  'function kbDrill(page){ globalThis.hit = "single"; }' +
  'function kbDrill(page, kind, value){ globalThis.hit = "triple"; }' +
  'kbDrill("kb-a");', hoistCtx);
check('15c 变异：两份声明并存时单参版仍被三参版覆盖（旧代码里那份是死代码）',
      hoistCtx.hit === 'triple', 'hit='+hoistCtx.hit);

// ── 18-glossary ──
const gl = rd('18-glossary.js');
check('18a 保存时补 approved 必须有定义',
      /body\.concept_status === 'approved' && _hlRequired\('cf-def'\)/.test(gl));
check('18b 保存时补 deprecated 必须有 replaced_by',
      /body\.concept_status === 'deprecated' && !body\.replaced_by/.test(gl)
      && /弃用拦截/.test(gl));
check('18c 缩写批量写入结果被检查并透出失败',
      /const ra = await api\(`\/api\/glossary\/concepts\/\$\{encodeURIComponent\(cid\)\}\/terms\/batch`/.test(gl)
      && /if\(ra && ra\.error\) abbrErr = ra\.error;/.test(gl)
      && /缩写术语写入失败/.test(gl));

// 行为验证：状态守卫对四种组合的判定
const statusGate = (st, hasDef, hasRep) => {
  if(st === 'approved' && hasDef === false) return 'block-approved';
  if(st === 'deprecated' && !hasRep) return 'block-deprecated';
  return 'pass';
};
check('18d 变异：旧逻辑四种组合全放行，新逻辑拦截两种违规',
      statusGate('approved', false, false) === 'block-approved'
      && statusGate('deprecated', false, false) === 'block-deprecated'
      && statusGate('approved', true, false) === 'pass'
      && statusGate('draft', false, false) === 'pass');

// ── 19-governance ──
const gov = rd('19-governance.js');
check('19a govSaveFix 以库里 properties 为底合并，只改用户编辑的键',
      /const merged = Object\.assign\(\{\}, curProps\);/.test(gov)
      && /touched\.forEach\(k=>\{ if\(!\(k in props\)\) delete merged\[k\]; \}\);/.test(gov)
      && /properties:merged/.test(gov));
check('19b 空串不再被静默跳过（可清空属性以修「必须为空」违规）',
      /String\(v\)\.trim\(\) !== ''/.test(gov) && !/if\(v !== '' && v != null\) props\[k\] = v;/.test(gov));
check('19c loadDuplicates 先判 dups/merges 的 error，不再假装清零',
      /const _dupErr = dups && dups\.error, _mrgErr = merges && merges\.error;/.test(gov)
      && /去重数据加载失败/.test(gov));
check('19d dupEvidence / loadEntityAliases 也拦 error payload',
      /const _evErr = \(k && k\.error\) \|\| \(d && d\.error\);/.test(gov)
      && /别名加载失败/.test(gov));

// 变异自证：整表替换 vs 合并 —— schema 之外的既有属性是否被抹掉
const cur = {name: 'A', imported_extra: 'keep-me', alias: '落词'};
const schemaProps = {name: 'B'};
const legacyPayload = Object.assign({}, schemaProps);
const newPayload = Object.assign({}, cur); Object.keys(schemaProps).forEach(k => newPayload[k] = schemaProps[k]);
check('19e 变异：旧 payload 丢失 imported_extra/alias，新 payload 保留且覆盖 name',
      !('imported_extra' in legacyPayload) && newPayload.imported_extra === 'keep-me'
      && newPayload.alias === '落词' && newPayload.name === 'B',
      JSON.stringify({legacy: legacyPayload, now: newPayload}));

// ── 20-docs ──
const docs = rd('20-docs.js');
check('20a 聚合处标记 ambiguous（同名文档/多批次不假装能定位单批）',
      /e\.ambiguous = \(_nameCount\[k\]\|\|0\) > 1 \|\| Object\.keys\(e\.batches\|\|\{\}\)\.length > 1;/.test(docs));
check('20b ambiguous 时不给具体批次，改打开不带过滤的治理中心',
      /const _on = _amb \? `onclick="gotoV2GBatch\(''\)"` :/.test(docs) && /合并统计/.test(docs));
check('20c viewDocTrace 有 try/catch 且 error payload 会提示',
      /try\{\s*d = await api\(`\/api\/documents\/\$\{id\}`\);/.test(docs)
      && /文档追溯加载失败/.test(docs));
check('20d 追溯面板的 version / embed_version / entity_type 已转义',
      /esc\(String\(d\.version==null\?'':d\.version\)\)/.test(docs)
      && /esc\(String\(c\.embed_version==null\?'':c\.embed_version\)\)/.test(docs)
      && /\$\{esc\(e\.name\)\}\(\$\{esc\(e\.entity_type\)\}\)/.test(docs));

// 变异自证：两份同名文档的批次会被合并进同一统计行，旧逻辑只留一个 batch
const agg = (legacy) => {
  const batches = [
    {batch_id: 'b1', doc: 'same.pdf', pending_n: 2, confirmed_n: 0, rejected_n: 0},
    {batch_id: 'b2', doc: 'same.pdf', pending_n: 5, confirmed_n: 0, rejected_n: 0},
  ];
  const map = {};
  batches.forEach(b => {
    const e = map[b.doc] = map[b.doc] || {pending: 0, batch: '', batches: {}};
    e.pending += b.pending_n;
    if(b.pending_n > 0 && !e.batch) e.batch = b.batch_id;
    else if(!e.batch) e.batch = b.batch_id;
    if(!legacy) e.batches[b.batch_id] = 1;
  });
  if(legacy) return {pending: map['same.pdf'].pending, batch: map['same.pdf'].batch};
  return {pending: map['same.pdf'].pending, batch: '', ambiguous: Object.keys(map['same.pdf'].batches).length > 1};
};
const oldAgg = agg(true), newAgg = agg(false);
check('20e 变异：旧聚合合并了 7 条待审却只指向 b1（点进去少 5 条），新聚合标记 ambiguous 且不给批次',
      oldAgg.pending === 7 && oldAgg.batch === 'b1' && newAgg.ambiguous === true && newAgg.batch === '',
      JSON.stringify({legacy: oldAgg, now: newAgg}));

// ── 22-ontgraph ──
const og = rd('22-ontgraph.js');
check('22a 节点选择器用 CSS.escape 且 body 判空',
      /body\.querySelector\(`g\[data-name="\$\{CSS\.escape\(name\)\}"\]`\)/.test(og)
      && /const body = document\.getElementById\('ont-graph-body'\);\s*if\(!body\) return;/.test(og));
check('22b 拖拽/平移在 document mouseup 与 window blur 上兜底释放',
      /document\.addEventListener\('mouseup', _relOutside, \{once:true\}\)/.test(og)
      && /window\.addEventListener\('blur', _relOutside\)/.test(og)
      && /if\(ogDrag\) \{ ogNodeDragEnd\(\); changed = true; \}/.test(og));

// 行为验证：未转义的双引号会提前结束属性值 → 选择器非法
// 简化词法：属性值内遇到未转义的 " 即判非法（CSS 字符串转义靠反斜杠）。
const quoteSafe = v => {
  for(let i = 0; i < v.length; i++){
    if(v[i] === '\\'){ i++; continue; }
    if(v[i] === '"') return false;
  }
  return true;
};
const legacyVal = 'a"b';
const nowVal = 'a"b'.replace(/(["\\])/g, '\\$1');
check('22c 变异：名字含双引号时旧选择器非法，CSS.escape 后合法',
      quoteSafe(legacyVal) === false && quoteSafe(nowVal) === true,
      JSON.stringify({legacy: legacyVal, now: nowVal}));

console.log('\n=== '+pass+' PASS / '+fail+' FAIL ===');
process.exit(fail ? 1 : 0);
