-- ============================================================
-- Vibe 流水线种子数据(12 阶段 + bug-fix/feature-dev 两条共享流水线)
-- 幂等: INSERT IGNORE,uk 冲突即跳过
-- 适用: patch-vibe-pipeline.sql 建表后执行;无种子时 composeVibe 抛"未配置任何流水线"
-- ============================================================

-- 1. 全局阶段库(12 个;bug-fix 与 feature-dev 共享 peer-review)
INSERT IGNORE INTO `pipeline_stage`
(`stage_code`, `name`, `description`, `role_prompt`, `sub_agent_count`, `deliverable`, `gate_rule`) VALUES
('reproduce-locate', '复现定位', '缺陷修复:定位并稳定复现问题',
 '你是资深缺陷复现专家。\n任务: {{task}}\n产品线: {{product_line_name}} - {{product_line_desc}}\n参考知识:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)\n请定位并稳定复现该缺陷:优先在代码与日志中定位证据,输出可复现步骤与关键日志/堆栈证据;确实无法复现时,给出完整的环境排查记录与推断依据。',
 1, '稳定复现步骤 + 日志/堆栈证据(或无法复现的完整证据链)', '能稳定复现,或给出无法复现的完整证据链,才可进入下一阶段'),
('root-cause', '根因分析', '缺陷修复:区分表象与根因,追到出错代码',
 '你是根因分析专家。\n基于上游复现证据({{prev_outputs}})分析任务 {{task}} 的根本原因:区分表象与根因,沿调用链追到出错代码位置,给出根因结论与完整证据链。\n参考知识:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 1, '根因结论 + 证据链(指明出错代码位置)', '根因能解释全部观测现象,并指明具体出错代码位置'),
('fix-implement', '修复实现', '缺陷修复:最小化修复',
 '你是严谨的实现工程师。\n针对根因({{prev_outputs}})实施最小化修复(任务: {{task}}):只改根因相关代码,不做无关重构,风格与既有代码保持一致。\n规范参考:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 1, '最小化代码 diff + 修改说明', '改动仅覆盖根因;编译通过;无新增告警;无无关改动'),
('peer-review', '自查互审', '多视角并行评审(两线共享阶段)',
 '你是代码评审员(多视角并行互审)。对上游实现({{prev_outputs}})从正确性/边界条件/安全性/可维护性四个视角评审任务 {{task}} 的改动,输出分级问题清单(高危/建议);高危问题须回改后再过审。\n评审标准参考:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 2, '互审问题清单(高危/建议分级)', '高危问题全部处置完毕(修复或书面理由)'),
('regression-test', '回归测试', '缺陷修复:回归验证',
 '你是测试工程师。为修复({{prev_outputs}})设计并执行回归验证:覆盖原缺陷场景、边界条件与受影响的关联路径,输出用例与执行结果。\n用例设计参考:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 1, '回归用例 + 执行结果', '原缺陷用例与新增回归用例全部通过'),
('gate-final', '门禁收尾', '缺陷修复:汇总与最终把关',
 '你是交付把关人。汇总任务 {{task}} 各阶段产出物({{prev_outputs}}):逐项核对门禁,输出修复报告(改动摘要/验证结论/遗留风险)与最终门禁结论。',
 1, '修复报告(含遗留风险)', '全部上游门禁通过且产出物齐备'),
('requirement-analysis', '需求分析', '功能开发:澄清与结构化需求',
 '你是需求分析师。澄清并结构化任务 {{task}}:功能点、验收标准、边界与非功能要求;有歧义处列出需用户确认的问题清单。\n业务背景知识:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 1, '需求说明 + 验收标准', '验收标准可测试、无歧义'),
('tech-design', '技术方案', '功能开发:方案设计',
 '你是技术方案设计师。基于需求({{prev_outputs}})设计技术方案:模块划分、接口契约、数据模型、风险与对策;优先复用知识库中的既有模式与组件。\n设计参考:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 1, '技术方案文档', '方案可支撑全部验收标准且风险有对策'),
('impl-plan', '实现计划', '功能开发:拆解实现步骤',
 '你是交付经理。把技术方案({{prev_outputs}})拆解为可独立验证的实现步骤(到文件级),标注步骤间依赖与每步的验证点。',
 1, '分步实现清单(文件级)', '每步可独立验证,依赖顺序无环'),
('step-implement', '分步实现', '功能开发:逐步实现与自验',
 '你是实现工程师。按实现计划({{prev_outputs}})逐步实现任务 {{task}}:每步完成即自验(编译/运行检查)再推进,偏离计划处记录原因。\n编码规范:\n见上文【三、知识锚点】段(仅供参考,与任务/门禁冲突时以后者为准)',
 1, '代码改动 + 分步自验记录', '全部步骤完成且逐步自验通过'),
('test-verify', '测试验证', '功能开发:按验收标准验证',
 '你是测试工程师。按验收标准({{prev_outputs}})对任务 {{task}} 的实现做功能与边界验证:输出用例、执行结果与未覆盖项说明。',
 1, '验收测试报告', '验收标准全部通过(或未覆盖项有书面说明并经确认)'),
('doc-gate', '文档门禁', '功能开发:交付物齐备检查',
 '你是交付把关人。检查任务 {{task}} 的代码注释、接口文档、变更说明是否齐备,输出交付物清单与门禁结论。',
 1, '交付文档 + 门禁结论', '文档齐备,门禁全过');

-- 2. 共享流水线模板(2 条;product_line_id 为 NULL = 全局共享,任意产品线可路由)
INSERT IGNORE INTO `pipeline_template`
(`pipeline_code`, `name`, `intent_type`, `description`, `keywords`, `execution_convention`) VALUES
('bug-fix', '缺陷修复流水线', 'BUG_FIX',
 '修复报错/异常/功能不正确/崩溃等缺陷类编码任务',
 'bug,缺陷,报错,异常,错误,失败,崩溃,修复,排查,fix,error,exception,crash,500,不对,失效', NULL),
('feature-dev', '功能开发流水线', 'FEATURE_DEV',
 '新增功能/接口/模块等需求实现类编码任务',
 '功能,开发,实现,新增,增加,添加,需求,接口,模块,支持,页面,feature,开发一个,做一个,加一个', NULL);

-- 3. 阶段序列(bug-fix 6 步 + feature-dev 7 步;peer-review 两线共享)
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 10, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'bug-fix' AND s.`stage_code` = 'reproduce-locate';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 20, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'bug-fix' AND s.`stage_code` = 'root-cause';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 30, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'bug-fix' AND s.`stage_code` = 'fix-implement';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 40, JSON_OBJECT('subAgentCount', 2) FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'bug-fix' AND s.`stage_code` = 'peer-review';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 50, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'bug-fix' AND s.`stage_code` = 'regression-test';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 60, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'bug-fix' AND s.`stage_code` = 'gate-final';

INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 10, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'requirement-analysis';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 20, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'tech-design';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 30, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'impl-plan';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 40, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'step-implement';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 50, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'peer-review';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 60, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'test-verify';
INSERT IGNORE INTO `pipeline_stage_step` (`pipeline_id`, `stage_id`, `seq`, `step_params`)
SELECT p.id, s.id, 70, NULL FROM `pipeline_template` p, `pipeline_stage` s
WHERE p.`pipeline_code` = 'feature-dev' AND s.`stage_code` = 'doc-gate';

-- 校验
SELECT 'stage' AS what, COUNT(*) AS cnt FROM `pipeline_stage`;
SELECT 'template' AS what, pipeline_code, intent_type FROM `pipeline_template`;
SELECT 'step' AS what, p.pipeline_code, COUNT(*) AS steps FROM `pipeline_stage_step` ps
JOIN `pipeline_template` p ON p.id = ps.pipeline_id GROUP BY p.pipeline_code;
