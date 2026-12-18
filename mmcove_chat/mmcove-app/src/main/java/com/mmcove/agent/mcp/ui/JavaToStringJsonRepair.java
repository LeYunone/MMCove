package com.mmcove.agent.mcp.ui;

import com.fasterxml.jackson.databind.ObjectMapper;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Java Map/List toString 文本 → 合法 JSON 修复器(尽力而为)。
 *
 * <p>背景:renderUi 的 props 形参声明为 String("JSON 字符串"),但模型偶发把 props
 * 按 JSON 对象传参——Spring AI 绑定到 String 形参时退化成 Map.toString 文本:
 * {@code {name=天气卡, extra={city=北京, ...}}},不是合法 JSON,
 * 前端标准 JSON.parse 直接失败,整包 props 丢失。</p>
 *
 * <p>规则与前端兜底(web/chat src/utils/uiRenderProps.ts)同款:
 * 深度感知切分({[( 三种括号),顶层逗号分条、第一个顶层 = 分键值;
 * 值优先按合法 JSON 精确解析,失败再宽松递归;布尔/null/数值归一,其余原样字符串。
 * 解析不了的子项保留原文,整体失败返回 null(调用方原样透传,不抛错)。</p>
 */
final class JavaToStringJsonRepair {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private JavaToStringJsonRepair() {
    }

    /** @return 修复出的合法 JSON 字符串;非 {...} 形态或无法解析返回 null */
    static String repair(String input) {
        if (input == null) {
            return null;
        }
        String t = input.trim();
        if (t.length() < 2 || t.charAt(0) != '{' || t.charAt(t.length() - 1) != '}') {
            return null;
        }
        try {
            return MAPPER.writeValueAsString(parseObject(t.substring(1, t.length() - 1)));
        } catch (Exception e) {
            return null;
        }
    }

    private static Map<String, Object> parseObject(String inner) {
        Map<String, Object> out = new LinkedHashMap<>();
        for (String entry : splitTopLevel(inner)) {
            String e = entry.trim();
            if (e.isEmpty()) {
                continue;
            }
            int eq = indexOfTopLevel(e, '=');
            if (eq <= 0) {
                continue; // 无键值分隔的坏条目跳过
            }
            String key = stripQuotes(e.substring(0, eq).trim());
            if (key.isEmpty()) {
                continue;
            }
            out.put(key, parseValue(e.substring(eq + 1).trim()));
        }
        return out;
    }

    private static Object parseValue(String v) {
        if (v.isEmpty()) {
            return "";
        }
        char c0 = v.charAt(0);
        char cN = v.charAt(v.length() - 1);
        // 值本身是合法 JSON(内嵌真 JSON 字符串,toString 原样吐出)→ 精确解析优先
        if ((c0 == '{' && cN == '}') || (c0 == '[' && cN == ']')) {
            try {
                return MAPPER.readValue(v, Object.class);
            } catch (Exception ignored) {
                // 非法 JSON → 落宽松递归
            }
        }
        if (c0 == '{' && cN == '}') {
            return parseObject(v.substring(1, v.length() - 1));
        }
        if (c0 == '[' && cN == ']') {
            List<Object> arr = new ArrayList<>();
            for (String item : splitTopLevel(v.substring(1, v.length() - 1))) {
                String it = item.trim();
                if (!it.isEmpty()) {
                    arr.add(parseValue(it));
                }
            }
            return arr;
        }
        // 引号包裹 → JSON 字符串反转义
        if (c0 == '"' && cN == '"' && v.length() >= 2) {
            try {
                return MAPPER.readValue(v, String.class);
            } catch (Exception ignored) {
                return v.substring(1, v.length() - 1);
            }
        }
        if ("true".equals(v)) {
            return Boolean.TRUE;
        }
        if ("false".equals(v)) {
            return Boolean.FALSE;
        }
        if ("null".equals(v)) {
            return null;
        }
        try {
            return new BigDecimal(v); // 数值(BigDecimal 拒绝 Infinity/NaN/十六进制,保持字符串)
        } catch (NumberFormatException ignored) {
            // 非数值 → 字符串
        }
        return v;
    }

    /** 顶层按逗号切分(忽略 {[( 括号内的逗号;值内可能含 ASCII 逗号,如「联欢(腊月二十三, 19:00)」) */
    private static List<String> splitTopLevel(String s) {
        List<String> parts = new ArrayList<>();
        StringBuilder cur = new StringBuilder();
        int depth = 0;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '{' || c == '[' || c == '(') {
                depth++;
            } else if (c == '}' || c == ']' || c == ')') {
                depth = Math.max(0, depth - 1);
            } else if (c == ',' && depth == 0) {
                parts.add(cur.toString());
                cur.setLength(0);
                continue;
            }
            cur.append(c);
        }
        parts.add(cur.toString());
        return parts;
    }

    /** 第一个顶层 target 字符下标(值内可能再含 =) */
    private static int indexOfTopLevel(String s, char target) {
        int depth = 0;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '{' || c == '[' || c == '(') {
                depth++;
            } else if (c == '}' || c == ']' || c == ')') {
                depth = Math.max(0, depth - 1);
            } else if (c == target && depth == 0) {
                return i;
            }
        }
        return -1;
    }

    private static String stripQuotes(String s) {
        return s.length() >= 2 && s.charAt(0) == '"' && s.charAt(s.length() - 1) == '"'
                ? s.substring(1, s.length() - 1) : s;
    }
}
