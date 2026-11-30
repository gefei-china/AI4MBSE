/* 前端 high（2026-11-30）：HTML 属性转义 + 文本节点回归门禁。
 *
 * 三道判据：
 *  ① HTML 属性（title/value/alt/placeholder/data-xxx/id/src/href）里不得用裸 esc()
 *     （它不转义 "，可闭合属性注入）；应统一 escA()。
 *  ② 文本节点（>...< ）里不得用 escQ()（它会产生 \' 字面反斜杠，显示错）；应 esc()
 *     —— 这是上一批 inline JS 收敛时引入的回归，本批修掉。
 *  ③ 注册脚本 covEsc 别名必须委托 escA 而非 esc。
 *  ④ 变异自证：esc 对含 " 的属性值确实闭合、escA 不会。
 */
const fs = require('fs'), vm = require('vm'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { pass++; console.log('[PASS] ' + name + (detail ? '  | ' + detail : '')); }
  else { fail++; console.log('[FAIL] ' + name + (detail ? '  | ' + detail : '')); }
}

const MODS = ROOT + '/static/js/mods';
let attrBad = [], textBad = [];
for (const f of fs.readdirSync(MODS).filter(x => x.endsWith('.js'))) {
  const src = fs.readFileSync(MODS + '/' + f, 'utf8');
  let inComment = false;
  src.split('\n').forEach((ln, i) => {
    const t = ln.trim();
    if (inComment || t.startsWith('//') || t.startsWith('*')) {
      if (ln.indexOf('*/') >= 0) inComment = false;
      return;
    }
    if (t.startsWith('/*')) { if (ln.indexOf('*/') < 0) inComment = true; return; }
    // ① HTML 属性里的裸 esc(
    const attrRe = /\b(title|alt|placeholder|value|data-[a-z0-9-]+|id|src|href)="([^"]*)"/g;
    let m;
    while ((m = attrRe.exec(ln)) !== null) {
      if (/\$\{esc\(/.test(m[2])) attrBad.push(f + ':' + (i + 1) + ' ' + m[2].slice(0, 40));
    }
    // ② 文本节点里的 escQ(（>+静态+${escQ(）+静态+<）
    const textRe = />([^<"]*?)\$\{escQ\(([^}]*)\)\}([^<"]*?)</g;
    let m2;
    while ((m2 = textRe.exec(ln)) !== null) {
      textBad.push(f + ':' + (i + 1) + ' ' + m2[2].slice(0, 40));
    }
  });
}
check('① HTML 属性内无裸 esc()（双引号需 escA）', attrBad.length === 0,
      attrBad.slice(0, 10).join(' | '));
check('② 文本节点内无 escQ()（会产生 \\\' 字面反斜杠）', textBad.length === 0,
      textBad.slice(0, 10).join(' | '));

// ③ covEsc 别名委托 escA
const cov = fs.readFileSync(MODS + '/39-coverage.js', 'utf8');
check('③ covEsc 委托 escA（而非裸 esc）',
      /function covEsc\(s\)\s*\{\s*return escA\(/.test(cov));

// ④ 变异自证：esc 不防属性闭合，escA 防
const core = fs.readFileSync(MODS + '/01-core.js', 'utf8');
const ctx = {};
vm.createContext(ctx);
for (const name of ['esc', 'escA', 'escQ']) {
  const m = core.match(new RegExp('function ' + name + '\\(s\\)\\{[\\s\\S]*?\\n\\}'));
  if (m) vm.runInContext(m[0], ctx);
}
const evil = 'x" onmouseover="alert(1)';
const rawAttr = '<div title="' + ctx.esc(evil) + '">';
const safeAttr = '<div title="' + ctx.escA(evil) + '">';
// esc 版：属性值在第一个 " 处闭合，出现 onmouseover 属性
// 判据要认「属性闭合」形态 " onmouseover="，而不是裸子串 onmouseover=
// （escA 版里 onmouseover=&quot; 仍含该子串但并未形成新属性）。
check('④ 变异自证：esc 对含 " 的值确实闭合属性（判据有区分力）',
      rawAttr.indexOf('" onmouseover="') >= 0 && safeAttr.indexOf('" onmouseover="') < 0,
      JSON.stringify({ raw: rawAttr, safe: safeAttr }));

console.log('\n=== ' + pass + ' PASS / ' + fail + ' FAIL ===');
process.exit(fail ? 1 : 0);
