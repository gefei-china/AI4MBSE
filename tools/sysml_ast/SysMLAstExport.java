import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;

import org.eclipse.emf.ecore.EAttribute;
import org.eclipse.emf.ecore.EObject;
import org.eclipse.emf.ecore.EReference;
import org.eclipse.emf.ecore.resource.Resource;
import org.omg.sysml.interactive.SysMLInteractive;

/**
 * SysML v2 语法树导出（胶水层，2026-09-20）。
 *
 * 目的：**不要再自己写 SysML 解析器**。工程里的 `checker.jar` 就是
 * OMG SysML v2 官方参考实现（Pilot Implementation）+ Eclipse Xtext 语法，
 * 这里只做「调用它 → 把语法树搬成 JSON」，语法正确性 100% 由官方解析器负责。
 *
 * 本类不含任何 SysML 语法知识：节点类型取 `eClass().getName()`（PartUsage /
 * PartDefinition / SatisfyRequirementUsage / ConnectionUsage ...），
 * 关系取 EMF 的包含与非包含引用（引用名即语义，如 satisfiedRequirement / connectorEnd）。
 * 新增语法支持由升级 OMG 解析器获得，不需要改这里。
 *
 * 用法：java -cp "checker.jar;<outdir>" SysMLAstExport <file.sysml> [标准库目录]
 * 输出：单行 JSON {ok, roots, issues, issueDetails[], unresolved{}, resolveFailed{},
 *                  truncated, externalTruncated, nodes[], edges[], external[]}
 */
public class SysMLAstExport {

    static final int MAX_NODES = 20000;
    static final int MAX_ISSUES = 60;

    static IdentityHashMap<EObject, String> IDS = new IdentityHashMap<>();
    static int seq = 0;
    static Resource INPUT = null;
    static boolean truncated = false;
    /** 未解析引用统计：refName → [次数, 首个样本]。仅统计**目标仍在代理态**的引用。 */
    static java.util.LinkedHashMap<String, Object[]> UNRESOLVED = new java.util.LinkedHashMap<>();
    /**
     * 解析失败统计：refName → 次数。
     *
     * 2026-12-02 OCR 复核：`eGet(ref,true)` 抛异常时回落 false 会**悄悄退回**
     * 「派生引用停在代理态」的旧行为 —— 症状与本次要修的缺陷一模一样，却一条
     * 痕迹都不留。回落本身必须保留（单条怪引用不该毁掉整份导出），但必须计数
     * 上报，上层才能区分「关系确实不存在」与「这条引用解析失败了」。
     */
    static java.util.LinkedHashMap<String, Integer> RESOLVE_FAILED = new java.util.LinkedHashMap<>();
    /**
     * 库外端点边（2026-12-02）：目标**已解析**但不在第一遍包含树里 ⇒ 标准库元素
     * （`first start` / `then done` 的 start/done 就是 Actions 库元素）。
     *
     * 必须与「引用彻底解不开（代理）」分开记：前者是**合法端点**，上层据此补
     * 虚拟「开始/结束」节点是对的；后者是源码写错，补节点就是臆造。旧实现两者
     * 都返回 None，上层只能二选一 —— OCR 指出这正是「幻觉连线」的入口。
     * 只对控制流骨架用到的那几个引用名采集，避免把 type/子类化等库引用灌进来。
     */
    static final java.util.LinkedHashSet<String> EXT_REFS = new java.util.LinkedHashSet<>(
            java.util.Arrays.asList("target", "subsettedFeature", "referencedFeature",
                                    "featureTarget"));
    // ★ 2026-12-02 OCR 复核（#9）：`memberElement` / `ownedMemberElement` 已从 EXT_REFS
    //   **移除**。它们是**通用成员引用**，对本资源内每个 Membership 都会触发；一旦目标
    //   落在库里（如 `import ScalarValues::*`），它们就会先吃掉 MAX_EXT 预算，把真正
    //   的端点引用（target/subsettedFeature）挤掉 ⇒ 控制流端点被误判成「解不开」，
    //   上层静默漏边。端点判定只认「指向特征/目标」的四个引用名。
    //   实测（2026-12-02 探针，`first start then done;`）：external 记录的 ref 全是
    //   target / subsettedFeature / referencedFeature，无一条 memberElement。
    static final int MAX_EXT = 5000;
    static StringBuilder EXTERNAL = new StringBuilder();
    static int extSeq = 0;
    /** 已记录的 (source|ref|target) —— 同一条外部端点会被多个骨架节点重复遍历到。 */
    static java.util.HashSet<String> EXT_SEEN = new java.util.HashSet<>();
    /** external 数组是否因 MAX_EXT 被截断（截断即漏端点，上层需要知道）。 */
    static boolean extTruncated = false;
    /** 第一遍收集到的全部元素（按包含序），供第二遍统一处理引用 —— 避免引用早于目标被访问。 */
    static List<EObject> ALL = new ArrayList<>();

    static String id(EObject o) {
        String v = IDS.get(o);
        if (v == null) {
            v = "n" + (++seq);
            IDS.put(o, v);
        }
        return v;
    }

    static String esc(String s) {
        if (s == null) return "";
        StringBuilder b = new StringBuilder(Math.max(16, s.length()));
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"') b.append("\\\"");
            else if (c == '\\') b.append("\\\\");
            else if (c == '\n') b.append("\\n");
            else if (c == '\r') b.append("\\r");
            else if (c == '\t') b.append("\\t");
            else if (c < 0x20) b.append(String.format("\\u%04x", (int) c));
            else b.append(c);
        }
        return b.toString();
    }

    static String attr(EObject o, String name) {
        try {
            for (EAttribute a : o.eClass().getEAllAttributes()) {
                if (name.equals(a.getName())) {
                    Object v = o.eGet(a);
                    return v == null ? "" : String.valueOf(v);
                }
            }
        } catch (Throwable t) {
            // 某些派生属性会抛异常（未解析/循环），忽略即可
        }
        return "";
    }

    public static void main(String[] args) {
        try {
            // ★ 2026-11-09：stdout 必须显式钉成 UTF-8。
            //   实测症状：`package '通信子系统时序图'` 导出的节点名是 `ͨ����ϵͳʱ��ͼ`。
            //   根因不是解析器的，是**隧道两端编码不一致**：
            //   JVM 在 Windows 上按系统代码页（GBK/MS936）写 stdout，
            //   Python 侧按 utf-8 解码 ⇒ 中文名全毁，所有视图标签都是乱码。
            //   钉死 UTF-8 后两端一致，与平台/区域设置无关。
            System.setOut(new java.io.PrintStream(
                    new java.io.FileOutputStream(java.io.FileDescriptor.out), true, StandardCharsets.UTF_8));
            if (args.length < 1) {
                System.out.println("{\"ok\":false,\"error\":\"usage: SysMLAstExport <file.sysml> [libraryDir]\"}");
                return;
            }
            String path = args[0];
            String libArg = args.length > 1 ? args[1] : "sysml.library";
            String text = Files.readString(Path.of(path), StandardCharsets.UTF_8);

            SysMLInteractive si = SysMLInteractive.getInstance();
            File lib = new File(libArg);
            if (lib.isDirectory()) {
                si.loadLibrary(lib.getAbsolutePath());
            }
            si.next(".sysml");
            si.parse(text);
            INPUT = si.getResource();

            List<Object> roots = (INPUT == null)
                    ? new ArrayList<Object>() : new ArrayList<Object>(INPUT.getContents());

            StringBuilder nodes = new StringBuilder();
            StringBuilder edges = new StringBuilder();
            for (Object o : roots) {
                if (o instanceof EObject) walk((EObject) o, null, null, nodes, edges);
            }
            // 第二遍：所有元素都已拿到 id，再统一处理非包含引用（否则会产出悬空 target）
            for (EObject o : ALL) {
                refs(o, edges);
            }

            int issues = -1;
            String issuesJson = "[]";
            try {
                java.util.List<org.eclipse.xtext.validation.Issue> iss = si.validate();
                issues = iss.size();
                StringBuilder ib = new StringBuilder("[");
                int n = 0;
                for (org.eclipse.xtext.validation.Issue it : iss) {
                    if (n >= MAX_ISSUES) break;
                    if (n++ > 0) ib.append(",");
                    ib.append("{\"line\":").append(it.getLineNumber())
                      .append(",\"message\":\"").append(esc(it.getMessage())).append("\"}");
                }
                if (issues > n) ib.append(",{\"line\":0,\"message\":\"... 其余 ")
                        .append(issues - n).append(" 条省略\"}");
                issuesJson = ib.append("]").toString();
            } catch (Throwable t) {
                issues = -1;
            }

            System.out.println("{\"ok\":true,\"roots\":" + roots.size()
                    + ",\"issues\":" + issues
                    + ",\"issueDetails\":" + issuesJson
                    + ",\"unresolved\":" + unresolvedJson()
                    + ",\"resolveFailed\":" + resolveFailedJson()
                    + ",\"truncated\":" + truncated
                    + ",\"externalTruncated\":" + extTruncated
                    + ",\"nodes\":[" + nodes + "],\"edges\":[" + edges + "]"
                    + ",\"external\":[" + EXTERNAL + "]}");
        } catch (Throwable t) {
            System.out.println("{\"ok\":false,\"error\":\"" + esc(String.valueOf(t)) + "\"}");
        }
    }

    static void walk(EObject o, EObject parent, String refName, StringBuilder nodes, StringBuilder edges) {
        if (IDS.size() >= MAX_NODES) {
            truncated = true;
            return;
        }
        String myId = id(o);
        ALL.add(o);
        if (nodes.length() > 0) nodes.append(",");
        nodes.append("{\"id\":\"").append(myId)
             .append("\",\"type\":\"").append(esc(o.eClass().getName()))
             .append("\",\"name\":\"").append(esc(attr(o, "name")))
             .append("\",\"qualifiedName\":\"").append(esc(attr(o, "qualifiedName")))
             .append("\"}");

        if (parent != null && refName != null && edges.length() < 400000) {
            if (edges.length() > 0) edges.append(",");
            edges.append("{\"source\":\"").append(id(parent))
                 .append("\",\"target\":\"").append(myId)
                 .append("\",\"ref\":\"").append(esc(refName))
                 .append("\",\"kind\":\"containment\"}");
        }

        for (EObject c : new ArrayList<EObject>(o.eContents())) {
            walk(c, o, "owned", nodes, edges);
        }
    }

    /** 非包含引用 = 语义关系（satisfy / connect / dependency / 子类化 ...）。 */
    static void refs(EObject o, StringBuilder edges) {
        for (EReference ref : o.eClass().getEAllReferences()) {
            if (ref.isContainment() || ref.isContainer()) continue;
            Object v;
            // ★ 2026-12-02：必须 resolve=true。
            //   实测（AstRefProbe / IssueProbe 探针）：`satisfy r by s;` 的
            //   satisfiedRequirement / `transition first a then b;` 的 target 都是
            //   **派生引用**，resolve=false 时派生链只拿到未解析代理（eProxyURI
            //   形如 `1.sysml#|1`）⇒ 端点全部消失，视图看起来「没有这条关系」。
            //   解析后目标若仍在库外（标准库元素）由 addRef 丢弃，输出体积不变。
            //   ⚠️ 性能实测（2026-12-02 OCR 质疑「eager resolve 拖慢导出」）：
            //     同一份 204 行真机代码，resolve=true 7.6/8.0s vs resolve=false
            //     7.6/8.3s —— 差异在噪声内。原因是 `si.parse()` 本来就把整个模型
            //     （含标准库）解析完了，这里只是取已解析的结果；固定开销（JVM 启动
            //     + loadLibrary + validate）≈4.9s 才是大头。大模型另有 MAX_NODES
            //     与边数上限约束，不会因本改动放大。
            try {
                v = o.eGet(ref, true);
            } catch (RuntimeException t) {
                // OCR 复核整改：只接 RuntimeException（解析期的正常失败形态），不再 catch
                // Throwable —— 那会把 StackOverflowError 一起吞掉并悄悄降级。这里额外
                // 单列 StackOverflowError（深代理链是已知风险），且**必须计数**。
                noteResolveFailed(ref.getName());
                try {
                    v = o.eGet(ref, false);
                } catch (RuntimeException t2) {
                    continue;
                } catch (StackOverflowError so2) {
                    // OCR 复核（#4）：回落分支原先只接 RuntimeException。深代理链在
                    // **回落**这一步同样可能栈溢出，逃到 main 的 catch(Throwable) 会
                    // 把整份导出变成 {"ok":false} —— 与「单条怪引用不毁导出」的约定
                    // 相矛盾。这里与主调用保持对称处理：计数后放弃这一条引用。
                    noteResolveFailed(ref.getName());
                    continue;
                }
            } catch (StackOverflowError so) {
                noteResolveFailed(ref.getName());
                continue;
            }
            if (v == null) continue;
            if (v instanceof List) {
                for (Object t : new ArrayList<Object>((List<?>) v)) {
                    if (t instanceof EObject) addRef(edges, o, (EObject) t, ref.getName());
                }
            } else if (v instanceof EObject) {
                addRef(edges, o, (EObject) v, ref.getName());
            }
        }
    }

    static void addRef(StringBuilder edges, EObject s, EObject t, String refName) {
        if (t.eIsProxy()) {
            // 解析后仍是代理 ⇒ **源码里的这条引用本身非法**（不是导出层丢数据）。
            //   实测判据：`satisfy R by s;`（R 是 requirement def）会报
            //   "Couldn't resolve reference to Feature 'R'. Must reference a requirement."
            //   必须如实上报，不能静默丢弃 —— 否则上层只能看到「视图缺边」，
            //   永远查不到「源码不合法」这个真因。
            noteUnresolved(s, t, refName);
            return;
        }
        if (!IDS.containsKey(t)) {
            // 目标已解析但不在包含树里。**两种完全不同的原因必须分开**（OCR 复核 #8）：
            //   ① `t.eResource() == INPUT` —— 它是**本资源**的元素，只是没进包含树
            //      （MAX_NODES 截断打住了遍历）。这**不是**库外端点，当 external 报上去
            //      会让上层补出幻影「开始/结束」，正是本次要消灭的症状 ⇒ 直接丢弃。
            //   ② 资源不同 —— 真的是标准库元素（Actions 库的 start/done）⇒ 合法端点。
            //      （eResource() 为 null 的游离对象归此侧：既然不在本资源，就不是
            //       「本资源里被截断」的那种情况。）
            if (t.eResource() == INPUT) return;
            // 只对控制流骨架的端点引用名留痕，用独立 external 数组（不混进 edges，
            // 避免污染常规关系统计）。同一条外部端点会被多个骨架节点重复遍历到
            // ⇒ 先按 (source|ref|target) 去重，否则 MAX_EXT 会被重复记录吃掉。
            if (EXT_REFS.contains(refName)) {
                String key = id(s) + "|" + refName + "|id:" + System.identityHashCode(t);
                if (!EXT_SEEN.add(key)) return;
                if (extSeq >= MAX_EXT) {
                    // ★ OCR 复核（#9）：截断必须留痕。旧写法静默丢弃 ⇒ 上层看不到
                    //   external ⇒ 合法端点被判「解不开」⇒ 漏边且无任何诊断。
                    extTruncated = true;
                    return;
                }
                if (EXTERNAL.length() > 0) EXTERNAL.append(",");
                EXTERNAL.append("{\"source\":\"").append(id(s))
                        .append("\",\"ref\":\"").append(esc(refName))
                        .append("\",\"target\":\"ext").append(++extSeq).append("\"}");
            }
            return;                                    // 不产出悬空边
        }
        if (edges.length() > 0) edges.append(",");
        edges.append("{\"source\":\"").append(id(s))
             .append("\",\"target\":\"").append(id(t))
             .append("\",\"ref\":\"").append(esc(refName))
             .append("\",\"kind\":\"reference\"}");
    }

    static void noteUnresolved(EObject s, EObject t, String refName) {
        Object[] slot = UNRESOLVED.get(refName);
        if (slot == null) {
            String proxyUri = "";
            try {
                proxyUri = String.valueOf(((org.eclipse.emf.ecore.InternalEObject) t).eProxyURI());
            } catch (Throwable ignore) { }
            slot = new Object[] { 0, s.eClass().getName() + ":" + attr(s, "name") + " -> " + proxyUri };
            UNRESOLVED.put(refName, slot);
        }
        slot[0] = ((Integer) slot[0]) + 1;
    }

    static void noteResolveFailed(String refName) {
        Integer c = RESOLVE_FAILED.get(refName);
        RESOLVE_FAILED.put(refName, c == null ? 1 : c + 1);
    }

    static String resolveFailedJson() {
        if (RESOLVE_FAILED.isEmpty()) return "{}";
        StringBuilder b = new StringBuilder("{");
        boolean first = true;
        for (Map.Entry<String, Integer> e : RESOLVE_FAILED.entrySet()) {
            if (!first) b.append(",");
            first = false;
            b.append("\"").append(esc(e.getKey())).append("\":").append(e.getValue());
        }
        return b.append("}").toString();
    }

    static String unresolvedJson() {
        if (UNRESOLVED.isEmpty()) return "{}";
        StringBuilder b = new StringBuilder("{");
        boolean first = true;
        for (Map.Entry<String, Object[]> e : UNRESOLVED.entrySet()) {
            if (!first) b.append(",");
            first = false;
            b.append("\"").append(esc(e.getKey())).append("\":{\"count\":").append(e.getValue()[0])
             .append(",\"sample\":\"").append(esc(String.valueOf(e.getValue()[1]))).append("\"}");
        }
        return b.append("}").toString();
    }
}
