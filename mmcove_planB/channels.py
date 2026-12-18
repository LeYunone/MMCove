#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 小说多渠道分发线（单文件 / 纯标准库）

一个成品稿只投一个渠道 = 把钱留在桌上。本模块把小说线产出的稿子
按平台规则深度适配成不同版本，附投稿清单与申报提醒：

  fanqie    番茄小说（非独家）   广告分成，按阅读时长
  zhihu     知乎盐选短篇         会员分成+签约稿费（短篇闭环重构）
  baijiahao 百家号动态           广告分成（拆书式短文）
  gzh       公众号               流量主+付费阅读（500粉门槛提醒）

用法：
  python channels.py plan  --file 稿子.txt            # 渠道适配评估+分发计划
  python channels.py adapt --file 稿子.txt --to zhihu # 适配产出+投稿清单
  python channels.py ls                              # 已分发稿件一览

合规红线（写进每份产出的清单里）：
  - AI 辅助创作按各平台当期协议申报；番茄优先走非独家通道
  - 同一稿子投不同平台须实质性改写（本模块的重构深度就是为此）
  - 知乎盐选部分赛道有独家条款，投稿前核对当期征稿启事

产物：store_channels/<fid>/plan.json、<渠道>/<书名>.txt、投稿清单.md
"""

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_F = ROOT / "config.json"
SKILL_DIR = ROOT / "skills" / "channels"
STORE = ROOT / "store_channels"
GENRELIB = ROOT / "skills" / "promptlib" / "genres.json"

CHANNELS = {
    "fanqie": "01_fanqie.md",
    "zhihu": "02_zhihu.md",
    "baijiahao": "03_baijiahao.md",
    "gzh": "04_gzh.md",
}
MAX_CHARS = 60000          # 单次改写输入上限，超出取前 N 字并警告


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


def load_config() -> dict:
    cfg = {"llm": {"provider": "", "base_url": "", "api_key": "", "model": "",
                   "temperature": 0.8, "max_tokens": 16384, "thinking": False,
                   "timeout": 600}}
    if CONFIG_F.exists():
        cfg = deep_merge(cfg, json.loads(CONFIG_F.read_text(encoding="utf-8")))
    return cfg


def skill(name: str, **kw) -> str:
    f = SKILL_DIR / name
    if not f.exists():
        raise SystemExit(f"[错误] SKILL 缺失：{name}")
    tpl = f.read_text(encoding="utf-8")
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


def extract_json(text: str):
    text = re.sub(r"```(?:json)?", "", text).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("输出中未找到 JSON")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1], strict=False)
    raise ValueError("JSON 未闭合")


class LLM:
    """与 goods.py / novel.py 同款客户端：provider 空 = mock 干跑。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg["llm"]
        raw = self.cfg.get("api_key") or ""
        self.keys = [k.strip() for k in raw.split(",") if k.strip()]
        self._ki = 0
        self.mock = self.cfg.get("provider", "") in ("", "mock") or not self.keys
        if self.mock:
            P("[提示] mock 干跑模式。config.json llm.api_key 配好后为正式模式。")

    def chat(self, prompt: str) -> str:
        if self.mock:
            return self._mock(prompt)
        last_err = None
        for attempt in range(1, 6):
            try:
                if self.cfg.get("provider") == "anthropic":
                    return self._call_anthropic(prompt)
                return self._call_openai(prompt)
            except (urllib.error.URLError, urllib.error.HTTPError, KeyError,
                    IndexError, TimeoutError, OSError, ValueError) as e:
                last_err = e
                code = getattr(e, "code", None)
                if code == 429 and len(self.keys) > 1:
                    self._ki += 1
                    P(f"  [LLM] 限流，切换 key#{self._ki % len(self.keys) + 1}")
                    continue
                P(f"  [LLM] 第 {attempt} 次失败：{e}，重试...")
                time.sleep(3 * attempt)
        raise RuntimeError(f"LLM 连续失败：{last_err}")

    def _call_openai(self, prompt):
        body = json.dumps({"model": self.cfg["model"],
                           "messages": [{"role": "user", "content": prompt}],
                           "temperature": self.cfg.get("temperature", 0.8)}).encode()
        req = urllib.request.Request(self.cfg["base_url"].rstrip("/") + "/chat/completions",
                                     data=body, headers={
                                         "Content-Type": "application/json",
                                         "Authorization": "Bearer " + self.keys[self._ki % len(self.keys)]})
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as r:
            return json.loads(r.read().decode())["choices"][0]["message"]["content"]

    def _call_anthropic(self, prompt):
        payload = {"model": self.cfg["model"],
                   "max_tokens": int(self.cfg.get("max_tokens", 16384)),
                   "temperature": self.cfg.get("temperature", 0.8),
                   "messages": [{"role": "user", "content": prompt}]}
        if not self.cfg.get("thinking", False):
            payload["thinking"] = {"type": "disabled"}
        req = urllib.request.Request(self.cfg["base_url"].rstrip("/") + "/v1/messages",
                                     data=json.dumps(payload).encode(), headers={
                                         "Content-Type": "application/json",
                                         "x-api-key": self.keys[self._ki % len(self.keys)],
                                         "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as r:
            data = json.loads(r.read().decode())
        return "".join(b.get("text", "") for b in data.get("content", [])
                       if b.get("type") == "text")

    def _mock(self, prompt):
        if "渠道分发计划" in prompt:
            return json.dumps({"title": "mock书名", "genre_guess": "脑洞文",
                               "fanqie": {"fit": 4, "why": "mock理由", "rewrite_depth": "中度改写：前置打脸"},
                               "zhihu": {"fit": 5, "why": "mock理由", "rewrite_depth": "重构：压缩成1.2万字短篇"},
                               "baijiahao": {"fit": 3, "why": "mock理由", "rewrite_depth": "拆解：3篇动态"},
                               "gzh": {"fit": 3, "why": "mock理由", "rewrite_depth": "轻改：加小标题"},
                               "risks": ["mock风险：番茄需申报AI辅助"]}, ensure_ascii=False)
        return "【mock改写稿】\n\nmock模式下的渠道适配输出。正文为占位内容，用于干跑链路验证。"


# ---------------------------------------------------------------- 稿件管理

def fid_of(path: Path) -> str:
    h = hashlib.md5(str(path.resolve()).encode()).hexdigest()[:10]
    return f"C{h}"


def work_dir(fid: str) -> Path:
    d = STORE / fid
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_manuscript(path: str) -> tuple:
    f = Path(path)
    if not f.exists():
        raise SystemExit(f"[错误] 稿件不存在：{path}")
    text = f.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_CHARS:
        P(f"[警告] 稿件 {len(text)} 字超过单次改写上限 {MAX_CHARS}，"
          f"本次取前 {MAX_CHARS} 字（长篇请分卷分批）")
        text = text[:MAX_CHARS]
    title = f.stem
    return title, text


def genrelib_hint(genre_id: str = "") -> str:
    if not GENRELIB.exists():
        return ""
    lib = json.loads(GENRELIB.read_text(encoding="utf-8"))
    plat = json.dumps(lib.get("platforms", {}), ensure_ascii=False)
    if genre_id:
        g = next((x for x in lib["genres"] if x["id"] == genre_id), None)
        if g:
            return f"流派骨架参考：{json.dumps(g, ensure_ascii=False)}\n平台规则：{plat}"
    return f"平台规则：{plat}"


# ---------------------------------------------------------------- 命令

def cmd_plan(args, cfg):
    llm = LLM(cfg)
    title, text = load_manuscript(args.file)
    fid = fid_of(Path(args.file))
    P(f"[{fid}]《{title}》{len(text)} 字 → 渠道分发评估…")
    sample = text[:12000]
    prompt = skill("05_plan.md", title=title, sample=sample,
                   genrelib=genrelib_hint(args.genre))
    for rnd in range(1, 4):
        try:
            plan = extract_json(llm.chat(prompt))
            break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）→ 重试")
            plan = None
    if not plan:
        raise SystemExit("连续 3 次未产出合法计划")
    d = work_dir(fid)
    plan.update({"fid": fid, "source_file": str(Path(args.file)),
                 "title": plan.get("title") or title,
                 "planned_at": time.strftime("%F %T")})
    (d / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    P(f"  ✓ 分发计划 → {d/'plan.json'}")
    for ch in ("fanqie", "zhihu", "baijiahao", "gzh"):
        c = plan.get(ch) or {}
        if c.get("fit", 0) >= 3:
            P(f"  [{ch:<10}] 适配 {c.get('fit')}/5 · {c.get('rewrite_depth', '')}")
    for r in plan.get("risks", []):
        P(f"  [合规] {r}")


def cmd_adapt(args, cfg):
    if args.to not in CHANNELS:
        raise SystemExit(f"未知渠道 {args.to}（可选：{', '.join(CHANNELS)}）")
    llm = LLM(cfg)
    title, text = load_manuscript(args.file)
    fid = fid_of(Path(args.file))
    d = work_dir(fid)
    P(f"[{fid}]《{title}》{len(text)} 字 → 适配 {args.to} …")
    prompt = skill(CHANNELS[args.to], title=title, text=text,
                   genrelib=genrelib_hint(args.genre))
    out = llm.chat(prompt)
    # 解析产出头（约定：正文前允许一个 JSON 头行块，也可纯正文）
    meta = {}
    m = re.match(r"\s*```json\s*(\{.*?\})\s*```\s*", out, re.S)
    if m:
        try:
            meta = json.loads(m.group(1))
            out = out[m.end():]
        except Exception:
            pass
    outdir = d / args.to
    outdir.mkdir(parents=True, exist_ok=True)
    out_title = (meta.get("title") or f"{title}_{args.to}").replace("/", "_")
    dest = outdir / (re.sub(r'[\\/:*?"<>|]', "_", out_title)[:60] + ".txt")
    dest.write_text(out, encoding="utf-8")
    # 投稿清单每次全量重建（幂等，不重复追加）
    chk = work_dir(fid) / "投稿清单.md"
    sections = [f"# 《{title}》多渠道投稿清单（{time.strftime('%F')}）\n"]
    for ch in CHANNELS:
        cdir = work_dir(fid) / ch
        if not cdir.exists():
            continue
        for f in sorted(cdir.glob("*.txt")):
            body = f.read_text(encoding="utf-8", errors="replace")
            sections.append(f"## {ch} · {f.stem}\n"
                            f"- 产出：{f}\n- 字数：{len(body)}\n"
                            f"- 投稿入口：{_entry_of(ch)}\n"
                            f"- 申报提醒：{_policy_of(ch)}\n")
    chk.write_text("\n".join(sections), encoding="utf-8")
    P(f"  ✓ {len(out)} 字 → {dest}")
    P(f"  ✓ 投稿清单已更新 → {chk}")
    P(f"  [提醒] {_policy_of(args.to)}")


def _entry_of(ch: str) -> str:
    return {"fanqie": "番茄小说 App/网文平台创作者中心（选非独家）",
            "zhihu": "知乎 → 盐选专栏 → 短篇投稿（核对当期征稿启事）",
            "baijiahao": "百家号 App/网页版 → 发布动态",
            "gzh": "公众号平台 → 图文发表（500 粉后开流量主）"}[ch]


def _policy_of(ch: str) -> str:
    return {"fanqie": "番茄对 AI 辅助创作有申报政策，按创作者协议申报；优先非独家通道",
            "zhihu": "盐选部分赛道签独家，投稿前核对条款，勿与已独家稿混投",
            "baijiahao": "按平台规范做原创声明，勿一稿多发同文（本模块已做实质性改写）",
            "gzh": "声明原创须为本人创作内容；AI 辅助按平台规范处理"}[ch]


def cmd_ls(args, cfg):
    if not STORE.exists():
        P("暂无分发记录。先跑: python channels.py plan --file 稿子.txt")
        return
    for d in sorted(STORE.iterdir()):
        if not d.is_dir():
            continue
        pj = d / "plan.json"
        plan = json.loads(pj.read_text(encoding="utf-8")) if pj.exists() else {}
        done = [x.name for x in d.iterdir() if x.is_dir()]
        P(f"{d.name:<12}《{plan.get('title', '?')}》 已适配: {', '.join(done) or '—'}")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · 小说多渠道分发线")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("plan", help="渠道适配评估+分发计划")
    s.add_argument("--file", required=True, help="小说稿 txt 路径")
    s.add_argument("--genre", default="", help="流派 id（promptlib，可空）")
    s.set_defaults(fn=cmd_plan)
    s = sub.add_parser("adapt", help="适配指定渠道（深度改写+投稿清单）")
    s.add_argument("--file", required=True)
    s.add_argument("--to", required=True, choices=list(CHANNELS))
    s.add_argument("--genre", default="")
    s.set_defaults(fn=cmd_adapt)
    s = sub.add_parser("ls", help="分发记录一览")
    s.set_defaults(fn=cmd_ls)
    args = ap.parse_args()
    cfg = load_config()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
