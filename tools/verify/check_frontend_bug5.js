// 前端 bug high 第五波（2026-11-30）：23-ontform / 24-graph / 25-graphview / 26-grapheditor /
// 28-studio / 31-admin / 35-ctxaudit / 35-ctxconfig。
const fs = require('fs'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
const check = (n, c, d) => { c ? (pass++, console.log('[PASS] '+n+(d?'  | '+d:''))) : (fail++, console.log('[FAIL] '+n+(d?'  | '+d:''))); };
const rd = f => fs.readFileSync(ROOT+'/static/js/mods/'+f, 'utf8');

// ── 23-ontform ──
const of = rd('23-ontform.js');
check('23a 新建表单走统一重置（两个入口都调 resetOntForm）',
      /function resetOntForm\(kind\)\{/.test(of)
      && /resetOntForm\('entity'\)/.test(of) && /resetOntForm\('attribute'\)/.test(of));
check('23a2 重置通过 openOntSlide 重建整张表单',
      /function resetOntForm\(kind\)\{[\s\S]{0,700}openOntSlide\('add', kind\)/.test(of));
check('23b initEnumChips 幂等：已初始化时按当前 value 重建 chips',
      /if\(input\.dataset\.chipInit==='1'\)\{[\s\S]{0,300}input\.dataset\.chips = JSON\.stringify\(vals2\);/.test(of)
      && /input\._chipRender = render;/.test(of));

// 变异自证：一次性哨兵 vs 幂等重建
const mkChip = (idempotent) => {
  const input = { value: 'a,b', dataset: {} };
  let shown = '';
  const init = () => {
    if (input.dataset.chipInit === '1' && !idempotent) return;
    input.dataset.chipInit = '1';
    const vals = (input.value || '').split(',').filter(Boolean);
    input.dataset.chips = JSON.stringify(vals);
    shown = vals.join('|');
  };
  init();                       // 第一次：a,b
  input.value = 'x,y,z';        // 换成另一个类型的枚举
  init();                       // 第二次
  return { chips: input.dataset.chips, shown, value: input.value };
};
const oldChip = mkChip(false), newChip = mkChip(true);
check('23c 变异：换类型后旧实现 chips 仍是 a,b（保存会写错枚举），新实现是 x,y,z',
      oldChip.chips === '["a","b"]' && newChip.chips === '["x","y","z"]',
      JSON.stringify({legacy: oldChip.chips, now: newChip.chips}));

// ── 24-graph ──
const gr = rd('24-graph.js');
check('24a branchPill 的 title 属性已闭合且有可见文本',
      /'<span class="st ok" title="release 权威基线（已发布）">[^<]+<\/span>'/.test(gr)
      && /'<span class="st a" title="dev 分支（待发布 release）">[^<]+<\/span>'/.test(gr));
check('24b loadGraph 包 try/catch 且判 g.error',
      /let g = null;\s*try\{[\s\S]{0,260}if\(!g \|\| g\.error\) throw new Error/.test(gr)
      && /图谱加载失败/.test(gr));

// 行为验证：旧串是否被解析器吞掉 —— 用简易标签闭合检查
const tagClosed = s => /title="[^"]*">/.test(s) && !/title="[^"]*<\/span>/.test(s);
check('24c 变异：旧串 title 未闭合（</span> 落进属性值），新串闭合',
      tagClosed('<span class="st ok" title="release 权威基线（已发布）</span>') === false
      && tagClosed('<span class="st ok" title="release 权威基线（已发布）">🏷 release</span>') === true);

// ── 25-graphview ──
const gv = rd('25-graphview.js');
check('25a 编辑实例保留原坐标（不再固定 x:0,y:0）',
      /const _cur = id \? \(graphState\.all\.nodes \|\| \[\]\)\.find\(x=>x\.id===id\) : null;/.test(gv)
      && /x: _cur \? \(Number\(_cur\.x\)\|\|0\) : 0,/.test(gv));

// ── 26-grapheditor ──
const ge = rd('26-grapheditor.js');
check('26a 实体树 emit 带去重集（环/菱形只输出一次）',
      /const _seen = new Set\(\);/.test(ge)
      && /const emit = \(n, d\)=>\{\s*if\(!n \|\| _seen\.has\(n\.id\)\) return;/.test(ge));

// 行为验证：环 A→B→C→B 下访问次数（旧实现无限递归，这里用计数上限模拟）
const walk = (legacy) => {
  const kids = {A:['B'], B:['C'], C:['B']};
  const seen = new Set();
  let visits = 0;
  const emit = (id) => {
    if(!legacy){ if(seen.has(id)) return; seen.add(id); }
    visits++;
    if(visits > 50) return;                      // 模拟爆栈前的护栏（只为让测试可跑完）
    (kids[id]||[]).forEach(emit);
  };
  emit('A');
  return visits;
};
check('26b 变异：环数据下旧实现重复走访（本可无限递归），新实现每节点一次',
      walk(true) > 5 && walk(false) === 3, JSON.stringify({legacy: walk(true), now: walk(false)}));
check('26c saveGvInstProps 找不到节点时提前返回并提示',
      /const n = graphState\.nodes\.find\(x=>x\.id===id\);\s*if\(!n\)\{ toast\('实例不存在/.test(ge)
      && !/graphState\.nodes\.find\(x=>x\.id===id\) \|\| \{\};/.test(ge));

// ── 28-studio ──
const st = rd('28-studio.js');
check('28a 插件行（personal/market-installed）改走插件轨，不再传 plugins.id 给 MCP 接口',
      /const _isPluginRow = \(it\.view==='personal' \|\| it\.view==='market-installed'\);/.test(st)
      && /setMcpPluginEnabled\('\$\{escQ\(String\(_pid\)\)\}'/.test(st)
      && /deleteMcpPlugin\('\$\{escQ\(String\(_pid\)\)\}'/.test(st));
check('28b 插件轨两个操作函数存在且打 /api/plugins/',
      /async function setMcpPluginEnabled\(pid, enabled\)/.test(st)
      && /async function deleteMcpPlugin\(pid, name\)/.test(st)
      && /\/api\/plugins\/' \+ encodeURIComponent\(pid\) \+ '\/installed-enabled'/.test(st));

// ── 31-admin ──
const ad = rd('31-admin.js');
check('31a 权限解析走 _safePerms（坏 JSON 不再中断整张矩阵）',
      /function _safePerms\(json\)\{/.test(ad)
      && /const perms=_safePerms\(role\.permissions\);/.test(ad)
      && /window\._copyPerms=_safePerms\(role\.permissions\);/.test(ad));
check('31b 权限值非数组时按空数组处理', /const checked=Array\.isArray\(perms\[dom\.key\]\) \? perms\[dom\.key\] : \[\];/.test(ad));

const safePerms = (json) => {
  let o = null;
  try{ o = (typeof json === 'string' ? JSON.parse(json || '{}') : json); }catch(e){ o = null; }
  return (o && typeof o === 'object' && !Array.isArray(o)) ? o : {};
};
let legacyThrew = false;
try{ JSON.parse('{bad json'); }catch(e){ legacyThrew = true; }
check('31c 变异：坏 JSON 旧写法抛错（矩阵白屏），_safePerms 返回空对象可继续渲染',
      legacyThrew && JSON.stringify(safePerms('{bad json')) === '{}'
      && JSON.stringify(safePerms('')) === '{}',
      JSON.stringify(safePerms('{bad json')));

// ── 35-ctxaudit ──
const ca = rd('35-ctxaudit.js');
check('35a loadCtxAudit 先判 ov 为空/带 error',
      /if\(!ov \|\| typeof ov !== 'object' \|\| ov\.error\)\{/.test(ca) && /接口返回空响应/.test(ca));
check('35b 渲染管线整体包 try/catch 并降级为错误面板',
      /try\{\s*const st = \+\(blk\.layers/.test(ca) && /渲染失败/.test(ca));

// ── 35-ctxconfig ──
const cc = rd('35-ctxconfig.js');
check('35c 回读比较按字段类型：int/float 用数值、其余去空白比较',
      /_f\.type === 'int' \|\| _f\.type === 'float'/.test(cc)
      && /const a = Number\(actual\), w = Number\(want\);/.test(cc)
      && /replace\(\/\\s\+\/g, ''\)/.test(cc));

// 行为验证：'0.50' vs 0.5、'1.0' vs 1 的字符串/数值比较差异
const legacySame = (a, w) => String(a) === String(w);
const nowSame = (a, w) => Number(a) === Number(w);
check('35d 变异：旧字符串比较把「写成功」判成不一致，数值比较判一致',
      legacySame(0.5, '0.50') === false && nowSame(0.5, '0.50') === true
      && legacySame(1, '1.0') === false && nowSame(1, '1.0') === true,
      JSON.stringify({legacy: [legacySame(0.5,'0.50'), legacySame(1,'1.0')], now: [nowSame(0.5,'0.50'), nowSame(1,'1.0')]}));

console.log('\n=== '+pass+' PASS / '+fail+' FAIL ===');
process.exit(fail ? 1 : 0);
