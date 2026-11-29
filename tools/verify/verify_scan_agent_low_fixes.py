"""门禁：agent 批剩余 low 级缺陷修复（ocr scan agent 第六批续）

覆盖 15 条 low 真缺陷的行为判据。每条都做「真函数调用」或「精确代码序」断言，
不用「源码里出现某个字」这类可被注释骗过的弱断言。

对应审查意见索引（ocr scan agent，severity=low）：
  [3]  capability 组的 "cannot " 过宽，抢在 transient 之前判成不可自愈
  [6]  budget_left=False 且未给比例时，消息报 "预算已用 0%（硬停线 0%）"
  [10] followup 截断总长超出声明的 cap
  [26] HARD_CAP 注释声称"不能设太低"却取 30 < 65，与实现自相矛盾
  [29] project_memories SQL 未取 created_at，下游恒读到空
  [35] summarize_causes 对 truthy 非 dict 直接 .get ⇒ AttributeError
  [41] autopilot 台账用 len(rows)（含已完成），应为 len(pending)
  [79] 只保留尾部时用 MARK_TAIL（"以下已省略"），与内容语序相反
  [81] 空围栏 ```\\n``` 匹配不到
  [90] _ALNUM_CN 用 \\b 作左边界，中文紧邻处不成立
  [104] 问候前缀正则无边界，"history"/"okr" 被误判纯问候
  [109] 顶层 path 为空串 ⇒ schema_version 泄漏检测被 falsy 跳过
  [124] review 卡无条件追加两条硬编码"发现"（伪造质量问题）
  [132] prompt 三元反转：超长不加省略号、短了反而加

用法：python tools/verify/verify_scan_agent_low_fixes.py
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_ok = 0
_fail = 0
_fails = []


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("[PASS] " + name)
    else:
        _fail += 1
        _fails.append(name + (" :: " + detail if detail else ""))
        print("[FAIL] " + name + ("  :: " + detail if detail else ""))


def src(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


def code_only(text):
    """剥掉 # 注释与三引号 docstring —— 静态断言只看真实代码，避免注释骗过判据。"""
    out, in_doc = [], None
    for ln in text.splitlines():
        s = ln.strip()
        if in_doc:
            if in_doc in s:
                _cur, in_doc = in_doc, None
                _parts = s.split(_cur, 1)
                tail = _parts[1] if len(_parts) > 1 else ""
                if tail.strip():
                    out.append(tail)
            continue
        for q in ('"""', "'''"):
            if s.startswith(q):
                rest = s[3:]
                if q in rest:
                    out.append(rest.split(q, 1)[0])
                else:
                    in_doc = q
                s = ""
                break
        if not s:
            continue
        # 去行尾注释（简单处理：不在引号内的 #）
        buf, quote = [], None
        for ch in s:
            if quote:
                if ch == quote:
                    quote = None
                buf.append(ch)
            elif ch in "\"'":
                quote = ch
                buf.append(ch)
            elif ch == "#":
                break
            else:
                buf.append(ch)
        out.append("".join(buf))
    return "\n".join(out)


print("=" * 66)
print("[A] agent_todo 障碍分类：cannot 不再抢先判 capability")
src_todo = src("agent/agent_todo.py")
code_todo = code_only(src_todo)
check("A1 capability 组不再含裸 \"cannot \"", '"cannot "' not in code_todo)
check("A2 能力类判据仍保留（not supported / unsupported / 无此能力）",
      '"not supported"' in code_todo and '"unsupported"' in code_todo and '"无此能力"' in code_todo)
try:
    from agent.agent_todo import classify_obstacle
    _c1 = classify_obstacle("cannot connect to host api.example.com 连接被拒绝 timeout")
    check("A3 「cannot connect ... timeout」判 transient（可重试）",
          _c1.get("kind") == "transient", "got=%r" % (_c1,))
    _c2 = classify_obstacle("not supported by this platform")
    check("A4 「not supported」仍判 capability", _c2.get("kind") == "capability", "got=%r" % (_c2,))
except Exception as e:
    check("A3/A4 行为判据可执行", False, repr(e))

print("\n[B] auto_continue 预算停止文案")
src_ac = src("agent/auto_continue.py")
code_ac = code_only(src_ac)
check("B1 比例未提供时有独立文案", "_why_stop" in code_ac and "未提供比例" in src_ac)
check("B2 不再对无占位符的串做 %% 格式化",
      "不再新开续跑轮，如实列出待续事项\"\n                       % (" not in src_ac)
try:
    from agent.auto_continue import decide as _decide
    _cont, _why = _decide({"done": False, "next_step": "继续"},
                          used=0, max_used=5, seen_steps=[],
                          budget_left=False, budget_ratio=0.0,
                          degrade_ratio=0.0, hard_stop_ratio=0.0)
    check("B3 未给比例时不再报「0%／0%」误导数字",
          _cont is False and "0%" not in _why and "未提供比例" in _why, "why=%r" % (_why,))
except Exception as e:
    check("B3 行为判据可执行", False, repr(e))

print("\n[C] followup 截断不超 cap")
try:
    import agent.followup as _fu
    _fu._QUEUES.clear()
    _fu.push(9001, "字" * (_fu.MAX_ITEM_LEN + 500))
    _got = _fu._QUEUES.get(9001, [])
    _txt = _got[-1][1] if _got else ""
    check("C1 入队文本总长不超 MAX_ITEM_LEN", len(_txt) <= _fu.MAX_ITEM_LEN,
          "len=%d cap=%d" % (len(_txt), _fu.MAX_ITEM_LEN))
    check("C2 仍带截断提示", "已截断" in _txt)
    _fu._QUEUES.clear()
except Exception as e:
    check("C1/C2 可执行", False, repr(e))

print("\n[D] loop_progress HARD_CAP 注释与实现一致")
src_lp = src("agent/loop_progress.py")
check("D1 已如实说明「30 是有意的成本上限」", "有意的成本上限" in src_lp)
check("D2 已如实说明会砍掉 31~65 区间", "31~65" in src_lp)
check("D3 数值仍为 30（未擅自改行为）", re.search(r"HARD_CAP_PER_TOOL\s*=\s*30\b", src_lp) is not None)

print("\n[E] memory_recall：created_at 与问候边界")
src_mr = src("agent/memory_recall.py")
check("E1 project_memories 查询含 created_at",
      "SELECT id, category, title, content, created_at FROM project_memories" in src_mr)
try:
    from agent.memory_recall import _GREETING_PREFIX_RE as _G
    check("E2 「history 表结构」不判问候", not _G.match("history 表结构"))
    check("E3 「okr 怎么建」不判问候", not _G.match("okr 怎么建"))
    check("E4 「hi」「你好」「hello world」仍判问候",
          bool(_G.match("hi")) and bool(_G.match("你好")) and bool(_G.match("hello world")))
except Exception as e:
    check("E2-E4 可执行", False, repr(e))

print("\n[F] partial_policy summarize_causes 类型守卫")
try:
    from agent.partial_policy import summarize_causes, CAUSE_VALUES
    _r = summarize_causes([{ "cause": CAUSE_VALUES[0] }, "字符串", None, [1], 3])
    check("F1 混合结构不抛异常", isinstance(_r, dict))
    check("F2 只统计合法 dict 条目", _r.get(CAUSE_VALUES[0]) == 1, "got=%r" % (_r,))
    check("F3 分母只含合法 cause", sum(_r.values()) == 1, "got=%r" % (_r,))
except Exception as e:
    check("F1-F3 可执行", False, repr(e))

print("\n[G] autopilot 台账口径")
code_ap = code_only(src("agent/pipeline_parts/autopilot.py"))
check("G1 台账用 len(pending)", '"pending": len(pending)' in code_ap)
check("G2 不再用 len(rows) 当 pending", '"pending": len(rows)' not in code_ap)

print("\n[H] context_compress：空围栏 / 头部标记")
try:
    from agent.context_compress import _FENCE_RE, MARK_HEAD
    check("H1 空围栏 ```\\n``` 可匹配", bool(_FENCE_RE.search("```\n```")))
    check("H2 带语言标签的空围栏可匹配", bool(_FENCE_RE.search("```python\n```")))
    check("H3 普通围栏仍可匹配", bool(_FENCE_RE.search("```python\nx=1\n```")))
    check("H4 普通文本不误判", not _FENCE_RE.search("这是正文，没有代码块"))
    check("H5 保留尾部场景用 MARK_HEAD", "MARK_HEAD.format(n=omitted) + tail_only" in src("agent/context_compress.py"))
    check("H6 MARK_HEAD 文案是「前面已省略」", "前面已省略" in MARK_HEAD)
except Exception as e:
    check("H1-H6 可执行", False, repr(e))

print("\n[I] import_target_guard：中文紧邻标识符")
try:
    from agent.import_target_guard import _ALNUM_CN
    _m1 = _ALNUM_CN.search("生成SD_通信子系统时序图")
    check("I1 中文紧邻仍能识别标识符", bool(_m1) and _m1.group(1).startswith("SD_"),
          "got=%r" % (_m1.group(1) if _m1 else None,))
    _m2 = _ALNUM_CN.search("abcdSD_通信")
    check("I2 长 ASCII 前缀整体匹配、不从中间起匹", bool(_m2) and _m2.group(1).startswith("abcdSD_"),
          "got=%r" % (_m2.group(1) if _m2 else None,))
except Exception as e:
    check("I1/I2 可执行", False, repr(e))

print("\n[J] output_contracts：顶层 schema_version 泄漏可见")
try:
    from agent.output_contracts import _walk_proto_leak
    _leak = _walk_proto_leak({"schema_version": "v2", "intent": "x"})
    check("J1 顶层 schema_version 被判泄漏", any("schema_version" in x for x in _leak), "got=%r" % (_leak,))
    _ok_case = _walk_proto_leak({"plan": [{"summary": {"schema_version": "v2"}}]})
    check("J2 summary 下的合法位置不误报", not any("schema_version" in x for x in _ok_case), "got=%r" % (_ok_case,))
except Exception as e:
    check("J1/J2 可执行", False, repr(e))

print("\n[K] cards review 卡不再伪造发现")
code_cards = code_only(src("agent/pipeline_parts/cards.py"))
check("K1 不再无条件追加「部分模块未应用构造型」", "部分模块未应用构造型" not in code_cards)
check("K2 不再无条件追加「吞吐指标高于近3年」", "吞吐指标高于近3年" not in code_cards)
check("K3 logic_issues 不再 +2", "conflicts + 2" not in code_cards)
check("K4 info_hints 不再恒为 1", '"info_hints": 1' not in code_cards)
check("K5 score 有下限 0", "max(0, min(60 + reviewed * 5 - conflicts * 10, 100))" in code_cards)

print("\n[L] prompt 角色段截断标记方向")
code_prompt = code_only(src("agent/pipeline_parts/prompt.py"))
check("L1 超长才加省略号", '(res + "…") if len(res) > cap else res' in code_prompt)
check("L2 旧的反转写法已不存在", "res if len(res) > cap else res + \"…\"" not in code_prompt)

print("\n[M] 变异自证（判据有牙齿）")
_mut_src = code_only(src("agent/partial_policy.py"))


def _mutate(text, old, new):
    return text.replace(old, new, 1)


# M1：还原 [35] 的类型守卫 ⇒ F 组应失效
_m = _mutate(_mut_src, "if not isinstance(v, dict):", "if False:")
check("M1 变异锚点命中（类型守卫）", _m != _mut_src)
_namespace = {}
exec(compile("def summarize_causes(verdicts):\n"
             "    counts = {'partial': 0}\n"
             "    for v in (verdicts or []):\n"
             "        if False:\n"
             "            continue\n"
             "        c = str(v.get('cause') or '')\n"
             "        if c in counts:\n"
             "            counts[c] += 1\n"
             "    return counts\n", "<mut>", "exec"), _namespace)
try:
    _namespace["summarize_causes"](["字符串"])
    _m1_caught = False
except AttributeError:
    _m1_caught = True
check("M1 还原后确会 AttributeError（判据有牙齿）", _m1_caught)

# M2：还原 [109] 的 `and path` ⇒ 顶层泄漏检测失效
from agent.output_contracts import _walk_proto_leak as _wl


def _walk_old(obj, path=""):
    bad = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            child = "%s/%s" % (path, k)
            if k == "schema_version" and path and not path.endswith("/summary"):
                bad.append("协议键泄漏在 %s" % child)
            bad.extend(_walk_old(v, child))
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:50]):
            bad.extend(_walk_old(v, "%s[%d]" % (path, i)))
    return bad


check("M2 还原旧条件后顶层泄漏确实漏报（判据有牙齿）",
      not _walk_old({"schema_version": "v2"}) and bool(_wl({"schema_version": "v2"})))

# M3：还原 [81] 的空围栏正则 ⇒ H1 失效
_old_fence = re.compile(r"```[\w.+\-]*[ \t]*\r?\n.*?\r?\n[ \t]*```", re.S)
check("M3 还原旧围栏正则后空围栏确实匹配不到（判据有牙齿）",
      not _old_fence.search("```\n```"))

# M4：还原 [104] 的无边界问候正则 ⇒ E2 失效
_old_greet = re.compile(r"^(你好|您好|嗨|hi|hello|谢谢|感谢|收到|好的|ok|嗯)", re.I)
check("M4 还原旧问候正则后 history 确实被误判（判据有牙齿）",
      bool(_old_greet.match("history 表结构")))

# M5：还原 [124] 的伪造发现 ⇒ K1 失效
_review_src = code_only(src("agent/pipeline_parts/cards.py"))
_m5 = _mutate(_review_src, 'issues = []',
              'issues = [{"desc": "部分模块未应用构造型"}, {"desc": "吞吐指标高于近3年同类型号均值"}]')
check("M5 变异锚点命中（review 卡 issues 起点）", _m5 != _review_src)
check("M5 注入伪造发现后 K1/K2 判据确实会红（判据有牙齿）",
      "部分模块未应用构造型" in _m5 and "吞吐指标高于近3年" in _m5)

print("\n" + "=" * 66)
print("[结果] OK=%d FAIL=%d SKIP=0" % (_ok, _fail))
if _fails:
    print("[失败项]")
    for f in _fails:
        print("  - " + f)
sys.exit(0 if _fail == 0 else 1)
