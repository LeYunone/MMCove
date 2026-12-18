package com.mmcove.agent.vibe;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mmcove.agent.infra.persistence.repository.VibeRunRepository;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.ai.tool.annotation.Tool;
import org.springframework.ai.tool.annotation.ToolParam;
import org.springframework.stereotype.Service;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 对话内 Vibe 流水线工具(「对话即 IDE」体验)。
 *
 * <p>与对外 MCP 的 McpVibeTools 区分:本工具注册为内部 @Tool(ToolRegistry 自动扫描),
 * 供对话 AI 在聊天中触发流水线。返回值复用 {@code _uiRenderEvent} 契约
 * (component=vibe-run-card,target=inline,mode=replace,group=vibe_{runId}),
 * 经 ObservableToolCallback 既有链路推 SSE ui_render 事件——零新事件类型、零回调层改动。
 *
 * <p>体验闭环:用户在对话里提出编码任务 → AI 调 composeVibe → 前端渲染流水线任务卡
 * (阶段地图+完整提示词+复制按钮) → 提示词可复制到 IDE 执行,也可由对话 AI 逐阶段执行、
 * 每阶段调 reportVibeStage 上报 → 同 group 卡片原地推进进度(completedStages/totalStages)。
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class VibeTools {

    private final VibePromptComposerService vibePromptComposerService;
    private final VibeRunService vibeRunService;
    private final PipelineRegistry pipelineRegistry;
    private final VibeRunRepository vibeRunRepository;
    private final ObjectMapper objectMapper;

    @Tool(description = "【启动AI编程流水线】为编码任务(修 bug/开发新功能/规划模块)生成结构化六段执行提示词并创建执行实例。"
            + "适用场景:用户提出明确的编码任务,如「帮我修一个登录超时的 bug」「实现一个导出 Excel 功能」。"
            + "调用成功后前端会渲染流水线任务卡(含完整提示词与复制按钮),"
            + "你应告知用户:提示词已生成,可复制到 IDE 交给编码 Agent 执行,或直接让我按提示词逐步执行(每阶段用 reportVibeStage 上报进度)。"
            + "非编码类任务(问答/闲聊/查询)不要调用本工具。")
    public String composeVibe(
            @ToolParam(description = "任务描述,尽量保留用户原话,包含报错信息/文件名等细节") String task) {
        if (task == null || task.trim().isEmpty()) {
            return err("task 不能为空");
        }
        try {
            var cp = vibePromptComposerService.compose(task, null, null, false);
            Map<String, Object> props = new LinkedHashMap<>();
            props.put("runId", cp.runId());
            props.put("runCode", cp.runCode());
            props.put("pipelineName", cp.pipelineName());
            props.put("stageCount", cp.stageCount());
            props.put("stages", stagesOf(cp.pipelineCode()));
            props.put("intentType", cp.intentType());
            props.put("degraded", cp.degraded());
            props.put("prompt", cp.prompt());
            props.put("completedStages", 0);
            props.put("totalStages", cp.stageCount());
            props.put("runCompleted", false);
            log.info("[VibeTools] composeVibe: runCode={}, pipeline={}, stages={}",
                    cp.runCode(), cp.pipelineCode(), cp.stageCount());
            return uiRender("vibe-run-card", props, "vibe_" + cp.runId(),
                    "AI 编程流水线 · " + cp.pipelineName(),
                    "已生成六段执行提示词,可复制到 IDE 或回到对话逐步执行");
        } catch (Exception e) {
            log.warn("[VibeTools] composeVibe 失败: {}", e.getMessage());
            return err("流水线生成失败: " + e.getMessage());
        }
    }

    @Tool(description = "【上报流水线阶段进度】按提示词完成一个阶段后调用,前端任务卡会原地推进进度。"
            + "status 取值:starting(开始)/completed(完成)/failed(失败)。"
            + "runId 必须用任务卡 props 里的数字 runId(不要凭记忆猜测)。"
            + "有阶段产物(分析报告/方案/代码等)时传 artifactTitle+artifactContent 一并存档。")
    public String reportVibeStage(
            @ToolParam(description = "执行实例 ID(composeVibe 返回卡片上的 runId 数字;记不清可传空,自动定位最近进行中的实例)") String runId,
            @ToolParam(description = "阶段编码,如 requirement-analysis / tech-design / fix-implement") String stageCode,
            @ToolParam(description = "starting/completed/failed") String status,
            @ToolParam(description = "一句话进度说明", required = false) String summary,
            @ToolParam(description = "阶段产物标题(有产物时传)", required = false) String artifactTitle,
            @ToolParam(description = "阶段产物内容(markdown 文本)", required = false) String artifactContent) {
        try {
            // runId 容错:支持数字 id / runCode(RUN-xxx) / 空(自动定位最近进行中的实例,模型偶发幻觉 runId)
            var runOpt = resolveRun(runId);
            if (runOpt.isEmpty()) {
                return err("没有进行中的流水线实例,请先调用 composeVibe 创建");
            }
            var target = runOpt.get();
            // VibeRunService.reportStage 的 runId 参数语义是 runCode
            var report = vibeRunService.reportStage(target.getRunCode(), stageCode, status,
                    summary, artifactTitle, artifactContent);
            var run = vibeRunRepository.findById(target.getId()).orElse(target);
            Long resolvedId = target.getId();
            Map<String, Object> props = new LinkedHashMap<>();
            props.put("runId", resolvedId);
            props.put("runCode", report.runCode());
            props.put("pipelineName", run != null ? pipelineNameOf(run.getPipelineId()) : null);
            props.put("stageCount", report.totalStages());
            props.put("stages", run != null ? stagesOf(runEffectivePipelineCode(run)) : List.of());
            props.put("completedStages", report.completedStages());
            props.put("totalStages", report.totalStages());
            props.put("runCompleted", report.runCompleted());
            props.put("lastStage", Map.of(
                    "stageCode", stageCode,
                    "status", status,
                    "summary", summary == null ? "" : summary));
            // replace 卡重挂载会丢提示词,从 run 快照回填,复制按钮不消失
            props.put("prompt", run != null ? run.getComposedPrompt() : null);
            if (report.artifactWarning() != null) {
                props.put("artifactWarning", report.artifactWarning());
            }
            log.info("[VibeTools] reportVibeStage: run={}, {} -> {}, {}/{}",
                    resolvedId, stageCode, status, report.completedStages(), report.totalStages());
            return uiRender("vibe-run-card", props, "vibe_" + resolvedId,
                    "AI 编程流水线 · " + (report.completedStages()) + "/" + report.totalStages(),
                    summary);
        } catch (Exception e) {
            log.warn("[VibeTools] reportVibeStage 失败: {}", e.getMessage());
            return err("进度上报失败: " + e.getMessage());
        }
    }

    /** runId 容错解析:数字 id / runCode(RUN-xxx) / 空 → Optional<VibeRun>;查不到回退最近进行中的实例 */
    private java.util.Optional<com.mmcove.agent.common.model.entity.VibeRun> resolveRun(String runId) {
        if (runId != null && !runId.isBlank()) {
            String t = runId.trim();
            try {
                Long id = Long.parseLong(t);
                var byId = vibeRunRepository.findById(id);
                if (byId.isPresent()) {
                    return byId;
                }
            } catch (NumberFormatException ignored) {
                // 非数字,按 runCode 试
            }
            var byCode = vibeRunRepository.findByRunCode(t);
            if (byCode.isPresent()) {
                return byCode;
            }
        }
        return vibeRunRepository.findLatestRunningAnyLine();
    }

    // ==================== 内部辅助 ====================

    /** 流水线阶段地图(stageCode+name,喂卡片渲染) */
    private List<Map<String, String>> stagesOf(String pipelineCode) {
        return pipelineRegistry.byCode(pipelineCode)
                .map(p -> p.stages().stream()
                        .map(s -> Map.of("stageCode", s.stageCode(), "name", s.name()))
                        .toList())
                .orElse(List.of());
    }

    private String runEffectivePipelineCode(com.mmcove.agent.common.model.entity.VibeRun run) {
        return pipelineRegistry.byId(run.getPipelineId())
                .map(p -> p.template().getPipelineCode())
                .orElse("");
    }

    private String pipelineNameOf(Long pipelineId) {
        return pipelineRegistry.byId(pipelineId)
                .map(p -> p.template().getName())
                .orElse("");
    }

    /** 组 _uiRenderEvent 契约 JSON(ObservableToolCallback 既有链路转发,零改动) */
    private String uiRender(String component, Map<String, Object> props, String group,
                            String title, String reason) {
        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("success", true);
        resp.put("_uiRenderEvent", true);
        resp.put("component", component);
        resp.put("props", toJson(props));
        resp.put("target", "inline");
        resp.put("mode", "replace");
        resp.put("group", group);
        resp.put("title", title);
        resp.put("reason", reason);
        return toJson(resp);
    }

    private String err(String message) {
        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("success", false);
        resp.put("message", message);
        return toJson(resp);
    }

    private String toJson(Object o) {
        try {
            return objectMapper.writeValueAsString(o);
        } catch (Exception e) {
            return "{\"success\":false,\"message\":\"JSON 序列化失败: " + e.getMessage() + "\"}";
        }
    }
}
