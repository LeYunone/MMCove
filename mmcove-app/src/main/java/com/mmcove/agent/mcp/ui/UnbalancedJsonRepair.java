package com.mmcove.agent.mcp.ui;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.util.ArrayDeque;
import java.util.Deque;

/**
 * 失衡 JSON 修复器(尽力而为):模型生成的深层嵌套 JSON 偶发闭合符缺失/错位。
 *
 * <p>背景:实测弱模型经 renderUi 回传深层嵌套 props 时有两种失衡形态——
 * ①缺闭合符(丢内层数组 "]" 与根 "}");
 * ②错位多余(某对象后多写 "}"、数组的 "]" 被挤后)。
 * 外层工具参数合法、内层 props 字符串非法,标准解析整包丢弃,
 * 前端表现为「卡片未渲染」。与 {@link JavaToStringJsonRepair} 分工:彼修 Map.toString
 * 形态,此修「真 JSON 闭合符失衡」形态。</p>
 *
 * <p>策略:迭代解析,按 Jackson 报错语义在报错点做 DFS 双分支修复——
 * ①插入期望的闭合符(缺符形态);②删除报错位字符(错位/多余符形态);
 * 尾部截断(end-of-input)按字符串状态 + 括号栈配平补齐。
 * 每条路径结果以 readTree 校验收口,上限 {@value #MAX_DEPTH} 层;
 * 修不好返回 null(调用方原样透传,不抛错)。不猜测缺失逗号(歧义大,
 * 误插会破坏结构),删除/插入仅作用于结构符上下文。</p>
 */
final class UnbalancedJsonRepair {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    /** DFS 修复深度上限(实测样本 1-2 轮收敛,留裕量防组合爆炸) */
    private static final int MAX_DEPTH = 10;

    private UnbalancedJsonRepair() {
    }

    /** @return 修复后的合法 JSON 字符串;输入非 {...}/[...] 形态或修不好返回 null */
    static String repair(String input) {
        if (input == null) {
            return null;
        }
        String cur = input.trim();
        if (cur.length() < 2 || (cur.charAt(0) != '{' && cur.charAt(0) != '[')) {
            return null;
        }
        return repairRec(cur, 0);
    }

    /** 单轮:合法即返回;否则按报错语义分支修复后递归 */
    private static String repairRec(String json, int depth) {
        if (depth > MAX_DEPTH) {
            return null;
        }
        try {
            MAPPER.readTree(json);
            return json;
        } catch (JsonProcessingException e) {
            return branch(json, e, depth);
        } catch (Exception e) {
            return null;
        }
    }

    /** 按 Jackson 报错语义分支:尾部截断→栈配平;结构符错配→插入期望符/删除错位符 */
    private static String branch(String json, JsonProcessingException e, int depth) {
        String msg = e.getMessage() != null ? e.getMessage() : "";
        int pos = e.getLocation() != null ? (int) e.getLocation().getCharOffset() : -1;
        if (msg.contains("end-of-input") || pos >= json.length()) {
            return checkBalanceTail(json);
        }
        if (pos < 0 || pos > json.length()) {
            return null;
        }
        // 分支1:「Unexpected close marker '}': expected ']'」类 → 报错位前插入期望闭合符
        if (msg.contains("expected ']'")) {
            String r = repairRec(json.substring(0, pos) + "]" + json.substring(pos), depth + 1);
            if (r != null) {
                return r;
            }
        } else if (msg.contains("expected '}'")) {
            String r = repairRec(json.substring(0, pos) + "}" + json.substring(pos), depth + 1);
            if (r != null) {
                return r;
            }
        }
        // 分支2:删除报错位字符(错位多余闭合符/非法字符形态;删错只会解析失败,不影响正确性)
        if (pos < json.length()) {
            String r = repairRec(json.substring(0, pos) + json.substring(pos + 1), depth + 1);
            if (r != null) {
                return r;
            }
        }
        return null;
    }

    /** 尾部配平后校验:修得出合法 JSON 返回,否则 null */
    private static String checkBalanceTail(String json) {
        String t = balanceTail(json);
        if (t == null) {
            return null;
        }
        try {
            MAPPER.readTree(t);
            return t;
        } catch (Exception e) {
            return null;
        }
    }

    /** 尾部配平:扫描字符串状态与括号栈,按栈逆序补齐缺失闭合符(字符串未闭合先补引号) */
    private static String balanceTail(String json) {
        Deque<Character> stack = new ArrayDeque<>();
        boolean inString = false;
        boolean escaped = false;
        for (int i = 0; i < json.length(); i++) {
            char c = json.charAt(i);
            if (inString) {
                if (escaped) {
                    escaped = false;
                } else if (c == (char) 92) {
                    escaped = true;
                } else if (c == '"') {
                    inString = false;
                }
                continue;
            }
            if (c == '"') {
                inString = true;
            } else if (c == '{' || c == '[') {
                stack.push(c);
            } else if (c == '}' || c == ']') {
                if (!stack.isEmpty()) {
                    stack.pop();
                }
            }
        }
        StringBuilder sb = new StringBuilder(json);
        if (inString) {
            sb.append('"');
        }
        while (!stack.isEmpty()) {
            sb.append(stack.pop() == '[' ? ']' : '}');
        }
        return sb.length() > json.length() ? sb.toString() : null;
    }
}
