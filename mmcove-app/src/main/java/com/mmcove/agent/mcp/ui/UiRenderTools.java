package com.mmcove.agent.mcp.ui;

import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.RequiredArgsConstructor;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.ai.tool.annotation.Tool;
import org.springframework.ai.tool.annotation.ToolParam;
import org.springframework.stereotype.Service;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 对话内 UI 渲染 MCP 工具(Agentic UI)。
 *
 * <p>当 AI 决定要在对话中指令前端响应式渲染某个业务组件时
 * (如「看下北京天气」「查我的订单」「打开用量看板」),
 * 通过 ReAct 自动调用本工具。本工具不做实际业务,
 * 只返回带 {@code _uiRenderEvent:true} 标记的 JSON,
 * 由 {@code ObservableToolCallback} 拦截并通过 SSE {@code ui_render} 事件推送给前端。
 *
 * <p>前端按 payload.component 在组件注册表解析后 mount,payload.props 注入属性,
 * payload.target/mode 决定挂载位置和渲染模式。
 *
 * <p>当前 {@code group_tool_config} 表无 seed,所有分组走「空组回退全量」兜底,
 * 本工具天然在工具池中;组件清单由 {@code SystemPromptBuilder} 注入系统提示词。
 */
@Service
@RequiredArgsConstructor
public class UiRenderTools {

    private static final Logger log = LoggerFactory.getLogger(UiRenderTools.class);

    private final ObjectMapper objectMapper;

    @Tool(description = "【渲染业务组件】指令前端在对话中响应式渲染一个业务组件。"
            + "适用场景:用户说「看下北京天气」「查订单 SOC2026」「看看库存」「我的用量」"
            + "等需要前端展示特定界面的意图。"
            + "调用成功后前端会自动渲染对应组件,你只需用自然语言简要说明已展示的内容即可。"
            + "component 必填(参考系统提示词中的「可渲染组件清单」);"
            + "props 为组件属性 JSON 字符串,如 {\"city\":\"北京\",\"weather\":\"晴\"};"
            + "target 可选(panel=右侧看板默认 / inline=消息内嵌);"
            + "mode 可选(stack=堆叠默认 / replace / tab)。"
            + "如果用户意图不明确或组件不在清单,不要调用本工具,改为用文字追问。")
    public String renderUi(
            @ToolParam(description = "组件标识,必填(参考系统提示词中的可渲染组件清单),如 weather-card / order-card / inventory-card / usage-chart / kb-explorer / vibe-run-card") String component,
            @ToolParam(description = "组件属性 JSON 字符串,可选,如 {\"city\":\"北京\"} 或订单列表 {\"orders\":[...]}") String props,
            @ToolParam(description = "渲染目标:panel=右侧面板(默认) / inline / modal", required = false) String target,
            @ToolParam(description = "渲染模式:stack=堆叠(默认) / replace / tab", required = false) String mode,
            @ToolParam(description = "展示标题,可选", required = false) String title,
            @ToolParam(description = "调用本工具的简短理由(给前端辅助展示),可选", required = false) String reason) {
        if (component == null || component.trim().isEmpty()) {
            return err("component 不能为空");
        }
        log.info("[UiRenderTools] 渲染组件: component={}, target={}, mode={}", component, target, mode);
        return ok(component, props, target, mode, title, reason);
    }

    // ==================== 内部辅助 ==================

    private String ok(String component, String props, String target, String mode,
                      String title, String reason) {
        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("success", true);
        resp.put("_uiRenderEvent", true);   // 标记位:ObservableToolCallback 据此推送 ui_render 事件
        resp.put("component", component);
        resp.put("props", normalizeProps(props));
        resp.put("target", isBlank(target) ? "panel" : target);
        resp.put("mode", isBlank(mode) ? "stack" : mode);
        if (!isBlank(title)) {
            resp.put("title", title);
        }
        if (!isBlank(reason)) {
            resp.put("reason", reason);
        }
        return toJson(resp);
    }

    private String err(String message) {
        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("success", false);
        resp.put("_uiRenderEvent", false);
        resp.put("message", message);
        return toJson(resp);
    }

    private String toJson(Object o) {
        try {
            return objectMapper.writeValueAsString(o);
        } catch (Exception e) {
            return "{\"success\":false,\"_uiRenderEvent\":false,\"message\":\"JSON 序列化失败:"
                    + e.getMessage() + "\"}";
        }
    }

    /** props 归一:模型偶发把 props 按 JSON 对象传参,Spring AI 绑定到 String 形参后变成
     *  Java Map.toString 文本(非合法 JSON,前端 JSON.parse 即丢整包 props)。
     *  修复链:合法 JSON 原样透传 → Map.toString 形态修复(JavaToStringJsonRepair)
     *  → 缺闭合符形态修复(UnbalancedJsonRepair)
     *  → 仍修不好原样透传
     *  (前端 web/chat src/utils/uiRenderProps.ts 留有同款宽松解析兜底)。 */
    private String normalizeProps(String props) {
        if (isBlank(props)) {
            return "{}";
        }
        try {
            objectMapper.readTree(props);
            return props;
        } catch (Exception e) {
            String repaired = JavaToStringJsonRepair.repair(props);
            // 修复出空对象说明输入不是 Map.toString 形态(其按 = 分条,纯 JSON 全跳过产出 {}),
            // 不能让它短路吞掉整包 props,继续走失衡修复
            if (repaired != null && !repaired.equals("{}")) {
                return repaired;
            }
            String balanced = UnbalancedJsonRepair.repair(props);
            if (balanced != null) {
                return balanced;
            }
            return repaired != null ? repaired : props;
        }
    }

    private static boolean isBlank(String s) {
        return s == null || s.trim().isEmpty();
    }
}
