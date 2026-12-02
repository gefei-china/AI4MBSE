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
 * 输出：单行 JSON {ok, roots, issues, truncated, nodes[], edges[]}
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
                    + ",\"truncated\":" + truncated
                    + ",\"nodes\":[" + nodes + "],\"edges\":[" + edges + "]}");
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
            try {
                v = o.eGet(ref, true);
            } catch (Throwable t) {
                try {
                    v = o.eGet(ref, false);
                } catch (Throwable t2) {
                    continue;
                }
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
        if (!IDS.containsKey(t)) return;                // 目标未在第一遍收进包含树 → 不产出悬空边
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
