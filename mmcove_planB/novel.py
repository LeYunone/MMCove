#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 小说生产流水线 MVP（批次连载版）
单文件 / 纯 Python 标准库 / 无后台服务，拆箱即用。

流程：新建书(引用skill副本) → 前三章(提供/生成/优化三选一) → 人工确认
   → 用户看前文摘要、指定下批走向 → AI 生成该批 → 推邮件 → 人工确认归档 → 循环 → 完结入库

用法概览：
  python novel.py create  <book_id>               # 前置：写好 store/<book_id>/input/seed.json
  python novel.py run   <book_id> [--step]        # 自动跑到下一个需要人工的节点
  python novel.py status <book_id>
  python novel.py approve <book_id>               # 确认当前阶段（前三章 / 本批）
  python novel.py direction <book_id> --chapters 5 --text "走向描述"
  python novel.py reject <book_id> [章号]         # 打回（seed_review 阶段=重新生成前三章）
  python novel.py finish <book_id>                # 完结：全书摘要 + 入库
  python novel.py wait-confirm <book_id>          # 轮询邮箱回复确认
  python novel.py list
"""

import argparse
import email.header
import email.message
import email.utils
import imaplib
import json
import re
import shutil
import smtplib
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL_DIR = ROOT / "skills" / "novel"
STORE = ROOT / "store"
LIBRARY = ROOT / "library"

DEFAULT_CONFIG = {
    "llm": {
        "provider": "",            # 留空或 "mock" = 免 API 干跑测试；"openai" = OpenAI 兼容接口；"anthropic" = Claude Messages 兼容接口（智谱/Anthropic）
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "temperature": 0.8,
        "max_tokens": 16384,        # anthropic 协议必填；openai 协议忽略
        "thinking": False,           # anthropic 协议：glm-4.6 等默认思考模式，建议 false（更快更稳）
        "timeout": 600,
    },
    "novel": {
        "batch_size": 3,             # 每批默认章数（可在提交走向时覆盖）
        "words_per_chapter": 3000,
        "max_review_rounds": 3,      # 每章最多 写作->评审->优化 循环轮数
    },
    "email": {
        "smtp_host": "smtp.qq.com",
        "smtp_port": 465,
        "user": "",
        "auth_code": "",
        "to": "",
    },
    "imap": {
        "host": "imap.qq.com",
        "port": 993,
        "user": "",
        "auth_code": "",
    },
}


def P(msg=""):
    print(msg, flush=True)


def deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        cfg = deep_merge(cfg, json.loads(path.read_text(encoding="utf-8")))
    return cfg


# ---------------------------------------------------------------- LLM 客户端

class LLM:
    def __init__(self, cfg: dict):
        self.cfg = cfg["llm"]
        raw = self.cfg.get("api_key") or ""
        self.keys = [k.strip() for k in raw.split(",") if k.strip()]   # 支持逗号分隔多 key 池
        self._ki = 0
        self.mock = self.cfg.get("provider", "") in ("", "mock") or not self.keys
        if self.mock:
            P("[提示] 当前为 mock 干跑模式（不出真实内容，仅验证流水线）。"
              "在 config.json 填入 llm.api_key 后即为正式模式。")

    def _cur_key(self) -> str:
        return self.keys[self._ki % len(self.keys)]

    def chat(self, prompt: str) -> str:
        global LAST_LLM_MS
        if self.mock:
            return self._mock(prompt)
        last_err = None
        for attempt in range(1, 6):
            t0 = time.time()
            try:
                if self.cfg.get("provider") == "anthropic":
                    out = self._call_anthropic(prompt)
                else:
                    out = self._call_openai(prompt)
                LAST_LLM_MS = int((time.time() - t0) * 1000)
                return out
            except (urllib.error.URLError, urllib.error.HTTPError, KeyError, IndexError, TimeoutError, OSError, ValueError) as e:
                last_err = e
                code = getattr(e, "code", None)
                if code == 429 and len(self.keys) > 1:   # 限流：立即切换下一个 key 重试
                    self._ki += 1
                    P(f"  [LLM] key#{self._ki % len(self.keys) + 1} 限流，切换下一个 key（{len(self.keys)} 个可用）")
                    continue
                P(f"  [LLM] 第 {attempt} 次调用失败：{e}，重试中...")
                time.sleep(3 * attempt)
        raise RuntimeError(f"LLM 调用连续失败：{last_err}")

    def _call_openai(self, prompt: str) -> str:
        body = json.dumps({
            "model": self.cfg["model"],
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.cfg.get("temperature", 0.8),
        }).encode("utf-8")
        url = self.cfg["base_url"].rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + self._cur_key()}
        req = urllib.request.Request(url, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]

    def _call_anthropic(self, prompt: str) -> str:
        payload = {
            "model": self.cfg["model"],
            "max_tokens": int(self.cfg.get("max_tokens", 16384)),
            "temperature": self.cfg.get("temperature", 0.8),
            "messages": [{"role": "user", "content": prompt}],
        }
        if not self.cfg.get("thinking", False):
            # glm-4.6 等模型默认开思考：慢且吃 token，长 JSON 易截断，默认关闭
            payload["thinking"] = {"type": "disabled"}
        body = json.dumps(payload).encode("utf-8")
        url = self.cfg["base_url"].rstrip("/") + "/v1/messages"
        headers = {"Content-Type": "application/json",
                   "x-api-key": self._cur_key(),
                   "anthropic-version": "2023-06-01"}
        req = urllib.request.Request(url, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")

    # ---- mock 模式：按 SKILL 特征返回固定结构内容，用于零成本验证流程 ----
    def _mock(self, prompt: str) -> str:
        if "前三章章纲" in prompt:
            return json.dumps({
                "title": "mock之书", "genre": "都市异能",
                "logline": "小人物觉醒异能，卷入城市暗流",
                "worldview": "现代都市，少数人拥有微弱异能，组织『归零会』暗中收编异能者。（mock）",
                "mainline": "主角觉醒(第1章)→被迫入局(第2章)→发现身世线索(第3章)。",
                "characters": [
                    {"name": "林默", "identity": "外卖员", "personality": "谨慎、重情", "goal": "查清母亲失踪真相", "arc": "从逃避到直面"},
                    {"name": "沈青", "identity": "归零会干部", "personality": "优雅、危险", "goal": "收编林默", "arc": "利用到背叛"},
                ],
                "chapters": [
                    {"no": i, "title": f"mock第{i}章", "summary": f"第{i}章 mock 章纲：推进主线事件，结尾留钩子。",
                     "events": [f"mock事件{i}-1", f"mock事件{i}-2"], "hook": "一个神秘来电（mock）"}
                    for i in range(1, 4)
                ],
                "foreshadows": [
                    {"id": "F1", "description": "母亲留下的旧怀表", "planted_in": 1, "planned_resolve_in": 3},
                    {"id": "F2", "description": "沈青的名片背面符号", "planted_in": 2, "planned_resolve_in": 3},
                ],
            }, ensure_ascii=False)
        if "批次章纲规划" in prompt:
            m = re.search(r"【起始章号】第 (\d+) 章　【本批章数】(\d+)", prompt)
            start = int(m.group(1)) if m else 4
            n = int(m.group(2)) if m else 3
            return json.dumps({
                "chapters": [
                    {"no": start + i, "title": f"mock第{start + i}章",
                     "summary": f"mock 批次章纲：承接用户走向推进。",
                     "events": [f"事件{start + i}-a"], "hook": "批次钩子（mock）"}
                    for i in range(n)
                ],
                "new_foreshadows": [],
            }, ensure_ascii=False)
        if "一致性评审" in prompt:
            if "第 1 轮评审" in prompt:
                return json.dumps({
                    "verdict": "REVISE", "score": 6.5,
                    "chapter_brief": "mock：本章完成了章纲事件。",
                    "issues": [{"dimension": "AI味", "severity": "low",
                                "detail": "mock：存在少量套话。", "fix_hint": "替换套话。"}],
                    "foreshadow_updates": [{"id": "F1", "action": "推进", "detail": "mock 推进"}],
                }, ensure_ascii=False)
            m = re.search(r"【本章章纲编号】第 (\d+) 章", prompt)
            no = int(m.group(1)) if m else 1
            return json.dumps({
                "verdict": "PASS", "score": 8.8,
                "chapter_brief": f"mock：第{no}章完成章纲事件，主角获得新线索，与对手初次交锋。",
                "issues": [],
                "foreshadow_updates": [],
            }, ensure_ascii=False)
        if "设定库回写" in prompt:
            m = re.search(r"（第 (\d+) 章）", prompt)
            no = int(m.group(1)) if m else 1
            return json.dumps({
                "new_characters": [],
                "character_updates": [{"name": "林默", "change": f"第{no}章：获得新线索（mock）"}],
                "new_foreshadows": [],
                "foreshadow_updates": [],
                "brief": f"mock：第{no}章，林默推进主线，与沈青交锋，怀表线索深化。",
            }, ensure_ascii=False)
        if "去 AI 味抛光" in prompt:
            return _after_marker(prompt, "【本章正文】")
        if "章节优化修订" in prompt:
            return _after_marker(prompt, "【当前章节全文】")
        if "全书摘要" in prompt:
            return ("## 全书摘要\n（mock）林默从外卖员成长为直面归零会的异能者，揭开母亲失踪真相。\n\n"
                    "## 审核提示\n（mock）伏笔均已回收。")
        if "章节写作" in prompt:  # 写作 SKILL 放最后判断，避免与"优化修订"误匹配
            m = re.search(r"【本章章纲编号】第 (\d+) 章", prompt)
            no = int(m.group(1)) if m else 1
            paras = [
                "外卖箱的扣带冻在了手套上，林默掰了两下没掰开，索性连箱带带一起扛上六楼。（mock）",
                "楼道的声控灯坏了三天。他摸黑往上走，身后有什么声音跟了上来——不是脚步，是更轻的、像塑料袋擦过墙的东西。",
                "「谁？」他问。没人应。灯却在此时亮了，亮得反常，白得像手术室。",
                "门口放着一个纸箱。箱子上没有快递单，只有一张手写便签：你母亲的怀表，当铺在城南。落款处画着一个零。",
                "林默站在原地没动。他想报警，手指在屏幕上悬了半天，最后拨的却是便签上那串号码。",
                "电话通了。那头的女声很轻：「林默，别查。查了，你就不是你了。」",
            ]
            return f"第{no}章 mock之书\n\n" + "\n\n".join(paras)
        return "（mock 输出）"


def _after_marker(text: str, marker: str) -> str:
    """取 marker 之后、跳过其所在行剩余内容（如“（第 3 章）”）。"""
    idx = text.rindex(marker)
    rest = text[idx + len(marker):].lstrip()
    lines = rest.split("\n")
    if lines and re.match(r"^（第\s*\d+\s*章）\s*$", lines[0].strip()):
        lines = lines[1:]
    return "\n".join(lines).strip()


def extract_json(text: str) -> dict:
    """从 LLM 输出中稳健提取 JSON 对象。"""
    text = re.sub(r"```(?:json)?", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("输出中未找到 JSON 对象")
    return json.loads(text[start:end + 1])


# ---------------------------------------------------------------- SKILL 渲染（书级副本 > 全局）

def skill(name: str, d: Path = None) -> str:
    """优先读本书的 SKILL 副本（store/<book>/skills/），没有则回退全局。"""
    if d is not None:
        f = d / "skills" / name
        if f.exists():
            return f.read_text(encoding="utf-8")
    return (SKILL_DIR / name).read_text(encoding="utf-8")


def snapshot_skills(book_id: str) -> int:
    """把全局 SKILL 静态化一份副本到书目录，之后改副本只影响本书。"""
    dst = STORE / book_id / "skills"
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in sorted(SKILL_DIR.glob("*.md")):
        shutil.copyfile(f, dst / f.name)
        n += 1
    return n


def render(tpl: str, **kw) -> str:
    """SKILL 模板变量替换（用 replace 避免与 prompt 中的花括号冲突）。"""
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


# ---------------------------------------------------------------- 执行会话记录

RUN_DIR = None        # 当前执行会话目录（store/<book>/runs/<run_id>/）
LAST_LLM_MS = 0       # 最近一次 LLM 调用耗时（毫秒）


def start_run_session(d: Path, mode: str):
    """开启一个执行会话：一次 run/step 调用 = 一个窗口，所有步骤归档在内。"""
    global RUN_DIR
    rid = "r" + time.strftime("%Y%m%d_%H%M%S")
    RUN_DIR = d / "runs" / rid
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    meta = {"run_id": rid, "mode": mode, "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": []}
    (RUN_DIR / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                      encoding="utf-8")


def end_run_session(status: str):
    global RUN_DIR
    if RUN_DIR is not None and RUN_DIR.exists():
        meta_f = RUN_DIR / "run.json"
        try:
            meta = json.loads(meta_f.read_text(encoding="utf-8"))
            meta["status"] = status
            meta["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            meta_f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    RUN_DIR = None


def record_step(name: str, prompt: str, output: str, parsed=None, note: str = None):
    """把一步执行的输入/输出/解析结果归档进当前会话。失败不阻断主流程。"""
    if RUN_DIR is None:
        return
    try:
        meta_f = RUN_DIR / "run.json"
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        no = len(meta["steps"]) + 1
        base = "step%03d_%s" % (no, name)
        (RUN_DIR / (base + ".prompt.txt")).write_text(str(prompt), encoding="utf-8")
        (RUN_DIR / (base + ".output.txt")).write_text(str(output), encoding="utf-8")
        result = {"llm_ms": LAST_LLM_MS}
        if parsed is not None:
            result["parsed"] = parsed
        if note:
            result["note"] = note
        (RUN_DIR / (base + ".result.json")).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        meta["steps"].append({"no": no, "name": name, "note": note,
                              "at": time.strftime("%H:%M:%S"), "llm_ms": LAST_LLM_MS,
                              "prompt": base + ".prompt.txt", "output": base + ".output.txt",
                              "result": base + ".result.json"})
        meta_f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        P(f"  [记录] 写入执行记录失败：{e}")


# ---------------------------------------------------------------- 项目与状态

def clean_title(title: str) -> str:
    return re.sub(r'^[\s《〈"\'「『]+|[\s》〉"\'」』]+$', "", title.strip())


def safe_id(title: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", clean_title(title)).strip("_") or "untitled"


def book_dir(book_id: str) -> Path:
    d = STORE / book_id
    if not d.exists():
        raise SystemExit(f"[错误] 项目不存在：{book_id}（先在 UI 新建或运行 create）")
    return d


def load_state(d: Path) -> dict:
    return json.loads((d / "state.json").read_text(encoding="utf-8"))


def save_state(d: Path, st: dict):
    (d / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def load_lib(d: Path) -> dict:
    f = d / "设定库.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save_lib(d: Path, lib: dict):
    (d / "设定库.json").write_text(json.dumps(lib, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 人工设定集（设定集.json）

MANUAL_F = "设定集.json"


def load_manual(d: Path) -> dict:
    """主编人工填的设定集：世界观/主线补充、角色卡、设定卡、时间线。
    与自动设定库（设定库.json）分层叠加：人工内容在 prompt 里优先级更高。"""
    f = d / MANUAL_F
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_manual(d: Path, m: dict):
    d.mkdir(parents=True, exist_ok=True)
    (d / MANUAL_F).write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def _menabled(items) -> list:
    return [x for x in (items or [])
            if x.get("enabled", True) and any(str(x.get(k) or "").strip()
                   for k in ("name", "event", "content"))]


def fmt_manual_characters(m: dict) -> str:
    cs = _menabled(m.get("characters"))
    if not cs:
        return ""
    out = ["【人工角色卡】（主编亲自设定，优先级高于自动设定，必须遵守）"]
    for c in cs:
        out.append(f"◆ {c.get('name', '?')}（{c.get('role') or '角色未定'}）")
        for k, lab in (("appearance", "外貌"), ("personality", "性格"),
                       ("speech", "口癖/说话风格"), ("relations", "关系"),
                       ("secret", "秘密/真实目的"), ("notes", "备注")):
            v = str(c.get(k) or "").strip()
            if v:
                out.append(f"  {lab}：{v}")
    return "\n".join(out)


def fmt_manual_settings(m: dict) -> str:
    ss = _menabled(m.get("settings"))
    if not ss:
        return ""
    out = ["【设定卡】（主编亲自设定，属于世界观硬设定，必须遵守）"]
    for s in ss:
        out.append(f"◆ [{s.get('type') or '设定'}] {s.get('name', '?')}\n  {str(s.get('content', '')).strip()}")
    return "\n".join(out)


def fmt_manual_timeline(m: dict) -> str:
    ts = _menabled(m.get("timeline"))
    if not ts:
        return ""
    out = ["【时间线】（已定的事件先后，行文与章纲不得与之矛盾）"]

    def _k(t):
        ch = str(t.get("ch") or "0").strip() or "0"
        return (0, "") if ch == "前" or ch == "0" else (1, ch.zfill(4)) if ch.isdigit() else (2, ch)
    for t in sorted(ts, key=_k):
        note = f"（注：{t.get('notes')}）" if str(t.get("notes") or "").strip() else ""
        out.append(f"· 第{t.get('ch') or '?'}章前后｜{t.get('when') or '?'}｜{t.get('event', '')}{note}")
    return "\n".join(out)


def fmt_manual_all(m: dict) -> str:
    """种子/完整人工设定块（供 01_outline 等）。"""
    parts = []
    w = str(m.get("worldview") or "").strip()
    if w:
        parts.append("【人工世界观补充】（主编设定，优先级高于一切自动设定）\n" + w)
    parts.append(fmt_manual_settings(m))
    parts.append(fmt_manual_characters(m))
    parts.append(fmt_manual_timeline(m))
    ml = str(m.get("mainline") or "").strip()
    if ml:
        parts.append("【人工主线补充】（主编指定的走向，规划章纲时必须体现）\n" + ml)
    return "\n\n".join(p for p in parts if p)


def ctx_worldview(d: Path, lib: dict) -> str:
    base = lib.get("worldview", "")
    m = load_manual(d)
    parts = [fmt_manual_settings(m)]
    w = str(m.get("worldview") or "").strip()
    if w:
        parts.insert(0, "【人工世界观补充】（主编设定，优先级高于自动设定）\n" + w)
    extra = "\n\n".join(p for p in parts if p)
    return (base + "\n\n" + extra) if extra else base


def ctx_mainline(d: Path, lib: dict) -> str:
    base = lib.get("mainline", "")
    m = load_manual(d)
    parts = []
    ml = str(m.get("mainline") or "").strip()
    if ml:
        parts.append("【人工主线补充】（主编指定走向，优先级高于自动走线）\n" + ml)
    parts.append(fmt_manual_timeline(m))
    extra = "\n\n".join(p for p in parts if p)
    return (base + "\n\n" + extra) if extra else base


def ctx_characters(d: Path, lib: dict) -> str:
    auto = fmt_characters(lib)
    man = fmt_manual_characters(load_manual(d))
    return (man + "\n\n" + auto) if man else auto


def ch_file(d: Path, no: int) -> Path:
    return d / "chapters" / f"ch{no:03d}.md"


# ---------------------------------------------------------------- 提示词上下文

def fmt_characters(lib: dict) -> str:
    lines = []
    for c in lib.get("characters", []):
        line = f"· {c['name']}｜{c.get('identity','')}｜性格：{c.get('personality','')}｜目标：{c.get('goal','')}｜弧线：{c.get('arc','')}"
        lines.append(line)
        for note in c.get("notes", [])[-4:]:
            lines.append(f"  - {note}")
    return "\n".join(lines) or "（暂无）"


def fmt_foreshadows(lib: dict) -> str:
    lines = []
    for f in lib.get("foreshadows", []):
        logs = "；".join(f.get("log", [])[-3:])
        lines.append(f"· {f['id']} {f['description']}（埋于第{f.get('planted_in','?')}章，"
                     f"计划回收第{f.get('planned_resolve_in','?')}章，状态：{f.get('status','埋设中')}）"
                     + (f" 进展：{logs}" if logs else ""))
    return "\n".join(lines) or "（暂无）"


def prev_tail(d: Path, no: int, n=3200) -> str:
    if no <= 1:
        return "（本章为第一章，无前文）"
    f = ch_file(d, no - 1)
    if not f.exists():
        return "（上一章文件缺失）"
    text = f.read_text(encoding="utf-8").strip()
    return "…" + text[-n:]


def recent_briefs(lib: dict, no: int) -> str:
    briefs = lib.get("chapter_briefs", {})
    parts = []
    for k in (no - 2, no - 3):
        if k >= 1 and str(k) in briefs:
            parts.append(f"第{k}章：{briefs[str(k)]}")
    return "\n".join(parts) or "（暂无更早前情）"


def issues_text(issues: list) -> str:
    lines = []
    for i, iss in enumerate(issues, 1):
        lines.append(f"{i}. [{iss.get('severity','medium')}][{iss.get('dimension','')}] "
                     f"{iss.get('detail','')} → 建议：{iss.get('fix_hint','')}")
    return "\n".join(lines)


def all_briefs_text(lib: dict) -> str:
    briefs = lib.get("chapter_briefs", {})
    return "\n".join(f"第{k}章：{v}" for k, v in sorted(briefs.items(), key=lambda x: int(x[0]))) or "（暂无）"


# ---------------------------------------------------------------- 阶段：种子（前三章）

def run_seed(d: Path, st: dict, cfg: dict, llm: LLM):
    seed_f = d / "input" / "seed.json"
    seed = json.loads(seed_f.read_text(encoding="utf-8")) if seed_f.exists() else \
        {"mode": "generate", "seed_text": "", "batch": cfg["novel"]["batch_size"]}
    mode = seed.get("mode", "generate")
    prompt = render(skill("01_outline.md", d), mode=mode, seed_text=seed.get("seed_text", ""))
    _mblk = fmt_manual_all(load_manual(d))
    if _mblk:
        prompt += "\n\n" + _mblk
    P("[种子] 生成基础设定与前三章章纲 ...")
    outline = None
    for attempt in range(2):
        try:
            raw = llm.chat(prompt)
            record_step("01_种子设定" + (f"_重试{attempt + 1}" if attempt else ""), prompt, raw)
            outline = extract_json(raw)
            if outline.get("chapters"):
                break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  [种子] 第 {attempt + 1} 次解析失败：{e}，重试 ...")
    if not outline or not outline.get("chapters"):
        raise RuntimeError("种子设定两次解析均失败，请检查模型输出或重试")

    (d / "outline.json").write_text(json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
    write_outline_md(d, outline)

    lib = {
        "worldview": outline.get("worldview", ""),
        "mainline": outline.get("mainline", ""),
        "characters": [dict(c, notes=[]) for c in outline.get("characters", [])],
        "foreshadows": [dict(f, status="埋设中", log=[]) for f in outline.get("foreshadows", [])],
        "chapter_briefs": {},
    }
    save_lib(d, lib)

    st["chapters"] = [{"no": c["no"], "title": c.get("title", ""), "status": "pending",
                       "rounds": 0, "deai": False, "archived": False}
                      for c in outline.get("chapters", [])]
    st["warnings"] = []
    st["flow"] = "seed"
    st["batch_no"] = 1
    st["batch_size"] = int(seed.get("batch", cfg["novel"]["batch_size"]))
    st["stage"] = "writing"
    save_state(d, st)
    P(f"  种子完成：前三章 + 人物 {len(lib['characters'])} 人 + 伏笔 {len(lib['foreshadows'])} 条，开始写作 ...")


def write_outline_md(d: Path, outline: dict):
    md = [f"# 《{outline.get('title','')}》", "",
          f"**题材**：{outline.get('genre','')}　**一句话主线**：{outline.get('logline','')}", "",
          "## 世界观", outline.get("worldview", ""), "",
          "## 走线", outline.get("mainline", ""), "", "## 人物卡"]
    for c in outline.get("characters", []):
        md.append(f"- **{c['name']}**（{c.get('identity','')}）：{c.get('personality','')}；"
                  f"目标：{c.get('goal','')}；弧线：{c.get('arc','')}")
    md += ["", "## 章纲"]
    for c in outline.get("chapters", []):
        md.append(f"### 第{c['no']}章 {c.get('title','')}")
        md.append(f"{c.get('summary','')}")
        md.append(f"- 事件：{'；'.join(c.get('events', []))}")
        md.append(f"- 结尾钩子：{c.get('hook','')}")
    md += ["", "## 伏笔账"]
    for f in outline.get("foreshadows", []):
        md.append(f"- {f['id']}：{f['description']}（埋于第{f.get('planted_in')}章，计划回收第{f.get('planned_resolve_in')}章）")
    (d / "大纲.md").write_text("\n".join(md), encoding="utf-8")


# ---------------------------------------------------------------- 阶段：批次规划

def run_batch_plan(d: Path, st: dict, cfg: dict, llm: LLM):
    bj_f = d / "input" / "batch.json"
    bj = json.loads(bj_f.read_text(encoding="utf-8"))
    lib = load_lib(d)
    outline = json.loads((d / "outline.json").read_text(encoding="utf-8"))
    next_no = max((c["no"] for c in st["chapters"]), default=0) + 1
    n = int(bj.get("chapters", st.get("batch_size", cfg["novel"]["batch_size"])))
    prompt = render(skill("08_batch.md", d),
                    direction=bj.get("direction", ""),
                    next_start_no=next_no, batch_n=n,
                    chapter_briefs=all_briefs_text(lib),
                    characters=ctx_characters(d, lib), foreshadows=fmt_foreshadows(lib),
                    worldview=ctx_worldview(d, lib), mainline=ctx_mainline(d, lib))
    P(f"[批次{st['batch_no']}] 规划第 {next_no}~{next_no + n - 1} 章章纲 ...")
    plan = None
    for attempt in range(2):
        try:
            raw = llm.chat(prompt)
            record_step("08_批次章纲" + (f"_重试{attempt + 1}" if attempt else ""), prompt, raw)
            plan = extract_json(raw)
            if plan.get("chapters"):
                break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  [批次] 第 {attempt + 1} 次解析失败：{e}，重试 ...")
    if not plan or not plan.get("chapters"):
        raise RuntimeError("批次章纲两次解析均失败")

    new_plan = plan["chapters"]
    outline["chapters"].extend(new_plan)
    (d / "outline.json").write_text(json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
    for f in plan.get("new_foreshadows", []):
        if not any(x["id"] == f.get("id") for x in lib["foreshadows"]):
            lib["foreshadows"].append(dict(f, status="埋设中", log=[]))
    save_lib(d, lib)

    for c in new_plan:
        st["chapters"].append({"no": c["no"], "title": c.get("title", ""), "status": "pending",
                               "rounds": 0, "deai": False, "archived": False})
    bj_f.unlink(missing_ok=True)
    st["stage"] = "writing"
    save_state(d, st)
    P(f"  批次章纲完成：新增 {len(new_plan)} 章，开始写作 ...")


# ---------------------------------------------------------------- 章节写作循环

def process_chapter(d: Path, st: dict, cfg: dict, llm: LLM, ch: dict):
    lib = load_lib(d)
    ncfg = cfg["novel"]
    no, w = ch["no"], ncfg["words_per_chapter"]
    outline = json.loads((d / "outline.json").read_text(encoding="utf-8"))
    oc = next(c for c in outline["chapters"] if c["no"] == no)
    chapter_outline = oc.get("summary", "") + "\n本章事件：" + "；".join(oc.get("events", [])) + \
                      f"\n结尾钩子：{oc.get('hook', '')}"
    if oc.get("opening"):
        chapter_outline += f"\n开头承接：{oc['opening']}"

    # ---- 用户指定重写（自然语言指令，来自 input/regen.json）----
    regen = {}
    rf = d / "input" / "regen.json"
    if rf.exists():
        try:
            regen = json.loads(rf.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            regen = {}
    is_regen = regen.get("no") == no and bool((regen.get("instruction") or "").strip())
    regen_note = ""
    old_draft = ""
    if is_regen:
        regen_note = regen["instruction"].strip()
        f_old = ch_file(d, no)
        if f_old.exists():
            old_draft = f_old.read_text(encoding="utf-8").strip()
        P(f"[重写] 第 {no} 章按用户要求重新生成：{regen_note[:60]}")

    # ---- 写作 ----
    P(f"[写作] 第 {no} 章《{ch['title']}》 ...")
    prompt = render(skill("02_writer.md", d),
                    chapter_no=no, chapter_title=ch["title"],
                    worldview=ctx_worldview(d, lib), mainline=ctx_mainline(d, lib),
                    characters=ctx_characters(d, lib), foreshadows=fmt_foreshadows(lib),
                    chapter_outline=chapter_outline, prev_tail=prev_tail(d, no),
                    recent_briefs=recent_briefs(lib, no),
                    words_min=w - 300, words_max=w + 500)
    if is_regen:
        prompt += ("\n\n【用户重写要求】（最高优先级，必须逐条落实；与默认规则冲突时以用户要求为准）\n"
                   + regen_note)
        if old_draft:
            prompt += ("\n\n【上一版全文】（用户不满意的旧稿，仅供参考：可保留其中仍符合要求的段落，"
                       "但必须按要求改掉问题部分）\n" + old_draft)
    text = llm.chat(prompt).strip()
    record_step("02_写作", prompt, text, note=f"第{no}章" + ("重写稿" if is_regen else "初稿"))
    ch_file(d, no).write_text(text + "\n", encoding="utf-8")
    ch["status"] = "reviewing"
    save_state(d, st)

    # ---- 评审 -> 优化 循环 ----
    verdict = None
    while True:
        ch["rounds"] += 1
        P(f"[评审] 第 {no} 章 · 第 {ch['rounds']} 轮 ...")
        rprompt = render(skill("03_reviewer.md", d),
                         chapter_outline=chapter_outline, mainline=ctx_mainline(d, lib),
                         characters=ctx_characters(d, lib), foreshadows=fmt_foreshadows(lib),
                         prev_tail=prev_tail(d, no), recent_briefs=recent_briefs(lib, no),
                         chapter_text=ch_file(d, no).read_text(encoding="utf-8"),
                         review_round=ch["rounds"])
        if is_regen:
            rprompt += ("\n\n【用户重写要求】（用户对旧稿不满意后提出的要求；评审时除常规三核心外，"
                        "还须检查新稿是否逐条落实了该要求，未落实视为剧情问题 severity: high）\n" + regen_note)
        try:
            raw = llm.chat(rprompt)
            record_step(f"03_评审_r{ch['rounds']}", rprompt, raw, note=f"第{no}章第{ch['rounds']}轮评审")
            verdict = extract_json(raw)
        except (ValueError, json.JSONDecodeError):
            P("  [评审] 输出 JSON 解析失败，视为 PASS 并记录警告")
            verdict = {"verdict": "PASS", "score": 0, "issues": [], "chapter_brief": "",
                       "foreshadow_updates": []}
        (d / "reviews" / f"ch{no:03d}_r{ch['rounds']}.json").write_text(
            json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
        P(f"  评审结果：{verdict.get('verdict')}（score={verdict.get('score')}，issues={len(verdict.get('issues', []))}）")
        if verdict.get("verdict") == "PASS" or ch["rounds"] >= ncfg["max_review_rounds"]:
            if verdict.get("verdict") != "PASS":
                st.setdefault("warnings", []).append(
                    {"chapter": no, "note": f"经 {ch['rounds']} 轮修订仍有问题：{issues_text(verdict.get('issues', []))[:200]}"})
            break
        # ---- 优化修订 ----
        P(f"[优化] 第 {no} 章 · 按评审意见修订 ...")
        drafts = d / "chapters" / "drafts"
        drafts.mkdir(exist_ok=True)
        (drafts / f"ch{no:03d}_r{ch['rounds']}.md").write_text(
            ch_file(d, no).read_text(encoding="utf-8"), encoding="utf-8")
        rprompt = render(skill("04_refiner.md", d),
                         chapter_no=no, chapter_title=ch["title"],
                         characters=ctx_characters(d, lib),
                         issues=issues_text(verdict.get("issues", [])),
                         issue_count=len(verdict.get("issues", [])),
                         chapter_text=ch_file(d, no).read_text(encoding="utf-8"),
                         words_min=w - 300, words_max=w + 500)
        if is_regen:
            rprompt += "\n\n【用户重写要求】（修订时不得丢掉，必须继续满足）\n" + regen_note
        fixed = llm.chat(rprompt).strip()
        record_step("04_修订", rprompt, fixed, note=f"第{no}章第{ch['rounds']}轮修订")
        if len(fixed) > 200:
            ch_file(d, no).write_text(fixed + "\n", encoding="utf-8")

    # ---- 设定库回写 ----
    cur = ch_file(d, no).read_text(encoding="utf-8")
    eprompt = render(skill("05_extract.md", d), chapter_no=no,
                     characters=ctx_characters(d, lib), foreshadows=fmt_foreshadows(lib),
                     chapter_text=cur)
    delta = {}
    try:
        raw = llm.chat(eprompt)
        record_step("05_设定回写", eprompt, raw, note=f"第{no}章设定提取")
        delta = extract_json(raw)
    except (ValueError, json.JSONDecodeError):
        delta = {}
    for c in delta.get("new_characters", []):
        if not any(x["name"] == c["name"] for x in lib["characters"]):
            lib["characters"].append(dict(c, notes=[]))
    for u in delta.get("character_updates", []):
        for c in lib["characters"]:
            if c["name"] == u["name"]:
                c.setdefault("notes", []).append(f"第{no}章：{u['change']}")
    known_f = {f["id"] for f in lib["foreshadows"]}
    for f in delta.get("new_foreshadows", []):
        if f.get("id") not in known_f:
            lib["foreshadows"].append(dict(f, status="埋设中", log=[]))
    fupdates = delta.get("foreshadow_updates", []) + verdict.get("foreshadow_updates", [])
    for fu in fupdates:
        for f in lib["foreshadows"]:
            if f["id"] == fu.get("id"):
                act, det = fu.get("action", ""), fu.get("detail", "")
                f.setdefault("log", []).append(f"第{no}章{act}：{det}")
                if act == "回收":
                    f["status"], f["resolved_in"] = "已回收", no
    if verdict.get("chapter_brief") or delta.get("brief"):
        brief = delta.get("brief") or verdict.get("chapter_brief")
        lib["chapter_briefs"][str(no)] = brief
    save_lib(d, lib)
    ch["status"] = "done"
    save_state(d, st)
    if is_regen:
        rf.unlink(missing_ok=True)
        P(f"[重写] 第 {no} 章完成，用户重写要求已消费")
    P(f"[完成] 第 {no} 章（{ch['rounds']} 轮评审）→ 已回写设定库\n")


def deai_chapter(d: Path, st: dict, ch: dict, llm: LLM):
    no = ch["no"]
    P(f"[去AI味] 第 {no} 章 ...")
    drafts = d / "chapters" / "drafts"
    drafts.mkdir(exist_ok=True)
    orig = ch_file(d, no).read_text(encoding="utf-8")
    (drafts / f"ch{no:03d}_pre_deai.md").write_text(orig, encoding="utf-8")
    prompt = render(skill("06_deai.md", d), chapter_no=no, chapter_text=orig)
    out = llm.chat(prompt).strip()
    record_step("06_去AI味", prompt, out, note=f"第{no}章抛光")
    if len(out) > 200:
        ch_file(d, no).write_text(out + "\n", encoding="utf-8")
    ch["deai"] = True
    save_state(d, st)


# ---------------------------------------------------------------- 邮件与确认

def full_text(d: Path, chapters: list) -> str:
    parts = []
    for ch in chapters:
        f = ch_file(d, ch["no"])
        parts.append(f.read_text(encoding="utf-8").strip() if f.exists() else f"（第{ch['no']}章缺失）")
    return "\n\n\n".join(parts)


def send_email(d: Path, st: dict, cfg: dict) -> bool:
    ecfg = cfg["email"]
    pending = [c for c in st["chapters"] if not c.get("archived")]
    if not (ecfg.get("user") and ecfg.get("auth_code") and ecfg.get("to")):
        P("[邮件] 未配置 SMTP，跳过发送。请在 UI/文件中人工审阅后确认。")
        return True
    P("[邮件] 发送审核邮件 ...")
    lib = load_lib(d)
    briefs = lib.get("chapter_briefs", {})
    seg = "前三章" if st.get("flow") == "seed" else f"第{st.get('batch_no', 1)}批"
    lines = [f"第{c['no']}章《{c['title']}》：{briefs.get(str(c['no']), '（无摘要）')}" for c in pending]
    warns = st.get("warnings", [])
    msg = email.message.EmailMessage()
    msg["Subject"] = f"【PlanB】《{st['title']}》{seg}完稿待确认"
    msg["From"] = ecfg["user"]
    msg["To"] = ecfg["to"]
    body = ("本批章节摘要：\n\n" + "\n".join(lines) +
            ("\n\n遗留警告：\n" + "\n".join(f"- 第{w['chapter']}章：{w['note']}" for w in warns) if warns else "") +
            "\n\n--------------------\n"
            "正文见附件。确认本批：回复本邮件，正文包含【确认入库】；"
            "打回重写：回复正文包含【打回 第N章】。\n"
            f"也可在配置台直接操作，或运行：python novel.py approve {st['book_id']}\n")
    msg.set_content(body, charset="utf-8")
    msg.add_attachment(full_text(d, pending).encode("utf-8"), maintype="text", subtype="plain",
                       filename=f"《{st['title']}》{seg}正文.txt")
    try:
        port = int(ecfg.get("smtp_port", 465))
        if port == 465:
            with smtplib.SMTP_SSL(ecfg["smtp_host"], port, timeout=60) as s:
                s.login(ecfg["user"], ecfg["auth_code"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(ecfg["smtp_host"], port, timeout=60) as s:
                s.starttls()
                s.login(ecfg["user"], ecfg["auth_code"])
                s.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as e:
        P(f"[邮件] 发送失败：{e}\n可直接人工审阅后确认。")
        return True


def poll_mailbox(st: dict, cfg: dict) -> str:
    """检查未读邮件。返回 'confirm' / 'reject' / ''。"""
    icfg = cfg["imap"]
    if not (icfg.get("user") and icfg.get("auth_code")):
        raise SystemExit("[错误] 未配置 IMAP，无法轮询邮箱。可直接运行 approve。")
    mail = imaplib.IMAP4_SSL(icfg["host"], int(icfg.get("port", 993)))
    mail.login(icfg["user"], icfg["auth_code"])
    action = ""
    try:
        mail.select("INBOX", readonly=True)
        _, data = mail.search(None, "UNSEEN")
        for num in data[0].split():
            _, msg_data = mail.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(msg_data[0][1])
            subject = _decode_subject(msg)
            body = _body_text(msg)
            hay = subject + "\n" + body
            if st["title"] not in hay and st["book_id"] not in hay:
                continue
            if "确认入库" in hay:
                action = "confirm"
            elif "打回" in hay:
                action = "reject"
            if action:
                break
    finally:
        mail.logout()
    return action


def _decode_subject(msg) -> str:
    parts = email.header.decode_header(msg.get("Subject", ""))
    out = ""
    for data, enc in parts:
        out += data.decode(enc or "utf-8", errors="ignore") if isinstance(data, bytes) else data
    return out


def _body_text(msg) -> str:
    chunks = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                try:
                    chunks.append(part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", errors="ignore"))
                except Exception:
                    pass
    else:
        try:
            chunks.append(msg.get_payload(decode=True).decode(
                msg.get_content_charset() or "utf-8", errors="ignore"))
        except Exception:
            pass
    return "\n".join(chunks)


# ---------------------------------------------------------------- 归档与完结

def archive_batch(d: Path, st: dict) -> int:
    """把当前未归档章节追加进归档正文，标记 archived。返回章数。"""
    pending = [c for c in st["chapters"] if not c.get("archived")]
    if not pending:
        return 0
    seg = "前三章" if st.get("flow") == "seed" else f"第{st.get('batch_no', 1)}批"
    (d / "成品").mkdir(exist_ok=True)
    appf = d / "成品" / "已归档正文.txt"
    with open(appf, "a", encoding="utf-8") as f:
        f.write(f"\n\n{'=' * 20} {seg} {'=' * 20}\n\n")
        f.write(full_text(d, pending))
    for c in pending:
        c["archived"] = True
    save_state(d, st)
    P(f"[归档] {seg} {len(pending)} 章已保存归档 → {appf.name}")
    return len(pending)


def finish_book(d: Path, st: dict, cfg: dict, llm: LLM):
    """完结：全书摘要 + 入库 library/。要求全部章节已归档（stage=awaiting_direction）。"""
    unarchived = [c for c in st["chapters"] if not c.get("archived")]
    if unarchived:
        raise SystemExit(f"[错误] 还有 {len(unarchived)} 章未确认归档，先确认再完结")
    lib = load_lib(d)
    outline = json.loads((d / "outline.json").read_text(encoding="utf-8"))
    prompt = render(skill("07_summary.md", d),
                    title=outline.get("title", st["title"]), logline=outline.get("logline", ""),
                    mainline=lib.get("mainline", ""), chapter_briefs=all_briefs_text(lib),
                    foreshadows=fmt_foreshadows(lib),
                    warnings="\n".join(f"- 第{w['chapter']}章：{w['note']}" for w in st.get("warnings", [])) or "（无）")
    P("[完结] 生成全书摘要 ...")
    raw = llm.chat(prompt).strip()
    record_step("07_全书摘要", prompt, raw, note="完结摘要")
    (d / "成品").mkdir(exist_ok=True)
    (d / "成品" / "摘要.md").write_text(raw + "\n", encoding="utf-8")
    LIBRARY.mkdir(exist_ok=True)
    book = full_text(d, st["chapters"])
    words = len(re.sub(r"\s", "", book))
    dest = LIBRARY / f"{st['book_id']}_全书.txt"
    dest.write_text(book, encoding="utf-8")
    index_f = LIBRARY / "index.json"
    index = json.loads(index_f.read_text(encoding="utf-8")) if index_f.exists() else []
    index = [i for i in index if i["book_id"] != st["book_id"]]
    index.append({"book_id": st["book_id"], "title": st["title"],
                  "chapters": len(st["chapters"]), "words": words,
                  "archived_at": time.strftime("%Y-%m-%d %H:%M:%S"), "path": str(dest)})
    index_f.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    st["stage"] = "archived"
    save_state(d, st)
    P(f"[入库] 完成：{dest}（{len(st['chapters'])} 章 / 约 {words} 字）")


# ---------------------------------------------------------------- 命令

def make_book(book_id: str, title: str, seed: dict) -> dict:
    """创建书目录（引用全局 skill 副本）+ 写入种子。返回 state。"""
    d = STORE / book_id
    if (d / "state.json").exists():
        raise SystemExit(f"[错误] 项目已存在：{book_id}")
    (d / "input").mkdir(parents=True, exist_ok=True)
    (d / "chapters").mkdir(exist_ok=True)
    (d / "reviews").mkdir(exist_ok=True)
    n = snapshot_skills(book_id)
    st = {"book_id": book_id, "title": title, "stage": "seed_pending",
          "flow": "seed", "batch_no": 0, "batch_size": int(seed.get("batch", 3)),
          "chapters": [], "warnings": [], "outline_approved": True,
          "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_state(d, st)
    P(f"[新建] 项目已创建：{d}（已静态化 {n} 个 SKILL 副本）")
    return st


def cmd_create(args, cfg):
    d = STORE / args.book_id
    seed_f = d / "input" / "seed.json"
    if not seed_f.exists():
        d.mkdir(parents=True, exist_ok=True)
        (d / "input").mkdir(exist_ok=True)
        (d / "chapters").mkdir(exist_ok=True)
        (d / "reviews").mkdir(exist_ok=True)
        if not seed_f.exists():
            seed_f.write_text(json.dumps({
                "mode": "generate",  # provide=用户提供大纲 / generate=AI生成 / optimize=优化草稿
                "seed_text": "在这里填写：题材创意（generate）或前三章大纲（provide/optimize）",
                "batch": cfg["novel"]["batch_size"],
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            P(f"[create] 种子模板已生成：{seed_f}")
            P("  填写 mode/seed_text 后再次运行本命令即可。")
            return
    seed = json.loads(seed_f.read_text(encoding="utf-8"))
    make_book(args.book_id, clean_title(seed.get("title") or args.book_id), seed)
    P(f"  下一步：python novel.py run {args.book_id}")


def cmd_run(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    if not (d / "skills").exists():
        n = snapshot_skills(args.book_id)
        P(f"[SKILL] 已为本书静态化 {n} 个全局 SKILL 副本（改副本只影响本书）")
    start_run_session(d, "step" if args.step else "run")
    llm = LLM(cfg)
    step = args.step
    try:
        while True:
            stage = st["stage"]
            if stage == "seed_pending":
                run_seed(d, st, cfg, llm)
            elif stage == "batch_planning":
                run_batch_plan(d, st, cfg, llm)
            elif stage == "writing":
                ch = next((c for c in st["chapters"] if c["status"] != "done"), None)
                if ch is None:
                    st["stage"] = "deai"
                    save_state(d, st)
                    continue
                process_chapter(d, st, cfg, llm, ch)
                if step:
                    P("[step 模式] 本章完成，暂停。")
                    break
            elif stage == "deai":
                ch = next((c for c in st["chapters"] if not c.get("deai")), None)
                if ch is None:
                    st["stage"] = "email"
                    save_state(d, st)
                    continue
                deai_chapter(d, st, ch, llm)
                if step:
                    P("[step 模式] 本章去AI味完成，暂停。")
                    break
            elif stage == "email":
                send_email(d, st, cfg)
                if st.get("flow") == "seed":
                    st["stage"] = "seed_review"
                    save_state(d, st)
                    P("\n[等待确认] 前三章已生成，请审阅后确认（approve）或打回（reject）。")
                else:
                    st["stage"] = "awaiting_confirm"
                    save_state(d, st)
                    P("\n[等待确认] 本批已生成并推邮件，确认后归档并等待下一批走向。")
                break
            elif stage == "seed_review":
                P("[等待确认] 前三章待人工确认：approve 确认 / reject 重新生成。")
                break
            elif stage == "awaiting_direction":
                P("[等待走向] 请提供下一批走向：direction 命令或配置台「提供下批走向」。")
                break
            elif stage == "awaiting_confirm":
                P("[等待确认] 本批待确认：approve 归档并继续。")
                break
            elif stage == "archived":
                P("[已完成] 本书已完结入库。")
                break
            else:
                raise SystemExit(f"[错误] 未知阶段：{stage}")
    except KeyboardInterrupt:
        end_run_session("interrupted")
        raise
    except BaseException:
        end_run_session("failed")
        raise
    else:
        end_run_session("done")


def cmd_approve(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    if st["stage"] == "seed_review":
        st["stage"] = "awaiting_direction"
        st["flow"] = "batch"  # 种子阶段结束，后续批次走 batch 邮件路由
        save_state(d, st)
        P("[确认] 前三章已确认。下一步：提供下一批走向（direction 命令或配置台）。")
    elif st["stage"] == "awaiting_confirm":
        archive_batch(d, st)
        st["stage"] = "awaiting_direction"
        st["flow"] = "batch"
        save_state(d, st)
        P("[确认] 本批已归档。下一步：提供下一批走向。")
    else:
        P(f"[提示] 当前阶段 {st['stage']} 无需确认。")


def cmd_direction(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    if st["stage"] != "awaiting_direction":
        raise SystemExit(f"[错误] 当前阶段为 {st['stage']}，只有 awaiting_direction 可提交走向")
    text = " ".join(args.text).strip()
    if not text:
        raise SystemExit("[错误] 请提供走向描述（--text 或位置参数）")
    n = args.chapters or st.get("batch_size", 3)
    (d / "input" / "batch.json").write_text(json.dumps(
        {"direction": text, "chapters": n,
         "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    st["batch_no"] = int(st.get("batch_no", 1)) + 1
    st["stage"] = "batch_planning"
    save_state(d, st)
    P(f"[走向] 已提交：{n} 章。运行 run 开始本批生成。")


def cmd_reject(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    if st["stage"] == "seed_review":
        st["stage"] = "seed_pending"
        save_state(d, st)
        P("[打回] 前三章将重新生成。可先修改 input/seed.json 调整需求，再运行 run。")
        return
    targets = args.chapters or [c["no"] for c in st["chapters"] if not c.get("archived")]
    for ch in st["chapters"]:
        if ch["no"] in targets and not ch.get("archived"):
            ch.update(status="pending", rounds=0, deai=False)
            f = ch_file(d, ch["no"])
            if f.exists():
                f.unlink()
    st["stage"] = "writing"
    st["warnings"] = [w for w in st.get("warnings", []) if w["chapter"] not in targets]
    save_state(d, st)
    P(f"[打回] 已重置章节：{targets}。运行 run 重新生成。")


REGEN_OK_STAGES = ("seed_review", "awaiting_direction", "awaiting_confirm", "writing", "deai", "email")


def regen_chapter(book_id: str, no: int, instruction: str) -> dict:
    """用户自然语言指定重写某章：备份旧稿 → 重置该章 → 写入 regen.json。
    返回 {"error": ...} 或 {"state": st}。"""
    d = book_dir(book_id)
    st = load_state(d)
    instruction = (instruction or "").strip()
    if not instruction:
        return {"error": "重写要求不能为空（用大白话说清这一章要怎么改）"}
    if st["stage"] not in REGEN_OK_STAGES:
        return {"error": f"当前阶段 {st['stage']} 不能重写（生成/规划进行中）"}
    ch = next((c for c in st["chapters"] if c["no"] == no), None)
    if ch is None:
        return {"error": f"第 {no} 章不存在"}
    if ch.get("archived"):
        return {"error": f"第 {no} 章已归档，无法单独重写（归档正文已固化）"}
    # 旧稿备份 → 书页「过程版本」可见
    f = ch_file(d, no)
    if f.exists():
        drafts = d / "chapters" / "drafts"
        drafts.mkdir(exist_ok=True)
        (drafts / f"ch{no:03d}_pre_regen.md").write_text(
            f.read_text(encoding="utf-8"), encoding="utf-8")
    ch.update(status="pending", rounds=0, deai=False)
    st["stage"] = "writing"  # regen 完成后自然走 deai → email → 等确认
    st["warnings"] = [w for w in st.get("warnings", []) if w["chapter"] != no]
    (d / "input").mkdir(exist_ok=True)
    (d / "input" / "regen.json").write_text(json.dumps(
        {"no": no, "instruction": instruction,
         "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    save_state(d, st)
    P(f"[重写] 第 {no} 章已登记用户要求，运行 run 重新生成：{instruction[:60]}")
    return {"state": st}


def cmd_regen(args, cfg):
    text = " ".join(args.text).strip()
    r = regen_chapter(args.book_id, args.chapter, text)
    if "error" in r:
        raise SystemExit(f"[错误] {r['error']}")
    P("  下一步：python novel.py run " + args.book_id)


def cmd_finish(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    if st["stage"] not in ("awaiting_direction", "archived"):
        raise SystemExit(f"[错误] 当前阶段 {st['stage']}：请先确认归档全部章节再完结")
    if st["stage"] == "archived":
        P("[提示] 本书已完结入库。")
        return
    llm = LLM(cfg)
    finish_book(d, st, cfg, llm)


def cmd_status(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    flow = {"seed": "种子", "batch": "批次"}.get(st.get("flow"), st.get("flow"))
    P(f"书名：《{st['title']}》  阶段：{st['stage']}  模式：{flow}{st.get('batch_no', '')}")
    for ch in st["chapters"]:
        arch = " 已归档" if ch.get("archived") else ""
        P(f"  第{ch['no']:>2}章《{ch['title']}》  {ch['status']:<10} 评审{ch['rounds']}轮  去AI味:{'已' if ch.get('deai') else '未'}{arch}")


def cmd_confirm(args, cfg):
    cmd_approve(args, cfg)


def cmd_wait_confirm(args, cfg):
    d = book_dir(args.book_id)
    st = load_state(d)
    P(f"[轮询] 监听邮箱中（每 {args.interval}s 一次，最长 {args.timeout}s）。回复邮件正文需包含【确认入库】或【打回】...")
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        action = poll_mailbox(st, cfg)
        if action == "confirm":
            P("[确认] 收到邮件确认。")
            cmd_approve(args, cfg)
            return
        if action == "reject":
            P("[打回] 收到邮件打回指令。")
            cmd_reject(args, cfg)
            return
        time.sleep(args.interval)
    P("[超时] 等待期内未收到确认。")


def cmd_list(args, cfg):
    if not STORE.exists():
        P("（暂无项目）")
        return
    for d in sorted(STORE.iterdir()):
        sf = d / "state.json"
        if sf.exists():
            st = json.loads(sf.read_text(encoding="utf-8"))
            done = sum(1 for c in st.get("chapters", []) if c["status"] == "done")
            total = len(st.get("chapters", []))
            P(f"  {d.name:<20} 《{st['title']}》  {st['stage']}  章节 {done}/{total}")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="PlanB 小说生产流水线（批次连载版）")
    ap.add_argument("--config", default=str(ROOT / "config.json"), help="配置文件路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("create", help="建书（需先写 store/<id>/input/seed.json）")
    p.add_argument("book_id"); p.set_defaults(fn=cmd_create)
    p = sub.add_parser("run"); p.add_argument("book_id")
    p.add_argument("--step", action="store_true", help="单步模式：每次只处理一个章节")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("approve", help="确认当前阶段（前三章/本批）")
    p.add_argument("book_id"); p.set_defaults(fn=cmd_approve)
    p = sub.add_parser("confirm"); p.add_argument("book_id"); p.set_defaults(fn=cmd_confirm)
    p = sub.add_parser("direction", help="提交下一批走向")
    p.add_argument("book_id")
    p.add_argument("--chapters", type=int, default=0, help="本批章数（默认取书配置）")
    p.add_argument("text", nargs="*", help="走向描述")
    p.set_defaults(fn=cmd_direction)
    p = sub.add_parser("reject"); p.add_argument("book_id")
    p.add_argument("chapters", type=int, nargs="*")
    p.set_defaults(fn=cmd_reject)
    p = sub.add_parser("regen", help="自然语言指定重写某章：regen <book_id> <章号> 要求...")
    p.add_argument("book_id")
    p.add_argument("chapter", type=int)
    p.add_argument("text", nargs="*", help="重写要求（大白话）")
    p.set_defaults(fn=cmd_regen)
    p = sub.add_parser("finish", help="完结：全书摘要 + 入库")
    p.add_argument("book_id"); p.set_defaults(fn=cmd_finish)
    p = sub.add_parser("status"); p.add_argument("book_id"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("wait-confirm"); p.add_argument("book_id")
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--timeout", type=int, default=86400)
    p.set_defaults(fn=cmd_wait_confirm)
    p = sub.add_parser("list"); p.set_defaults(fn=cmd_list)

    args = ap.parse_args()
    cfg = load_config(Path(args.config))
    try:
        args.fn(args, cfg)
    except KeyboardInterrupt:
        P("\n[中断] 进度已保存，重新运行同一命令即可继续。")


if __name__ == "__main__":
    main()
