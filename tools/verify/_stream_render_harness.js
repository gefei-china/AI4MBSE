/* 流式渲染增量化 + 代码围栏 + 原文真源的门禁（2026-11-29 审查 #22/#23/#24）
 *
 * 纪律：直接 exec 11-pipeline.js 里的**真函数**（`_streamRawText` / `_renderStreamText`
 * 及其 helper），不复刻逻辑；DOM 用最小替身（只实现这几个函数用到的方法）。
 * 用法：node tools/verify/_stream_render_harness.js
 * 输出：最后一行 JSON {"checks":[{id,ok,detail}]}
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const FILE = path.resolve(__dirname, "../../static/js/mods/11-pipeline.js");
const src = fs.readFileSync(FILE, "utf8");
const start = src.indexOf("const _streamRawByEl = new WeakMap();");
const end = src.indexOf("function _flushTokens(){");
if (start < 0 || end < 0 || end <= start) {
  console.log(JSON.stringify({checks: [{id: "extract", ok: false, detail: "未找到流式渲染代码块"}]}));
  process.exit(1);
}
const block = src.slice(start, end);

class Txt {
  constructor(h) { this.html = String(h); this.parent = null; }
}
class El {
  constructor(tag) { this.tag = tag; this.children = []; this.className = ""; this.dataset = {}; this.parent = null; }
  _serialize() {
    const inner = this.children.map(c => (c.html !== undefined ? c.html : c._serialize())).join("");
    const cls = this.className ? ' class="' + this.className + '"' : "";
    return "<" + this.tag + cls + ">" + inner + "</" + this.tag + ">";
  }
  get innerHTML() {
    return this.children.map(c => (c.html !== undefined ? c.html : c._serialize())).join("");
  }
  set innerHTML(v) {
    this.children = [];
    if (v) { const t = new Txt(v); t.parent = this; this.children.push(t); }
  }
  set textContent(v) { this.innerHTML = String(v == null ? "" : v); }
  get textContent() { return this.innerHTML; }
  appendChild(n) { n.parent = this; this.children.push(n); return n; }
  insertBefore(n, ref) {
    n.parent = this;
    const i = this.children.indexOf(ref);
    if (i < 0) this.children.push(n); else this.children.splice(i, 0, n);
    return n;
  }
  insertAdjacentHTML(pos, html) {
    const t = new Txt(html);
    if (pos === "beforebegin" && this.parent) {
      const p = this.parent, i = p.children.indexOf(this);
      t.parent = p;
      p.children.splice(i < 0 ? p.children.length : i, 0, t);
    } else {
      this.children.push(t);
    }
  }
}

const ctx = {
  console,
  document: { createElement: (tag) => new El(tag) },
  // 与 05-markdown.js 同形的行级渲染（只覆盖本次断言用到的三类：标题 / 列表 / 段落）
  renderMdLine: (line) => {
    const t = String(line == null ? "" : line).trim();
    if (!t) return "";
    if (/^#{1,6}\s+/.test(t)) return "<h1 class=\"md-h\">" + t.replace(/^#+\s+/, "") + "</h1>";
    if (/^[-*]\s+/.test(t)) return "<div class=\"md-li\">" + t + "</div>";
    return "<p class=\"md-p\">" + t + "</p>";
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
// 追加一个访问器：const 声明不会挂到 context 上，只能在同脚本作用域里开个口子
vm.runInContext(block + "\n;globalThis.__setRaw = function(el, t){ _streamRawByEl.set(el, t); };",
  ctx, { filename: "11-pipeline.js#stream" });

const checks = [];
const rec = (id, ok, detail) => checks.push({ id, ok: !!ok, detail: detail === undefined ? "" : String(detail) });

// ── 1. 增量追加：已完成行的 DOM 节点不被重建 ──
const el = new El("div");
ctx._renderStreamText(el, "第一行\n第二行");
const firstPara = el.children[0];
const firstHtml = firstPara.html;
ctx._renderStreamText(el, "第一行\n第二行\n第三行");
rec("A1_首帧结构", firstHtml === "<p class=\"md-p\">第一行</p>", firstHtml);
rec("A2_已完成行不重建", el.children[0] === firstPara, "同一节点=" + (el.children[0] === firstPara));
rec("A3_新增行已追加", el.innerHTML.indexOf("第三行") >= 0, el.innerHTML);
rec("A4_行序正确",
  el.innerHTML.indexOf("第一行") < el.innerHTML.indexOf("第二行")
  && el.innerHTML.indexOf("第二行") < el.innerHTML.indexOf("第三行"), el.innerHTML);

// ── 2. 代码围栏：围栏内不参与 Markdown 解析 ──
const el2 = new El("div");
ctx._renderStreamText(el2, "```python\n# 这是注释\n- 不是列表\n```\n后文");
const h2 = el2.innerHTML;
rec("B1_围栏内不生成标题", h2.indexOf("<h1") < 0, h2);
rec("B2_围栏内不生成列表", h2.indexOf("md-li") < 0, h2);
rec("B3_围栏渲染为 pre", h2.indexOf("<pre class=\"md-code\"") >= 0, h2);
rec("B4_围栏内容保留", h2.indexOf("# 这是注释") >= 0 && h2.indexOf("- 不是列表") >= 0, h2);
rec("B5_围栏外恢复解析", h2.indexOf("<p class=\"md-p\">后文</p>") >= 0, h2);
const _fenceEl2 = el2.children.find(c => c.className === "md-code");
rec("B6_语言标注记录", !!_fenceEl2 && _fenceEl2.dataset.lang === "python",
  _fenceEl2 ? _fenceEl2.dataset.lang : "未找到 pre");

// ── 3. 流式生长中的围栏（未闭合）也要正确 ──
const el3 = new El("div");
ctx._renderStreamText(el3, "说明\n```js\nconst a = 1;\n# 还在写");
const h3 = el3.innerHTML;
rec("B7_未闭合围栏仍按代码渲染", h3.indexOf("<h1") < 0 && h3.indexOf("<pre class=\"md-code\"") >= 0, h3);
ctx._renderStreamText(el3, "说明\n```js\nconst a = 1;\n# 还在写\n```\n收尾段落");
const h3b = el3.innerHTML;
rec("B8_闭合后不再重复输出", (h3b.match(/<pre class="md-code"/g) || []).length === 1, h3b);
rec("B9_闭合后正文继续", h3b.indexOf("收尾段落") >= 0, h3b);
const _pre3 = h3b.match(/<pre class="md-code">([\s\S]*?)<\/pre>/);
rec("B10_闭合后 pre 内不残留围栏标记", !!_pre3 && _pre3[1].indexOf("```") < 0,
  _pre3 ? _pre3[1] : "未找到 pre");

// ── 5. 正在输入的围栏标记不应显示成正文段落 ──
const el5 = new El("div");
ctx._renderStreamText(el5, "前言\n```py");
rec("B11_尾行围栏标记不渲染为段落",
  el5.innerHTML.indexOf("```") < 0 && el5.innerHTML.indexOf("<p") >= 0, el5.innerHTML);

// ── 4. 原文真源（#24）──
const el4 = new El("div");
el4.textContent = "渲染后的HTML";
rec("C1_未登记时回落 textContent", ctx._streamRawText(el4) === "渲染后的HTML", ctx._streamRawText(el4));
ctx.__setRaw(el4, "原文\n```py\nx=1\n```");
rec("C2_登记后返回原始 Markdown", ctx._streamRawText(el4).indexOf("```py") >= 0, ctx._streamRawText(el4));
rec("C3_空节点安全", ctx._streamRawText(null) === "", ctx._streamRawText(null));

const failed = checks.filter(c => !c.ok);
console.log(JSON.stringify({ checks, pass: checks.length - failed.length, fail: failed.length }));
process.exit(failed.length ? 1 : 0);
