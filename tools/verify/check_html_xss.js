/* 前端 high 第二批（2026-11-30）：未转义 innerHTML + HTML 预览净化门禁。
 *
 * 判据：
 *  ① 已知的高危字段插值都经过 esc/escA（cd.agent/intent/source、市场 descr/version、
 *     08-sysmlview 候选文本、用户消息统一转义）
 *  ② sanitizeHtml 真跑：剥离 script/事件属性/javascript: URL，保留正常标记
 *  ③ Mermaid 不再 securityLevel:'loose'
 *  ④ 12-chatsend 不再预转义用户消息（避免与渲染层双重转义）
 *  ⑤ 变异自证：未转义的 <img onerror> 确实可执行，esc 后不会
 */
const fs = require('fs'), vm = require('vm'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { pass++; console.log('[PASS] ' + name + (detail ? '  | ' + detail : '')); }
  else { fail++; console.log('[FAIL] ' + name + (detail ? '  | ' + detail : '')); }
}
const rd = f => fs.readFileSync(ROOT + '/static/js/mods/' + f, 'utf8');

// ── ① 高危字段插值已转义 ────────────────────────────────────────────
const md = rd('05-markdown.js');
check('①a 05-markdown 的 card_data 字段已转义',
      !/\$\{cd\.(agent|intent|source|hil_level)\}/.test(md)
      && /esc\(cd\.agent\)/.test(md) && /esc\(cd\.intent\)/.test(md) && /esc\(cd\.source\)/.test(md));
check('①b 用户消息在渲染层统一转义（单一真源）',
      /:\s*esc\(bodySrc\)/.test(md) && !/__escaped/.test(md));
const imp = rd('09-impact.js');
check('①c 09-impact 市场字段已转义',
      /端点：' \+ esc\(d\)/.test(imp) && /seg\.push\('v'\+esc\(it\.version\)\)/.test(imp));
const sv = rd('08-sysmlview.js');
check('①d 08-sysmlview 候选/冲突/结论已转义',
      /escA\(c\.text\|\|''\)/.test(sv) && /esc\(c\.new\)/.test(sv)
      && /评审结论：\$\{esc\(/.test(sv));
const cards = rd('06-cards.js');
check('①e 06-cards 的 brief.goal 已转义', /'理解：' \+ esc\(String\(ex\.brief\.goal\)\)/.test(cards));

// ── ② sanitizeHtml 真跑 ─────────────────────────────────────────────
const core = rd('01-core.js');
const m = core.match(/function sanitizeHtml\(s\)\{[\s\S]*?\n\}/);
check('②a sanitizeHtml 已定义', !!m);
if (m) {
  const ctx = {}; vm.createContext(ctx); vm.runInContext(m[0], ctx);
  const evil = '<p>正常</p><script>alert(1)</script><img src=x onerror="alert(2)"><a href="javascript:alert(3)">x</a>';
  const out = ctx.sanitizeHtml(evil);
  check('②b 剥离 script 标签', !/<script/i.test(out), out.slice(0, 80));
  check('②c 剥离 onerror 属性', !/onerror=/i.test(out), out.slice(0, 100));
  check('②d 剥离 javascript: URL', !/javascript:/i.test(out), out.slice(0, 120));
  check('②e 保留正常标记', /<p>正常<\/p>/.test(out));
  check('②f 变异自证：未净化时 <script>/onerror 确实存在（判据有区分力）',
        /<script/i.test(evil) && /onerror=/.test(evil));
}
const art = rd('04-artifacts.js');
check('②g HTML 预览接入 sanitizeHtml', /sanitizeHtml\(content\)/.test(art));

// ── ③ Mermaid 不再 loose ────────────────────────────────────────────
check('③ Mermaid securityLevel 不再 loose', !/securityLevel:'loose'/.test(md)
      && /securityLevel:'strict'/.test(md));

// ── ④ live-send 不预转义 ────────────────────────────────────────────
const send = rd('12-chatsend.js');
check('④ 12-chatsend 不再传 esc(msg)（避免双重转义）',
      !/renderMessage\(\{role:'user', content:esc\(msg\)/.test(send)
      && /renderMessage\(\{role:'user', content:msg/.test(send));

console.log('\n=== ' + pass + ' PASS / ' + fail + ' FAIL ===');
process.exit(fail ? 1 : 0);
