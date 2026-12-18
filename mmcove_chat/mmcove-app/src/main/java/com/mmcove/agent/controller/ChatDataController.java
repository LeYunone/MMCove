package com.mmcove.agent.controller;

import com.mmcove.agent.common.context.PlatformUserContext;
import com.mmcove.agent.common.model.dto.ApiResponse;
import com.mmcove.agent.infra.persistence.repository.KnowledgeBaseRepository;
import com.mmcove.agent.infra.persistence.repository.KnowledgeDocumentRepository;
import com.mmcove.agent.service.UsageLogService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 对话侧卡片自取数端点(Agentic UI,user 级)。
 *
 * <p>与 admin 门禁的 /api/dashboard、/api/knowledge-bases 区分:本控制器面向 web/chat
 * 普通登录用户(任意角色),只提供脱敏的只读数据,供前端渲染卡(usage-chart/kb-explorer)
 * 挂载后自取——数据不流经 LLM。
 */
@Slf4j
@RestController
@RequestMapping("/api/chat-data")
@RequiredArgsConstructor
public class ChatDataController {

    private final UsageLogService usageLogService;
    private final KnowledgeBaseRepository knowledgeBaseRepository;
    private final KnowledgeDocumentRepository knowledgeDocumentRepository;

    /** 当前用户用量摘要:今日/累计 tokens+requests + 近 7 日按日序列。 */
    @GetMapping("/usage-summary")
    public ApiResponse<Map<String, Object>> usageSummary() {
        String userId = PlatformUserContext.getUserId();
        if (userId == null || userId.isBlank()) {
            return ApiResponse.error(401, "用户未登录");
        }
        Map<String, Object> data = new LinkedHashMap<>(usageLogService.getUserOverviewStats(userId));
        data.put("daily", usageLogService.getUserDailyStats(userId, 7));
        return ApiResponse.success(data);
    }

    /** 知识库脱敏列表(名称/描述/文档数,不含 collection/embedding 等内部配置)。 */
    @GetMapping("/knowledge-bases")
    public ApiResponse<List<Map<String, Object>>> knowledgeBases() {
        List<Map<String, Object>> list = new ArrayList<>();
        for (var kb : knowledgeBaseRepository.findAllEnabled()) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("id", kb.getId());
            item.put("name", kb.getName());
            item.put("description", kb.getDescription());
            item.put("docCount", knowledgeDocumentRepository.findByKbId(kb.getId()).size());
            list.add(item);
        }
        return ApiResponse.success(list);
    }
}
