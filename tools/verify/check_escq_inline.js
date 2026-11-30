/* OCR critical（2026-11-30）：inline JS 字符串参数转义门禁。
 *
 * 两道判据：
 *  ① escQ 往返：注入串经 escQ → HTML 实体解码 → JS 求值，必须还原原文且**不执行**；
 *  ② 静态哨兵：全仓 inline handler（on*="...'${esc(...)}'..."）不得再用裸 esc/escA；
 *     且 49-convnav 的 fallback 不得是恒等函数。
 */
const fs = require('fs'), vm = require('vm'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { pass++; console.log('[PASS] ' + name + (detail ? '  | ' + detail : '')); }
  else { fail++; console.log('[FAIL] ' + name + (detail ? '  | ' + detail : '')); }
}

// ── ① escQ 定义与往返 ────────────────────────────────────────────────
const core = fs.readFileSync(ROOT + '/static/js/mods/01-core.js', 'utf8');
const m = core.match(/function escQ\(s\)\{[\s\S]*?\n\}/);
check('escQ 中央函数已在 01-core.js 定义', !!m);
if (!m) { console.log('\n=== 0 PASS / 1 FAIL ==='); process.exit(1); }
const ctx = { escapeAttribute: undefined };
vm.createContext(ctx);
vm.runInContext(m[0], ctx);

// 模拟浏览器：HTML 实体解码 → JS 字符串字面量求值。
// 先解码 &quot;/&lt;/&gt;/&amp;（顺序：&amp; 最后，避免二次解码）
function htmlDecode(s) {
  return s.replace(/&quot;/g, '"').replace(/&lt;/g, '<')
          .replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
const CASES = [
  ["x');alert(1);//", "单引号闭合 JS"],
  ['x" onmouseover="alert(1)', "双引号闭合属性"],
  ["a\\');alert(1)//", "反斜杠绕过"],
  ["a&b\"'<>", "混合特殊字符"],
  ["line1\nline2", "换行注入"],
  ["';window.__XSS=1;//", "可执行代码注入"],
];
for (const [inp, name] of CASES) {
  const q = ctx.escQ(inp);
  const decoded = htmlDecode(q);
  let val, err = null;
  try { val = vm.runInContext("'" + decoded + "'", ctx); }
  catch (e) { err = e.message; }
  check('escQ 往返：' + name, val === inp && !err,
        JSON.stringify({ q, val, err }));
}
// 变异自证：旧的裸 esc 对同一注入串确实闭合
const escMatch = core.match(/function esc\(s\)\{[\s\S]*?\n\}/);
vm.runInContext(escMatch[0], ctx);
const bad = ctx.esc("x');alert(1);//");
let escaped = true;
try { vm.runInContext("'" + bad + "'", ctx); } catch (e) { escaped = false; }
check('变异自证：裸 esc 产出的 JS 串确实闭合/报错（escQ 判据有区分力）',
      escaped === false || htmlDecode(bad).indexOf("');") >= 0,
      JSON.stringify(bad));

// ── ② 静态哨兵：inline handler 的**单引号 JS 字面量**内不得再用裸 esc/escA ──
// 注意：title="${esc(x)}" 这类 HTML 双引号属性里的 esc 是另一类 sink（本批不覆盖），
// 不能算进来 —— 否则哨兵假红，反而掩盖真问题。
const MODS = ROOT + '/static/js/mods';
let offenders = [];
for (const f of fs.readdirSync(MODS).filter(x => x.endsWith('.js'))) {
  const src = fs.readFileSync(MODS + '/' + f, 'utf8');
  let inBlockComment = false;
  src.split('\n').forEach((ln, i) => {
    // 跳过注释行（01-core.js 的 escQ 文档注释里含示例 f('${esc(name)}')）
    const trimmed = ln.trim();
    if (inBlockComment || trimmed.startsWith('//') || trimmed.startsWith('*')) {
      if (ln.indexOf('*/') >= 0) inBlockComment = false;
      return;
    }
    if (trimmed.startsWith('/*')) {
      if (ln.indexOf('*/') < 0) inBlockComment = true;
      return;
    }
    // 逐段抽出 on*="..." 的属性值（模板字符串里可能有多个 on*）
    const re = /\bon(?:click|change|mousedown|mouseup|dblclick|mouseenter|mouseover|input|keydown|submit)="([^"]*)"/g;
    let m;
    while ((m = re.exec(ln)) !== null) {
      const attr = m[1];
      // 单引号字面量内出现 ${esc(...)} / '+esc(...)+' ⇒ JS 字符串上下文用了不安全的 esc
      if (/'[^']*\$\{esc\(/.test(attr) || /'[^']*\$\{escA\(/.test(attr)
          || /\\'\s*\+\s*esc\(/.test(attr) || /\\'\s*\+\s*escA\(/.test(attr)) {
        offenders.push(f + ':' + (i + 1) + ' ' + attr.slice(0, 50));
      }
    }
  });
}
check('静态哨兵：inline handler 的单引号 JS 字面量内无裸 esc/escA',
      offenders.length === 0, offenders.slice(0, 12).join(' | '));

// 49-convnav fallback 不得是恒等函数
const nav = fs.readFileSync(MODS + '/49-convnav.js', 'utf8');
check('49-convnav fallback 为属性安全转义（非恒等）',
      !/return \(typeof esc === 'function'\) \? esc\(s\) : String\(s\)/.test(nav)
      && /&#39;/.test(nav));

// 09-impact 的 window.__simState 与 58 的中央 esc 已被另一会话修，回归确认
const imp = fs.readFileSync(MODS + '/09-impact.js', 'utf8');
check('回归：09-impact 的 window.__simState 仍挂载', /window\.__simState\s*=/.test(imp));
const alt = fs.readFileSync(MODS + '/58-alternatives.js', 'utf8');
check('回归：58-alternatives 仍用中央 esc（非恒等 fallback）',
      /typeof esc !== 'function'\) throw/.test(alt));

console.log('\n=== ' + pass + ' PASS / ' + fail + ' FAIL ===');
process.exit(fail ? 1 : 0);
