#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 网盘拉新变现层（单文件 / 纯标准库）

原理：夸克/UC/百度等网盘有官方"拉新/转存"联盟（夸克：阿里创作者联盟；
UC：UC拉新计划；百度：网盘分享奖励），别人经你的带佣链接注册/转存，
你拿按人头结算的佣金。本模块只做三件事：
  1. wrap      把发货/引流用的网盘链接换成 config 里登记的带佣链接
  2. use       报告各链接被引用的次数（本地记账，佣金以后台为准）
  3. guide     输出联盟开通指引（未配置时一键看懂怎么接入）

设计约定：
  - 联盟链接没登记的网盘 → 原样透传并提示一次（绝不阻断发货）
  - 只在 config.json 填 referral 节即启用，不填=完全旁路
  - 引用记录落 store_goods/_referral_log.json（防丢、可审计）

用法：
  python referral.py guide                  # 联盟开通指引
  python referral.py wrap --url "https://pan.quark.cn/s/xxxx" [--note G0003]
  python referral.py table                 # 查看已登记链接表与命中情况
  python referral.py use                   # 各链接引用统计

接入点（goods.py 已内置）：
  goods.py link --url ...   → 自动 wrap 后存入发货内容
  goods.py ads              → 引流文案里的网盘链接自动 wrap
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_F = ROOT / "config.json"
LOG_F = ROOT / "store_goods" / "_referral_log.json"

DEFAULT_CONFIG = {
    "referral": {
        "enabled": True,
        # 联盟带佣链接登记表：键=原始分享链接的关键段（支持正则），值=带佣链接
        "links": {
            "pan\\.quark\\.cn/s/8248891a4107": "",
            "pan\\.quark\\.cn/s/e72636ac5c2e": "",
            "pan\\.quark\\.cn/s/3275ba9a28e6": "",
        },
        # 整站兜底：任一夸克链接命中该正则即替换（留空=不用兜底）
        "quark_fallback": "",
        "baidu_fallback": "",
        "note_quark": "",
        "note_baidu": "",
    }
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


def load_cfg() -> dict:
    cfg = json.loads(DEFAULT_CONFIG, ensure_ascii=False) if isinstance(DEFAULT_CONFIG, str) else DEFAULT_CONFIG
    if CONFIG_F.exists():
        user = json.loads(CONFIG_F.read_text(encoding="utf-8"))
        cfg = deep_merge(cfg, user)
    return cfg


def load_log() -> dict:
    if LOG_F.exists():
        return json.loads(LOG_F.read_text(encoding="utf-8"))
    return {"wrapped": {}, "passthrough": {}}


def save_log(d: dict):
    LOG_F.parent.mkdir(parents=True, exist_ok=True)
    LOG_F.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 核心逻辑（供 goods.py 调用）

def wrap(cfg: dict, url: str, note: str = "") -> str:
    """把 url 换成带佣链接；未登记则原样返回。绝不抛错（发货链路安全第一）。"""
    try:
        r = cfg.get("referral") or {}
        if not r.get("enabled", True):
            return url
        links = r.get("links") or {}
        for pat, coded in links.items():
            if coded and re.search(pat, url or ""):
                _log_hit("wrapped", coded, note)
                return coded
        for pat_key in ("quark_fallback", "baidu_fallback"):
            coded = r.get(pat_key) or ""
            if coded and re.search(pat_key.split("_")[0], url or "") and "pan." in (url or ""):
                _log_hit("wrapped", coded, note)
                return coded
        _log_hit("passthrough", url, note)
        return url
    except Exception:
        return url


def _log_hit(kind: str, key: str, note: str):
    try:
        lg = load_log()
        entry = lg[kind].setdefault(key, {"n": 0, "notes": []})
        entry["n"] += 1
        if note and note not in entry["notes"][-3:]:
            entry["notes"].append(note)
        save_log(lg)
    except Exception:
        pass


def wrap_text(cfg: dict, text: str, note: str = "") -> str:
    """把一段文本里出现的所有网盘链接替换为带佣链接（引流文案用）。"""
    def _sub(m):
        return wrap(cfg, m.group(0), note)
    return re.sub(r"https?://pan\.[a-z]+\.cn/s/[A-Za-z0-9]+", _sub, text or "")


# ---------------------------------------------------------------- 命令

def cmd_guide(args, cfg):
    P("""== 网盘拉新联盟开通指引（一次性配置，10分钟）==

【夸克】阿里创作者体系（夸克拉新）
  1. 夸克 App / 网页版 → 我的 → 更多工具 → 拉新分享（或搜索"夸克拉新计划"）
  2. 实名认证 → 创建"拉新链接"：把你要发货用的分享链接提交生成带佣短链
  3. 把生成的带佣链接登记进 config.json：
     "referral": { "links": { "pan\\\\.quark\\\\.cn/s/<你的码>": "https://activity.quark.cn/..." } }
  4. 结算：新用户注册/转存按人头计佣，后台可查（本地 use 命令只记引用次数）

【UC 网盘】UC 拉新计划：夸克同体系，入口在 UC 网盘 App 分享页
【百度网盘】官方"分享有礼"/第三方联盟：结算较慢，建议次优先级

规则提醒：
  - 只用官方联盟入口，不碰第三方"高佣金"代挂（封号+扣量风险）
  - 带佣链接与原链接内容一致，仅多跟踪参数——发货体验不变
  - 佣金以后台结算为准；本模块的 use 统计仅作本地核对

未登记前的行为：wrap 直接透传原链接并落 passthrough 记录，发货不受影响。
""")


def cmd_wrap(args, cfg):
    if not args.url:
        raise SystemExit("需要 --url")
    out = wrap(cfg, args.url, args.note)
    lg = load_log()
    if out == args.url:
        P("[透传] 该链接尚未登记带佣版 → 原样输出（登记后自动替换）")
        P("  提示: python referral.py guide 看开通指引")
    else:
        P("[带佣] 已替换:")
    P(out)


def cmd_table(args, cfg):
    r = cfg.get("referral") or {}
    lg = load_log()
    P("== 带佣链接登记表 ==")
    rows = list((r.get("links") or {}).items())
    rows += [("quark_fallback", r.get("quark_fallback") or ""),
             ("baidu_fallback", r.get("baidu_fallback") or "")]
    for pat, coded in rows:
        state = "✓已配置" if coded else "✗未配置"
        hit = lg["wrapped"].get(coded, {}).get("n", 0) if coded else 0
        P(f"  [{state}] 匹配: {pat:<42} 引用 {hit} 次")
    n_pass = sum(v["n"] for v in lg["passthrough"].values())
    P(f"  透传未包装: {n_pass} 次（这些链接建议去联盟生成带佣版）")
    for k, v in list(lg["passthrough"].items())[:5]:
        P(f"    - {k}  (×{v['n']})")


def cmd_use(args, cfg):
    lg = load_log()
    P("== 带佣链接引用统计（佣金以联盟后台为准）==")
    total = 0
    for k, v in lg["wrapped"].items():
        total += v["n"]
        P(f"  ×{v['n']:<4} {k[:70]}  {('用于 ' + '、'.join(v['notes'][:3])) if v['notes'] else ''}")
    P(f"  合计包装 {total} 次")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · 网盘拉新变现层")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("guide", help="联盟开通指引"); s.set_defaults(fn=cmd_guide)
    s = sub.add_parser("wrap", help="包装一个网盘链接")
    s.add_argument("--url", default=""); s.add_argument("--note", default=""); s.set_defaults(fn=cmd_wrap)
    s = sub.add_parser("table", help="登记表与命中情况"); s.set_defaults(fn=cmd_table)
    s = sub.add_parser("use", help="引用统计"); s.set_defaults(fn=cmd_use)
    args = ap.parse_args()
    cfg = load_cfg()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
