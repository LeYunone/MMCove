#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 虚拟货物流水线
单文件 / 纯 Python 标准库 / 无外部依赖。与 novel.py / media.py 同底座。

链路：货源归集 → 合规分诊(vet) → 商品化(productize) → 人工审核 → 上架(list)
      → 自动发货(fulfill) → 引流(ads) ；台账(ledger) 全程记账。

货源通道：
  selfgen   AI 自产（趣味测试题 M1；自编模拟卷 M2）        ← 无风险主力
  purchase  咸鱼采购登记（人工下单，流水线记账+归档）        ← 转售责任自负
  fetch     白名单抓取（官方公开/CC/免费开源游戏，M2）      ← 仅白名单来源

用法示例：
  python goods.py selfgen quiz --topic "MBTI式人格测试" --n 3
  python goods.py purchase --title "xx资料包" --cost 1.0 --ref "咸鱼订单号"
  python goods.py vet -a                  # 全部待分诊货物过结构校验
  python goods.py productize G0001        # 生成三平台商品包+定价
  python goods.py approve G0001           # 人工审核通过 → reviewed
  python goods.py ls                      # 货物列表/状态
  python goods.py ledger                  # 钱包/采购/销售台账
"""

import argparse
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
SKILL_DIR = ROOT / "skills" / "goods"
STORE = ROOT / "store_goods"
LEDGER_F = STORE / "_ledger.json"
CONFIG_F = ROOT / "config.json"

DEFAULT_CONFIG = {
    "llm": {
        "provider": "",            # 留空/mock=干跑；openai=兼容接口；anthropic=Claude Messages 兼容
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "temperature": 0.8,
        "max_tokens": 16384,
        "thinking": False,
        "timeout": 600,
    },
    "goods": {
        "quiz_questions": 8,       # 每套测试默认题数
        "quiz_tiers": 4,           # 结果档位数
        "vet_strict": False,       # true = 采购货无授权凭证时硬拦截（blocked）
        "pricing": {"lead": 1.0, "profit": 9.9, "bundle": 19.9},
        "budget_monthly": 0,       # 采购钱包月度预算（0=不限）
        "xianyu": {"cat_id": "", "cat_name": ""},   # 首次实发后从成功 payload 回填
    },
}

STATES = ["sourced", "vetted", "blocked", "productized", "reviewed", "rejected",
          "listed", "selling"]


_LOGF = None          # 机器人模式下的日志文件句柄（P 双写）


def P(msg=""):
    print(msg, flush=True)
    if _LOGF:
        try:
            _LOGF.write(str(msg) + "\n")
            _LOGF.flush()
        except Exception:
            pass


def deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_F.exists():
        cfg = deep_merge(cfg, json.loads(CONFIG_F.read_text(encoding="utf-8")))
    return cfg


def skill(name: str, repo_id: str = "", override: str = "", **kw) -> str:
    """SKILL 解析优先级：工程 override（meta.skills 指定文件名）→ 仓库副本 → 全局。
    override 传别名（gen/productize/ad）时按环节映射默认文件。"""
    ALIAS = {"gen": "01_quiz.md", "productize": "02_productize.md", "ad": "03_ad_copy.md"}
    fname = override if (override and override.endswith(".md")) else ALIAS.get(override, name)
    for base in [STORE / repo_id / "skills" if repo_id else None, SKILL_DIR]:
        if not base:
            continue
        f = base / fname
        if f.exists():
            return _fill(f.read_text(encoding="utf-8"), kw)
    raise SystemExit(f"[错误] SKILL 文件缺失：{fname}")


def _fill(tpl: str, kw: dict) -> str:
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


def extract_json(text: str):
    """从 LLM 输出中提取第一个平衡的 JSON 对象。"""
    text = re.sub(r"```(?:json)?", "", text).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("输出中未找到 JSON")
    depth = 0
    in_str = False
    esc = False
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


# ---------------------------------------------------------------- 货物库（仓库/工程模型，与 media 线同构）

REPOS_DEF = {"channel": "selfgen", "price": 1.0}

# 货物类型注册表：每类的表单字段（key, 中文名, 提示, 是否必填）
G_TYPES = {
    "quiz": {"label": "✨ AI 趣味测试题", "channel": "selfgen", "fields": [
        ("topic", "测试类型/主题", "如：MBTI式人格测试 / 打工性价比测试", True),
        ("audience", "目标人群", "如：职场人 / 大学生（可空）", False),
        ("angle", "差异化角度", "如：反差感 / 情绪向（可空）", False),
    ]},
    "exam": {"label": "🎓 考研考公资料", "channel": "purchase", "fields": [
        ("subject", "科目", "如：考研数学一 / 行测判断推理", True),
        ("year", "年份", "如：2027（可空）", False),
        ("content", "包含内容", "如：自编模拟卷10套+解析", True),
        ("source", "来源渠道", "如：咸鱼店铺名 / 官方公开网站", True),
        ("cost", "采购价（元）", "如：1.0", False),
        ("license", "授权说明", "可转售凭证 / 无凭证（风险自担）", True),
    ]},
    "game": {"label": "🎮 游戏链接/SDK", "channel": "free", "fields": [
        ("game", "游戏/SDK 名称", "", True),
        ("platform", "平台", "PC / 安卓 / iOS / Web", True),
        ("dl_url", "下载/SDK 链接", "仅限免费开源或官方免费资源", True),
        ("auth", "授权说明", "开源协议 / 官方免费声明", True),
    ]},
    "template": {"label": "📋 模板/工具包", "channel": "selfgen", "fields": [
        ("name", "模板名称", "如：考研作息计划表 / 简历模板", True),
        ("format", "交付格式", "xlsx / pdf / docx", True),
        ("content", "内容说明", "", False),
    ]},
    "promptpack": {"label": "🧠 网文流派提示词包（自有知识产品）", "channel": "selfgen", "fields": [
        ("genres", "流派选择", "逗号分隔流派id（见 skills/promptlib/genres.json；空=默认12热门）", True),
        ("name", "产品名", "如：网文12流派起稿指令包", True),
        ("target", "目标买家", "如：想写小说副业的新手（可空）", False),
    ]},
}
DEFAULT_REPOS = [("r_quiz", "自产测试题", "selfgen"),
                 ("r_purchase", "采购转售", "purchase")]


def repos_path() -> Path:
    return STORE / "repos.json"


def load_repos() -> list:
    f = repos_path()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_repos(l: list):
    STORE.mkdir(parents=True, exist_ok=True)
    repos_path().write_text(json.dumps(l, ensure_ascii=False, indent=2),
                            encoding="utf-8")


def repo_dir(repo_id: str) -> Path:
    if any(x in repo_id for x in ("..", "/", "\\")) or not repo_id:
        raise SystemExit("[错误] 非法仓库ID")
    d = STORE / repo_id
    (d / "works").mkdir(parents=True, exist_ok=True)
    return d


def _index_path() -> Path:
    return STORE / "index.json"


def load_index() -> list:
    f = _index_path()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_index(idx: list):
    _index_path().write_text(json.dumps(idx, ensure_ascii=False, indent=2),
                             encoding="utf-8")


def _quiz_title_of(gid_dir: Path) -> str:
    f = gid_dir / "source" / "quiz.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8")).get("title", "")
        except json.JSONDecodeError:
            return ""
    f = gid_dir / "source" / "pack.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8")).get("title", "")
        except json.JSONDecodeError:
            return ""
    return ""


def refresh_index_entry(gid_dir: Path):
    try:
        meta = load_meta(gid_dir.name)
    except (OSError, json.JSONDecodeError):
        return
    idx = load_index()
    rec = {"id": meta["id"], "repo_id": meta.get("repo_id", ""),
           "type": meta.get("type", ""), "topic": meta.get("topic", ""),
           "title": _quiz_title_of(gid_dir) or meta.get("topic", ""),
           "state": meta.get("state", ""), "created_at": meta.get("created", "")}
    for i, x in enumerate(idx):
        if x.get("id") == meta["id"]:
            idx[i] = rec
            break
    else:
        idx.append(rec)
    save_index(idx)


def init_skills():
    SKILL_DIR.mkdir(parents=True, exist_ok=True)


def snapshot_skills(repo_id: str):
    """建仓库时静态化全局 SKILL 副本（与小说建书/搬运建仓一致）"""
    src = SKILL_DIR
    dst = STORE / repo_id / "skills"
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.glob("*.md"):
        t = dst / f.name
        if not t.exists():
            t.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")


def ensure_repo(repo_id: str, title: str = "", channel: str = "selfgen") -> dict:
    for r in load_repos():
        if r["repo_id"] == repo_id:
            return r
    cfg = json.loads(json.dumps(REPOS_DEF))
    cfg.update({"repo_id": repo_id, "title": title or repo_id,
                "channel": channel, "created_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    l = load_repos()
    l.append(cfg)
    save_repos(l)
    repo_dir(repo_id)
    snapshot_skills(repo_id)
    return cfg


def ensure_default_repos():
    for rid, title, ch in DEFAULT_REPOS:
        if not any(r["repo_id"] == rid for r in load_repos()):
            ensure_repo(rid, title, ch)


_MIGRATED = [False]


def migrate_flat():
    """老结构（store_goods/G00xx/）迁入 r_quiz/works/"""
    if not STORE.exists():
        return
    legacy = [d for d in STORE.iterdir()
              if d.is_dir() and d.name.startswith("G") and (d / "meta.json").exists()]
    if not legacy:
        return
    ensure_repo("r_quiz", "自产测试题", "selfgen")
    wd = STORE / "r_quiz" / "works"
    wd.mkdir(parents=True, exist_ok=True)
    for d in legacy:
        dest = wd / d.name
        if not dest.exists():
            shutil.move(str(d), str(dest))
        meta_f = dest / "meta.json"
        if meta_f.exists():
            m = json.loads(meta_f.read_text(encoding="utf-8"))
            m["repo_id"] = "r_quiz"
            meta_f.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        refresh_index_entry(dest)
    save_repos(load_repos())
    P(f"[迁移] {len(legacy)} 条老工程已并入 r_quiz")


def ensure_migrated():
    if not _MIGRATED[0]:
        _MIGRATED[0] = True
        try:
            ensure_default_repos()
            migrate_flat()
        except Exception as e:  # noqa: BLE001
            P(f"[迁移] 跳过（{e}）")


def work_dir(gid: str) -> Path:
    for i in load_index():
        if i.get("id") == gid and i.get("repo_id"):
            d = STORE / i["repo_id"] / "works" / gid
            if (d / "meta.json").exists():
                return d
            break
    for r in load_repos():
        d = STORE / r["repo_id"] / "works" / gid
        if (d / "meta.json").exists():
            return d
    d = STORE / gid   # 老结构兜底
    if (d / "meta.json").exists():
        return d
    raise SystemExit(f"[错误] 工程不存在：{gid}")


def goods_dir(gid: str) -> Path:
    ensure_migrated()
    return work_dir(gid)


def new_gid() -> str:
    STORE.mkdir(parents=True, exist_ok=True)
    n = 0
    for i in load_index():
        try:
            n = max(n, int(i["id"][1:]))
        except (ValueError, KeyError, TypeError):
            pass
    for d in STORE.glob("G*"):
        try:
            n = max(n, int(d.name[1:]))
        except ValueError:
            pass
    for d in STORE.glob("*/works/G*"):
        try:
            n = max(n, int(d.name[1:]))
        except ValueError:
            pass
    return f"G{n + 1:04d}"


def load_meta(gid: str) -> dict:
    f = goods_dir(gid) / "meta.json"
    return json.loads(f.read_text(encoding="utf-8"))


def save_meta(gid: str, meta: dict):
    if meta.get("repo_id"):   # 新工程/已知仓库：直接落位，不依赖索引
        f = STORE / meta["repo_id"] / "works" / gid / "meta.json"
    else:
        f = goods_dir(gid) / "meta.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    refresh_index_entry(f.parent)


def set_state(gid: str, state: str):
    assert state in STATES, state
    meta = load_meta(gid)
    meta["state"] = state
    meta.setdefault("history", []).append({"t": time.strftime("%F %T"), "state": state})
    save_meta(gid, meta)
    P(f"  [{gid}] 状态 → {state}")


def all_gids(state: str = None, repo_id: str = None) -> list:
    ensure_migrated()
    idx = load_index()
    if not idx:   # 老结构兜底
        if not STORE.exists():
            return []
        return [d.name for d in sorted(STORE.glob("G*"))
                if (d / "meta.json").exists()
                and (not state or load_meta(d.name).get("state") == state)]
    out = []
    for i in sorted(idx, key=lambda x: x.get("created_at", "")):
        if state and i.get("state") != state:
            continue
        if repo_id and i.get("repo_id", "") != repo_id:
            continue
        out.append(i["id"])
    return out


# ---------------------------------------------------------------- 台账

def load_ledger() -> dict:
    if LEDGER_F.exists():
        return json.loads(LEDGER_F.read_text(encoding="utf-8"))
    return {"purchases": [], "sales": []}


def save_ledger(lg: dict):
    LEDGER_F.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_F.write_text(json.dumps(lg, ensure_ascii=False, indent=2), encoding="utf-8")


def ledger_spend(cost: float, title: str, ref: str, license_note: str):
    cfg = load_config()
    lg = load_ledger()
    lg["purchases"].append({
        "t": time.strftime("%F %T"), "title": title, "cost": cost,
        "ref": ref, "license": license_note,
    })
    save_ledger(lg)
    budget = float(cfg["goods"].get("budget_monthly") or 0)
    if budget > 0:
        spent = sum(p["cost"] for p in lg["purchases"]
                    if p["t"].startswith(time.strftime("%Y-%m")))
        P(f"  [钱包] 本月采购累计 {spent:.2f}/{budget:.2f} 元"
          + ("（已超预算，注意收敛）" if spent > budget else ""))


# ---------------------------------------------------------------- LLM 客户端（同 novel.py）

class LLM:
    def __init__(self, cfg: dict):
        self.cfg = cfg["llm"]
        raw = self.cfg.get("api_key") or ""
        self.keys = [k.strip() for k in raw.split(",") if k.strip()]
        self._ki = 0
        self.mock = self.cfg.get("provider", "") in ("", "mock") or not self.keys
        if self.mock:
            P("[提示] mock 干跑模式（不出真实内容）。config.json llm.api_key 填好后为正式模式。")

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

    def _call_openai(self, prompt: str) -> str:
        body = json.dumps({
            "model": self.cfg["model"],
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.cfg.get("temperature", 0.8),
        }).encode("utf-8")
        url = self.cfg["base_url"].rstrip("/") + "/chat/completions"
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self.keys[self._ki % len(self.keys)]})
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as r:
            return json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]

    def _call_anthropic(self, prompt: str) -> str:
        payload = {
            "model": self.cfg["model"],
            "max_tokens": int(self.cfg.get("max_tokens", 16384)),
            "temperature": self.cfg.get("temperature", 0.8),
            "messages": [{"role": "user", "content": prompt}],
        }
        if not self.cfg.get("thinking", False):
            payload["thinking"] = {"type": "disabled"}
        body = json.dumps(payload).encode("utf-8")
        url = self.cfg["base_url"].rstrip("/") + "/v1/messages"
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json",
            "x-api-key": self.keys[self._ki % len(self.keys)],
            "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as r:
            data = json.loads(r.read().decode("utf-8"))
        return "".join(b.get("text", "") for b in data.get("content", [])
                       if b.get("type") == "text")

    def _mock(self, prompt: str) -> str:
        if "网文流派创作提示词包" in prompt:
            return json.dumps({
                "title": "mock流派指令包", "intro": "mock 提示词包简介。",
                "howto": "mock 使用说明。",
                "sections": [{"genre": f"流派{i}",
                              "prompt_md": "【角色设定】mock。" * 40}
                             for i in range(1, 4)],
            }, ensure_ascii=False)
        if "提示词包" in prompt and "引流笔记" in prompt:
            return json.dumps({"title": "mock笔记标题", "body": "mock 正文。",
                               "tags": ["写作", "网文"]}, ensure_ascii=False)
        if "多链接铺货变体" in prompt:
            return json.dumps({"variants": [
                {"idx": i, "angle": f"角度{i}", "title": f"mock变体标题{i}",
                 "desc": "mock描述", "tags": ["mock"], "price": 9.9}
                for i in range(1, 4)]}, ensure_ascii=False)
        if "趣味测试题自产" in prompt:
            return json.dumps({
                "title": "mock人格浓度测试",
                "intro": "这是 mock 模式生成的测试。",
                "questions": [{"q": f"场景题 {i}",
                               "options": [{"k": k, "t": f"选项{k}",
                                            "w": {"T1": 1, "T2": 1, "T3": 1, "T4": 1}}
                                           for k in "ABCD"]}
                              for i in range(4)],
                "tiers": [{"id": f"T{i}", "name": f"档位{i}",
                           "copy": "mock 结果文案。", "advice": "mock 建议。"}
                          for i in range(1, 5)],
            }, ensure_ascii=False)
        if "商品化" in prompt:
            return json.dumps({
                "xianyu": {"title": "mock闲鱼标题", "desc": "mock描述", "tags": ["mock"]},
                "taobao": {"title": "mock淘宝标题", "desc": "mock描述"},
                "xhs_shop": {"title": "mock小红书标题", "desc": "mock描述"},
                "pricing": [{"sku": "引流款", "price": 1.0, "contains": "mock"},
                            {"sku": "利润款", "price": 9.9, "contains": "mock"}],
                "cover_prompt": "mock 封面提示词",
            }, ensure_ascii=False)
        return "mock"


# ---------------------------------------------------------------- 通道①：AI 自产

GENRELIB_F = SKILL_DIR.parent / "promptlib" / "genres.json"
DEFAULT_GENRES = ["chuang", "dushi", "xitong", "guize", "xuanyi", "nvpinüe",
                  "tianchong", "guyan", "zhongtian", "moshi", "naodong", "zhuiqi"]


def load_genrelib() -> dict:
    if GENRELIB_F.exists():
        return json.loads(GENRELIB_F.read_text(encoding="utf-8"))
    return {"genres": [], "methods": [], "platforms": {}}


def pick_genres(spec: str) -> list:
    lib = load_genrelib()
    byid = {g["id"]: g for g in lib.get("genres", [])}
    ids = [x.strip() for x in spec.split(",") if x.strip()] if spec else DEFAULT_GENRES
    out = []
    for i in ids:
        if i in byid:
            out.append(byid[i])
        else:
            # 容错：按名称模糊匹配
            for g in lib.get("genres", []):
                if i in g["name"]:
                    out.append(g)
                    break
    return out or [byid[i] for i in DEFAULT_GENRES if i in byid]


def cmd_selfgen_promptpack(args, cfg, topic: str, gid: str = "", repo: str = "") -> dict:
    """生成网文流派提示词包（自有知识产品线）。返回 pack dict 或抛错。"""
    llm = LLM(cfg)
    genres = pick_genres(topic if topic and ("," in topic or topic in
                     {g["id"] for g in load_genrelib().get("genres", [])}) else "")
    if not genres:
        raise SystemExit("[promptpack] 流派骨架库为空，先补 skills/promptlib/genres.json")
    skeletons = json.dumps([{k: g[k] for k in ("id", "name", "core", "structure",
                                               "hooks", "taboo")}
                            for g in genres], ensure_ascii=False)
    prompt = skill("05_promptpack.md", skeletons=skeletons, n=len(genres))
    for rnd in range(1, 4):
        try:
            pack = extract_json(llm.chat(prompt))
            errs = validate_pack(pack, len(genres))
            if not errs:
                return pack
            P(f"  结构未过（第 {rnd} 次）：{'；'.join(errs[:2])} → 重试")
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）→ 重试")
    raise RuntimeError("promptpack 连续 3 次未过校验")


def validate_pack(d: dict, n_expected: int) -> list:
    errs = []
    if not d.get("title"):
        errs.append("缺 title")
    if not d.get("intro"):
        errs.append("缺 intro")
    secs = d.get("sections") or []
    if len(secs) < max(3, n_expected - 2):
        errs.append(f"章节数 {len(secs)} 不足")
    for s in secs:
        if not s.get("genre"):
            errs.append("章节缺流派名")
        if len(s.get("prompt_md") or "") < 300:
            errs.append(f"[{s.get('genre','?')}] 提示词过短")
            break
    return errs


def cmd_selfgen(args, cfg):
    llm = LLM(cfg)
    g = cfg["goods"]
    if args.type == "promptpack":
        ensure_migrated()
        rid = args.repo or "r_quiz"
        topic = args.topic
        for i in range(args.n):
            gid = new_gid()
            gd = repo_dir(rid) / "works" / gid
            (gd / "source").mkdir(parents=True, exist_ok=True)
            P(f"[{i + 1}/{args.n}] 生成 {gid} · 流派提示词包")
            try:
                pack = cmd_selfgen_promptpack(args, cfg, topic)
            except RuntimeError as e:
                P(f"  ✗ {gid} {e}，跳过")
                shutil.rmtree(gd, ignore_errors=True)
                continue
            (gd / "source" / "pack.json").write_text(
                json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
            save_meta(gid, {
                "id": gid, "repo_id": rid, "type": "promptpack",
                "topic": pack["title"],
                "state": "sourced",
                "source": {"channel": "selfgen", "ref": "", "license": "自有版权（AI 自产提示词文档）"},
                "created": time.strftime("%F %T"), "package": {}, "listings": {},
            })
            set_state(gid, "sourced")
            P(f"  ✓ {gid}《{pack['title']}》{len(pack['sections'])} 流派指令")
        return
    if args.type != "quiz":
        P(f"通道未开放：{args.type}（自编模拟卷属 M2，架构已预留）")
        return
    if args.gid:   # 为已有工程生成内容（自产工程模式）
        meta = load_meta(args.gid)
        rid = meta.get("repo_id") or "r_quiz"
        topic = (meta.get("fields") or {}).get("topic") or meta.get("topic") or "趣味测试"
        n_q = args.q or g["quiz_questions"]
        n_t = args.tiers or g["quiz_tiers"]
        P(f"[{args.gid}] AI 自产内容：《{topic}》{n_q}题/{n_t}档")
        prompt = skill("01_quiz.md", repo_id=rid, override="gen",
                       topic=topic, n_q=n_q, n_tiers=n_t)
        for rnd in range(1, 4):
            try:
                data = extract_json(llm.chat(prompt))
                errs = validate_quiz(data, n_q, n_t)
                if not errs:
                    (goods_dir(args.gid) / "source").mkdir(parents=True, exist_ok=True)
                    (goods_dir(args.gid) / "source" / "quiz.json").write_text(
                        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    meta["topic"] = meta["topic"] or data["title"]
                    save_meta(args.gid, meta)
                    P(f"  ✓ {args.gid} 生成完成：《{data['title']}》")
                    return
                P(f"  结构未过（第 {rnd} 次）：{'；'.join(errs[:2])} → 重试")
            except (ValueError, json.JSONDecodeError) as e:
                P(f"  解析失败（第 {rnd} 次）→ 重试")
        raise SystemExit(f"[{args.gid}] 连续 3 次生成未过校验，可重试或换 SKILL")
    ensure_migrated()
    rid = args.repo or "r_quiz"
    ensure_repo(rid, dict((r[0], (r[1], r[2])) for r in DEFAULT_REPOS).get(rid, (rid, "selfgen"))[0],
                dict((r[0], r[2]) for r in DEFAULT_REPOS).get(rid, "selfgen"))
    works_root = repo_dir(rid) / "works"
    for i in range(args.n):
        gid = new_gid()
        gd = works_root / gid
        (gd / "source").mkdir(parents=True, exist_ok=True)
        P(f"[{i + 1}/{args.n}] 生成 {gid} · {args.topic}")
        prompt = skill("01_quiz.md", repo_id=rid, override="gen", topic=args.topic,
                       n_q=args.q or g["quiz_questions"],
                       n_tiers=args.tiers or g["quiz_tiers"])
        ok = False
        for rnd in range(1, 4):   # 结构不过自动重试 ≤2 次
            try:
                data = extract_json(llm.chat(prompt))
                errs = validate_quiz(data, args.q or g["quiz_questions"],
                                     args.tiers or g["quiz_tiers"])
                if not errs:
                    ok = True
                    break
                P(f"  结构校验未过（第 {rnd} 次）：{'；'.join(errs[:3])} → 重试")
            except (ValueError, json.JSONDecodeError) as e:
                P(f"  JSON 解析失败（第 {rnd} 次）：{e} → 重试")
        if not ok:
            P(f"  ✗ {gid} 连续 3 次未过校验，跳过（已删除半成品）")
            shutil.rmtree(gd, ignore_errors=True)
            continue
        (gd / "source" / "quiz.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        save_meta(gid, {
            "id": gid, "repo_id": rid, "type": "quiz", "topic": args.topic,
            "state": "sourced",
            "source": {"channel": "selfgen", "ref": "", "license": "自有版权"},
            "created": time.strftime("%F %T"),
            "package": {}, "listings": {},
        })
        set_state(gid, "sourced")
        P(f"  ✓ {gid}《{data['title']}》{len(data['questions'])}题/{len(data['tiers'])}档")


def validate_quiz(d: dict, n_q: int, n_t: int) -> list:
    errs = []
    if not d.get("title"):
        errs.append("缺 title")
    qs = d.get("questions") or []
    if len(qs) != n_q:
        errs.append(f"题数 {len(qs)}≠{n_q}")
    tier_ids = {t["id"] for t in (d.get("tiers") or [])}
    if len(tier_ids) != n_t:
        errs.append(f"档位数 {len(tier_ids)}≠{n_t}")
    referenced = set()
    for i, q in enumerate(qs):
        ops = q.get("options") or []
        if len(ops) != 4:
            errs.append(f"第{i + 1}题选项数 {len(ops)}≠4")
        for o in ops:
            w = o.get("w") or {}
            if set(w) != tier_ids:
                errs.append(f"第{i + 1}题选项{o.get('k')} 权重档位不符")
            referenced |= set(w)
    miss = tier_ids - referenced
    if miss:
        errs.append(f"档位 {sorted(miss)} 无任何选项指向（不可达）")
    for t in (d.get("tiers") or []):
        if len(t.get("copy") or "") < 80:
            errs.append(f"档位 {t.get('id')} 结果文案过短(<80字)")
    return errs


# ---------------------------------------------------------------- 新建工程（手动，按类型表单）

def cmd_new(args, cfg):
    ensure_migrated()
    rid = args.repo or "r_quiz"
    tmeta = G_TYPES.get(args.type)
    if not tmeta:
        raise SystemExit(f"未知货物类型：{args.type}（可选：{','.join(G_TYPES)}）")
    ensure_repo(rid, dict((r[0], r[1]) for r in DEFAULT_REPOS).get(rid, rid),
                dict((r[0], r[2]) for r in DEFAULT_REPOS).get(rid, tmeta["channel"]))
    gid = new_gid()
    gd = repo_dir(rid) / "works" / gid
    (gd / "source").mkdir(parents=True, exist_ok=True)
    fields = {}
    for f in args.field or []:
        if "=" in f:
            k, v = f.split("=", 1)
            fields[k.strip()] = v.strip()
    for k, label, _tip, req in tmeta["fields"]:
        if req and not fields.get(k):
            raise SystemExit(f"[错误] 类型 {args.type} 缺必填字段：{k}（{label}）→ --field {k}=值")
    title = args.title or fields.get("topic") or fields.get("subject")         or fields.get("game") or fields.get("name") or args.type
    save_meta(gid, {
        "id": gid, "repo_id": rid, "type": args.type, "gtype_label": tmeta["label"],
        "topic": title, "title": title, "state": "sourced",
        "source": {"channel": tmeta["channel"], "ref": fields.get("source", ""),
                   "license": fields.get("license", fields.get("auth", "")),
                   "cost": float(fields.get("cost") or 0)},
        "fields": fields, "created": time.strftime("%F %T"),
        "package": {}, "listings": {}, "listing_plan": default_listing_plan(cfg),
    })
    set_state(gid, "sourced")
    cost = float(fields.get("cost") or 0)
    if cost > 0 and tmeta["channel"] == "purchase":
        ledger_spend(cost, title, fields.get("source", ""), fields.get("license", ""))
    P(f"  ✓ {gid} 新建《{title}》（{tmeta['label']}）→ {rid}")
    P(f"    后续：vet → productize → approve → list")


def default_listing_plan(cfg):
    p = cfg["goods"].get("pricing", {})
    return {
        "xianyu": {"enabled": True, "price": p.get("lead", 1.0), "qty": 1,
                   "cat_id": cfg["goods"].get("xianyu", {}).get("cat_id", ""),
                   "title": "", "desc": "", "account": "默认闲鱼账号"},
        "taobao": {"enabled": False, "price": p.get("profit", 9.9), "qty": 99,
                   "title": "", "desc": "", "account": "淘宝店铺账号（M2 接入）"},
        "xhs_shop": {"enabled": False, "price": p.get("profit", 9.9), "qty": 99,
                     "title": "", "desc": "", "account": "小红书店铺账号（M3 接入）"},
    }


# ---------------------------------------------------------------- 通道②：采购登记

def cmd_purchase(args, cfg):
    ensure_migrated()
    rid = args.repo or "r_purchase"
    ensure_repo(rid, dict((r[0], r[1]) for r in DEFAULT_REPOS).get(rid, rid),
                dict((r[0], r[2]) for r in DEFAULT_REPOS).get(rid, "purchase"))
    gid = new_gid()
    gd = repo_dir(rid) / "works" / gid
    (gd / "source").mkdir(parents=True, exist_ok=True)
    license_note = args.license or ""
    strict = cfg["goods"].get("vet_strict")
    if strict and not license_note:
        P("vet_strict 已开启：无授权凭证的采购不予登记（--license 提供）")
        return
    save_meta(gid, {
        "id": gid, "repo_id": rid, "type": args.category or "misc",
        "topic": args.title, "state": "sourced",
        "source": {"channel": "purchase", "ref": args.ref or "",
                   "license": license_note, "cost": args.cost},
        "created": time.strftime("%F %T"),
        "package": {}, "listings": {},
    })
    if not license_note:
        P(f"  ⚠ [{gid}] 未登记授权凭证。转售无授权资料有侵权风险（诉讼/封店，责任自负）；"
          f"建议仅转售标注可商用/可转售的货。vet 时将标记 warning。")
    ledger_spend(args.cost, args.title, args.ref or "", license_note)
    P(f"  ✓ {gid} 采购登记：《{args.title}》{args.cost} 元。"
      f"请把到货文件放入 store_goods/{gid}/source/")
    set_state(gid, "sourced")


# ---------------------------------------------------------------- 合规分诊 vet

def cmd_vet(args, cfg):
    gids = all_gids("sourced") if args.all else ([args.gid] if args.gid else [])
    if not gids:
        P("没有待分诊货物（状态 sourced）。")
        return
    for gid in gids:
        meta = load_meta(gid)
        P(f"[{gid}] {meta['type']} · {meta['topic']}")
        warns = []
        ch = meta["source"].get("channel", "")
        if ch == "purchase" and not meta["source"].get("license"):
            warns.append("采购货无授权凭证（vet_strict=true 时将硬拦截）")
        if ch == "fetch":
            warns.append("白名单抓取货：请人工确认来源在白名单内")
        if meta["type"] == "quiz":
            f = goods_dir(gid) / "source" / "quiz.json"
            if not f.exists():
                P("  ✗ 缺 source/quiz.json")
                set_state(gid, "blocked")
                continue
            errs = validate_quiz(json.loads(f.read_text(encoding="utf-8")), 0, 0)
            # vet 阶段不做题数强校验（生成时已验），仅查关键结构
            errs = [e for e in errs if "不可达" in e or "文案过短" in e]
            if errs:
                P("  ✗ " + "；".join(errs))
                set_state(gid, "blocked")
                continue
        if meta["type"] == "promptpack":
            f = goods_dir(gid) / "source" / "pack.json"
            if not f.exists():
                P("  ✗ 缺 source/pack.json")
                set_state(gid, "blocked")
                continue
            errs = validate_pack(json.loads(f.read_text(encoding="utf-8")), 3)
            if errs:
                P("  ✗ " + "；".join(errs[:3]))
                set_state(gid, "blocked")
                continue
        # 站内查重：同标题货物
        title = ""
        if meta["type"] == "quiz":
            tf = goods_dir(gid) / "source" / "quiz.json"
            if tf.exists():
                title = json.loads(tf.read_text(encoding="utf-8")).get("title", "")
        dup = []
        for other in all_gids():
            if other == gid:
                continue
            om = load_meta(other)
            ot = ""
            if om["type"] == "quiz":
                tf = goods_dir(other) / "source" / "quiz.json"
                if tf.exists():
                    ot = json.loads(tf.read_text(encoding="utf-8")).get("title", "")
            if title and ot and title == ot:
                dup.append(other)
        if dup:
            P(f"  ✗ 与站内已有货物撞题：{','.join(dup)}")
            set_state(gid, "blocked")
            continue
        if warns:
            P("  ⚠ " + "；".join(warns))
        set_state(gid, "vetted")


# ---------------------------------------------------------------- 商品化

def cmd_productize(args, cfg):
    meta = load_meta(args.gid)
    if meta["state"] not in ("vetted", "rejected"):
        P(f"[{args.gid}] 状态为 {meta['state']}，需先 vet 到 vetted 才能商品化")
        return
    llm = LLM(cfg)
    if meta["type"] == "quiz":
        d = json.loads((goods_dir(args.gid) / "source" / "quiz.json")
                       .read_text(encoding="utf-8"))
        summary = json.dumps({"title": d["title"], "intro": d["intro"],
                              "tiers": [t["name"] for t in d["tiers"]]},
                             ensure_ascii=False)
    elif meta["type"] == "promptpack":
        d = json.loads((goods_dir(args.gid) / "source" / "pack.json")
                       .read_text(encoding="utf-8"))
        summary = json.dumps({"title": d["title"], "intro": d["intro"],
                              "howto": d.get("howto", ""),
                              "sections": [s["genre"] for s in d.get("sections", [])]},
                             ensure_ascii=False)
    else:
        summary = meta["topic"]
    P(f"[{args.gid}] 生成商品包…")
    pkg = None
    for rnd in range(1, 4):
        try:
            pkg = extract_json(llm.chat(skill(
                "02_productize.md", repo_id=meta.get("repo_id", ""),
                override=(meta.get("skills") or {}).get("productize", ""),
                type=meta.get("gtype_label") or meta["type"], summary=summary)))
            break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）：{str(e)[:60]} → 重试")
    if pkg is None:
        raise SystemExit(f"[{args.gid}] 商品包连续 3 次解析失败，稍后重试或换 key")
    out = goods_dir(args.gid) / "package"
    out.mkdir(parents=True, exist_ok=True)
    (out / "product.json").write_text(
        json.dumps(pkg, ensure_ascii=False, indent=2), encoding="utf-8")
    meta["package"] = {"product": "package/product.json",
                       "cover_prompt": pkg.get("cover_prompt", "")}
    save_meta(args.gid, meta)
    set_state(args.gid, "productized")
    for plat in ("xianyu", "taobao", "xhs_shop"):
        P(f"  {plat}: {pkg.get(plat, {}).get('title', '?')}")
    P(f"  定价: " + " / ".join(f"{p['sku']}{p['price']}元" for p in pkg.get("pricing", [])))


def _push_to_media(gid: str, quiz: dict, copy: dict, cards: list, cfg: dict):
    """货物引流素材 → 搬运流水线专属仓库 r_goods（文章搬运），走搬运线既有审核/发布/代理链路。"""
    try:
        import media
    except ImportError:
        P("  [联动] 未找到 media 模块，跳过搬运联动")
        return
    media._ensure_migrated()
    rid = "r_goods"
    if not any(r["repo_id"] == rid for r in media.load_repos()):
        media.ensure_repo(rid, "货物引流（货物流水线自动生成）")
    works_root = media.repo_dir(rid) / "works"
    wid = f"goods_{gid}_{time.strftime('%m%d_%H%M')}"
    wdir = works_root / wid
    (wdir / "origin").mkdir(parents=True, exist_ok=True)
    (wdir / "work").mkdir(parents=True, exist_ok=True)
    # 卡片打 zip 供本机发布代理下载解包
    import zipfile
    zpath = wdir / "origin" / "ads_assets.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for c in cards:
            z.write(c, Path(c).name)
    for c in cards:
        shutil.copyfile(c, wdir / "origin" / Path(c).name)
    (wdir / "work" / "文案.json").write_text(
        json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = {"work_id": wid, "repo_id": rid, "keyword": "货物引流", "state": "collected",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": {"id": "goods_" + gid, "url": "", "title": copy.get("title", ""),
                       "uploader": "货物流水线", "duration": 0, "view_count": 0,
                       "upload_date": "", "desc": "货物 " + gid + " 的引流图文",
                       "platform": "goods", "type": "note", "image_url": ""},
            "license": {"status": "已授权", "proof": "自有版权"},
            "files": {"media": "ads_assets.zip"},
            "pub_type": "note"}
    media.save_meta(wdir, meta)
    P(f"  [联动] 已推送搬运工程 {rid}/{wid}（type=note，素材 zip + 文案）")
    P(f"  [联动] 在搬运线「工程仓库 → 货物引流」里审批，本机发布代理会以图文笔记发布")


# ---------------------------------------------------------------- 审核卡点

def cmd_approve(args, cfg):
    meta = load_meta(args.gid)
    if meta["state"] != "productized":
        P(f"[{args.gid}] 状态为 {meta['state']}，仅 productized 可批准")
        return
    set_state(args.gid, "reviewed")
    P(f"  可执行: python goods.py list {args.gid} --platform xianyu")


def cmd_reject(args, cfg):
    meta = load_meta(args.gid)
    meta["reject_note"] = args.note or ""
    save_meta(args.gid, meta)
    set_state(args.gid, "rejected")
    P(f"  重新商品化: python goods.py productize {args.gid}")


# ---------------------------------------------------------------- 图片卡片生成（Pillow）

PALETTES = [
    ("#FF6B6B", "#FFF5F5"), ("#4ECDC4", "#F0FBFA"), ("#FFA94D", "#FFF7EE"),
    ("#845EF7", "#F5F2FF"), ("#20C997", "#EDFBF6"), ("#F06595", "#FDF2F8"),
]


def _font(size: int, bold=True):
    from PIL import ImageFont
    for name in (("msyhbd.ttc", "msyh.ttc") if bold else ("msyh.ttc", "msyhbd.ttc")):
        p = Path("C:/Windows/Fonts") / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for ch in text:
        if draw.textlength(cur + ch, font=font) <= max_w:
            cur += ch
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def make_card(out_path: Path, title: str, body_lines: list, tag: str = "",
              idx=1, total=1, size=(1080, 1440)):
    """通用内容卡：主色头部 + 白底正文。"""
    from PIL import Image, ImageDraw
    w, h = size
    accent, bg = PALETTES[idx % len(PALETTES)]
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, int(h * 0.24)], fill=accent)
    f_tag = _font(34)
    f_title = _font(72 if len(title) <= 10 else 58)
    if tag:
        d.text((60, 50), tag, font=f_tag, fill=(255, 255, 255))
    ty = int(h * 0.24) - 30 - (len(_wrap(d, title, f_title, w - 120)) * 84)
    y = max(50, ty)
    for line in _wrap(d, title, f_title, w - 120):
        d.text((60, y), line, font=f_title, fill=(255, 255, 255))
        y += int(f_title.size * 1.25)
    f_body = _font(44, bold=False)
    y = int(h * 0.30)
    for line in body_lines:
        if line == "":
            y += 26
            continue
        for seg in _wrap(d, line, f_body, w - 140):
            d.text((70, y), seg, font=f_body, fill=(60, 60, 60))
            y += 66
        y += 14
    f_foot = _font(30, bold=False)
    d.text((60, h - 70), f"{idx + 1}/{total} · PlanB 测试铺", font=f_foot, fill=(170, 170, 170))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def make_cover(out_path: Path, title: str, sub: str, price: str, n_q: int):
    """闲鱼主图（1:1）：标题 + 卖点 + 自动发货标。"""
    from PIL import Image, ImageDraw
    w = h = 900
    accent, bg = PALETTES[hash(title) % len(PALETTES)]
    img = Image.new("RGB", (w, h), accent)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([40, 40, w - 40, h - 40], radius=48, fill=bg)
    f_title = _font(96 if len(title) <= 8 else 76)
    y = 170
    for line in _wrap(d, title, f_title, w - 180):
        d.text((90, y), line, font=f_title, fill=(40, 40, 40))
        y += int(f_title.size * 1.3)
    y += 30
    f_sub = _font(42, bold=False)
    for line in _wrap(d, sub, f_sub, w - 180):
        d.text((90, y), line, font=f_sub, fill=(110, 110, 110))
        y += 60
    d.rounded_rectangle([90, h - 220, w - 90, h - 110], radius=30, fill=accent)
    f_price = _font(44)
    txt = f"{price} 元 · 拍下自动秒发 · 完整 {n_q} 题"
    tw = d.textlength(txt, font=f_price)
    if tw > w - 220:   # 过长则缩字号
        f_price = _font(36)
        tw = d.textlength(txt, font=f_price)
    d.text(((w - tw) / 2, h - 200), txt, font=f_price, fill=(255, 255, 255))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def make_note_cards(gid: str, quiz: dict, take: int = 3) -> list:
    """引流图文试吃版：封面 + N 题卡 + 尾卡（3:4）。"""
    ads = goods_dir(gid) / "ads"
    cards = []
    title = quiz["title"]
    cards.append(make_card(ads / "01_封面.png", title,
                           ["3 分钟测出你的隐藏属性", "", f"共 {len(quiz['questions'])} 题 · "
                            f"{len(quiz['tiers'])} 种结果", "", "前 3 题免费试吃 →"],
                           tag="心理测试", idx=0, total=take + 2))
    for i, q in enumerate(quiz["questions"][:take]):
        lines = [q["q"], ""]
        for o in q["options"]:
            lines.append(f"{o['k']}. {o['t']}")
        lines += ["", "（心里记下你选最多的字母）"]
        cards.append(make_card(ads / f"0{i + 2}_题{i + 1}.png", f"第 {i + 1} 题",
                               lines, tag=title, idx=i + 1, total=take + 2))
    cards.append(make_card(ads / f"0{take + 2}_尾卡.png", "试吃结束",
                           [f"以上只是 {len(quiz['questions'])} 题中的 {take} 题", "",
                            f"完整版包含：", f"· 全部 {len(quiz['questions'])} 题",
                            f"· {len(quiz['tiers'])} 种结果深度解析", "· 每种结果一条行动建议", "",
                            "完整版看评论区 / 主页"],
                           tag=title, idx=take + 1, total=take + 2))
    return cards


def _pack_of(gid: str) -> dict:
    f = goods_dir(gid) / "source" / "pack.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def cmd_pack(args, cfg):
    """生成买家交付文件（quiz=完整测试；promptpack=流派提示词手册，纯文本）。"""
    meta = load_meta(args.gid)
    if meta["type"] == "promptpack":
        pack = _pack_of(args.gid)
        if not pack:
            raise SystemExit(f"[{args.gid}] 缺 source/pack.json")
        lines = ["=" * 46, f"  {pack['title']}", "=" * 46, "",
                 pack["intro"], "",
                 "【使用说明】", pack.get("howto", ""), "",
                 "-" * 46, ""]
        for i, s in enumerate(pack.get("sections", []), 1):
            lines += [f"◆ {i}. {s['genre']} · 起稿指令", "",
                      s["prompt_md"].strip(), "", "-" * 46, ""]
        lines += ["=" * 46,
                  "本资料为 AI 原创自制内容，仅供个人写作辅助使用，禁止转售。"]
        out = goods_dir(args.gid) / "package" / "deliverable.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines), encoding="utf-8")
        meta.setdefault("package", {})["deliverable"] = "package/deliverable.txt"
        save_meta(args.gid, meta)
        P(f"[{args.gid}] 交付文件已生成: {out}")
        P(f"  下一步：python goods.py link {args.gid} --file {out}"
          f"（IM 直发文本，买家体验最好，无需网盘）")
        return
    quiz = _quiz_of(args.gid)
    if not quiz:
        raise SystemExit(f"[{args.gid}] 缺 source/quiz.json")
    lines = [
        "=" * 46, f"  {quiz['title']} · 完整版", "=" * 46, "",
        quiz["intro"], "",
        "【玩法】每题凭第一反应选一个选项，记下你的选择；",
        "全部做完后，统计哪个结果档位得分最高（每题选项后有计分表）。",
        "", "-" * 46, "",
    ]
    tier_names = {t["id"]: t["name"] for t in quiz["tiers"]}
    for i, q in enumerate(quiz["questions"], 1):
        lines.append(f"第 {i} 题：{q['q']}")
        for o in q["options"]:
            wtxt = " ".join(f"{tier_names[k][:4]}+{v}" for k, v in o["w"].items() if v)
            lines.append(f"  {o['k']}. {o['t']}   （{wtxt}）")
        lines.append("")
    lines.append("-" * 46)
    lines.append("")
    lines.append("【计分说明】把每题你选中选项的加分累加，得分最高的档位就是你的结果。")
    lines.append("")
    for t in quiz["tiers"]:
        lines.append(f"◆ {t['name']}")
        lines.append(f"  {t['copy']}")
        lines.append(f"  ▶ 建议：{t['advice']}")
        lines.append("")
    lines.append("=" * 46)
    lines.append("本资料为 AI 原创自制内容，仅供娱乐参考，禁止转售。")
    out = goods_dir(args.gid) / "package" / "deliverable.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    meta = load_meta(args.gid)
    meta.setdefault("package", {})["deliverable"] = "package/deliverable.txt"
    save_meta(args.gid, meta)
    P(f"[{args.gid}] 交付文件已生成: {out}")
    P("  下一步：把它上传到夸克/阿里云盘 → python goods.py link "
      f"{args.gid} --url <分享链接> --code <提取码>")


# ---------------------------------------------------------------- 上架/发货/引流

def _quiz_of(gid: str) -> dict:
    f = goods_dir(gid) / "source" / "quiz.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def cmd_list(args, cfg):
    meta = load_meta(args.gid)
    if meta["state"] != "reviewed":
        P(f"[{args.gid}] 状态为 {meta['state']}，仅 reviewed 可上架")
        return
    if args.platform != "xianyu":
        P(f"平台 {args.platform} 未开放（淘宝 M2 / 小红书店铺 M3）")
        return
    import fish
    pkg_path = goods_dir(args.gid) / "package" / "product.json"
    if not pkg_path.exists():
        P(f"[{args.gid}] 缺商品包，先 productize")
        return
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    xy = pkg.get("xianyu") or {}
    plan = (meta.get("listing_plan") or {}).get("xianyu") or {}
    if plan and not plan.get("enabled", True):
        raise SystemExit(f"[{args.gid}] 上架计划已停用闲鱼渠道（listing_plan.xianyu.enabled=false）")
    price = args.price if args.price else plan.get("price") or         (pkg.get("pricing") or [{}])[0].get("price", 1.0)
    quiz = _quiz_of(args.gid)
    xy_title = plan.get("title") or xy.get("title") or quiz.get("title") or meta["topic"]
    xy_desc = plan.get("desc") or xy.get("desc") or ""
    qty = plan.get("qty") or args.qty
    n_q = len(quiz.get("questions") or []) if quiz else 0
    # 封面：无图必败，自动生成主图
    cover = goods_dir(args.gid) / "package" / "cover.png"
    if not cover.exists():
        make_cover(cover, xy_title, quiz.get("intro") or meta["topic"],
                   f"{price:g}", n_q or 8)
    images = [cover] + sorted(goods_dir(args.gid).glob("package/extra_*.png"))
    cookie = fish.load_session()
    P(f"[{args.gid}] 上传 {len(images)} 图 → 闲鱼发布（{price} 元 · {xy_title[:20]}）…")
    item_id = fish.publish_item(
        cookie, xy_title, xy_desc,
        int(round(price * 100)), [str(p) for p in images],
        quantity=qty, cat_id=plan.get("cat_id") or cfg["goods"].get("xianyu", {}).get("cat_id", ""),
        cat_name=cfg["goods"].get("xianyu", {}).get("cat_name", ""),
        no_shipping=True)
    meta["listings"]["xianyu"] = {
        "item_id": item_id, "url": f"https://www.goofish.com/item?id={item_id}",
        "price": price, "listed_at": time.strftime("%F %T"),
        "account": plan.get("account", "默认闲鱼账号"),
    }
    save_meta(args.gid, meta)
    set_state(args.gid, "listed")
    P(f"  ✓ 已上架: {meta['listings']['xianyu']['url']}")
    P(f"  发货内容未设置则先补: python goods.py link {args.gid} --url <网盘链接> --code <提取码>")


def cmd_link(args, cfg):
    """设置发货内容：--file 直接发内容（纯文本货，推荐）；--url/--text 走网盘/自定义。"""
    import referral
    meta = load_meta(args.gid)
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
        mode = "im_direct"
    elif args.text:
        text = referral.wrap_text(cfg, args.text, note=args.gid)
        mode = "custom"
    elif args.url:
        url = referral.wrap(cfg, args.url, note=args.gid)
        text = f"你拍的《{meta['topic']}》完整版在这里：{url}"
        if args.code:
            text += f"（提取码：{args.code}）"
        text += " 收到请确认收货哦，有问题随时找我～"
        mode = "panlink"
    else:
        raise SystemExit("需要 --file / --text / --url（可加 --code）")
    meta["delivery"] = {"text": text, "mode": mode,
                        "set_at": time.strftime("%F %T")}
    save_meta(args.gid, meta)
    n = len(_split_chunks(text))
    P(f"[{args.gid}] 发货内容已设置 ✓（{mode}，IM 发送将分 {n} 片）")
    P("  预览: " + text[:80].replace("\n", " "))


DELIVERY_F = STORE / "_deliveries.json"


def load_deliveries() -> dict:
    if DELIVERY_F.exists():
        return json.loads(DELIVERY_F.read_text(encoding="utf-8"))
    return {}


# ---------------------------------------------------------------- 发货机器人配置（meta.bot）

def load_bot_cfg(gid: str) -> dict:
    m = load_meta(gid)
    bot = m.get("bot") or {}
    return {"enabled": bool(bot.get("enabled", True)),
            "auto_reply": str(bot.get("auto_reply") or ""),
            "delivery_text": str((m.get("delivery") or {}).get("text") or "")}


def save_bot_cfg(gid: str, enabled=None, auto_reply=None, delivery_text=None) -> dict:
    """UI 保存入口：改 meta.bot（自动回复/开关）与 meta.delivery.text（发货内容）。"""
    m = load_meta(gid)
    bot = dict(m.get("bot") or {})
    if enabled is not None:
        bot["enabled"] = bool(enabled)
    if auto_reply is not None:
        bot["auto_reply"] = str(auto_reply).strip()
    m["bot"] = bot
    if delivery_text is not None and str(delivery_text).strip():
        d = dict(m.get("delivery") or {})
        d["text"] = str(delivery_text).strip()
        d.setdefault("mode", "im_direct")
        m["delivery"] = d
    save_meta(gid, m)
    return load_bot_cfg(gid)


def load_replied() -> dict:
    f = STORE / "_bot_replied.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_replied(d: dict):
    STORE.mkdir(parents=True, exist_ok=True)
    (STORE / "_bot_replied.json").write_text(
        json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def save_deliveries(d: dict):
    LEDGER_F.parent.mkdir(parents=True, exist_ok=True)
    DELIVERY_F.write_text(json.dumps(d, ensure_ascii=False, indent=2),
                          encoding="utf-8")


def _split_chunks(text: str, limit: int = 1200) -> list:
    """按行边界切分长文本为 IM 分片。"""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > limit and cur:
            chunks.append(cur)
            cur = ""
        cur += line
    if cur:
        chunks.append(cur)
    return [f"（{i + 1}/{len(chunks)}）\n{c}" for i, c in enumerate(chunks)]


def _deliver_one(meta_by_item: dict, o: dict, cookie: str, dv: dict) -> str:
    """幂等两步发货。返回 'ok'/'skip'/错误信息。"""
    order_id = o["orderId"]
    gid = meta_by_item.get(o["itemId"])
    if not gid:
        return "skip"
    rec = dv.get(order_id)
    if rec and rec.get("stage") == "confirmed":
        return "skip"
    gmeta = load_meta(gid)
    if (gmeta.get("bot") or {}).get("enabled") is False:
        return f"[{gid}] 机器人开关已关，跳过自动发货"
    text = (gmeta.get("delivery") or {}).get("text", "")
    if not rec:
        if not text:
            return f"[{gid}] 未设置发货内容（python goods.py link {gid} --text/--url/--file ...），跳过"
        dv[order_id] = {"gid": gid, "stage": "recording",
                        "t": time.strftime("%F %T")}
        save_deliveries(dv)   # 第一步：先落记录，防重复发内容
        chunks = _split_chunks(text)
        for i, c in enumerate(chunks):
            fish.im_send_text(cookie, o["buyerId"], o["itemId"], order_id, c,
                              chunk_tag=str(i))
            time.sleep(2)   # 分片间隔，防 IM 频控
        dv[order_id].update(stage="sent", sent_at=time.strftime("%F %T"),
                            chunks=len(chunks))
        save_deliveries(dv)
        P(f"  [发货] {order_id} → {gid} 已发内容（{len(chunks)} 片）给 {o['buyerNick']}")
    if dv[order_id].get("stage") == "sent":
        r = fish.consign(cookie, order_id)
        dv[order_id].update(stage="confirmed",
                            confirmed_at=time.strftime("%F %T"),
                            amount=gmeta["listings"]["xianyu"]["price"] * o["quantity"])
        save_deliveries(dv)
        lg = load_ledger()
        lg["sales"].append({"t": time.strftime("%F %T"), "platform": "xianyu",
                            "gid": gid, "orderId": order_id,
                            "amount": dv[order_id]["amount"], "qty": o["quantity"]})
        save_ledger(lg)
        P(f"  [发货] {order_id} 已确认虚拟发货（{dv[order_id]['amount']}元入账）")
    return "ok"


def cmd_orders(args, cfg):
    """发货机器人：订单轮询 + 自动发货（幂等两步）+ IM 监听自动回复。
    发货内容 = meta.delivery.text；自动回复话术 = meta.bot.auto_reply；
    meta.bot.enabled=False 可单独停用某件货（UI「发货机器人」面板可视化配置）。"""
    import fish
    global _LOGF
    logf = STORE / "_bot.log"
    STORE.mkdir(parents=True, exist_ok=True)
    _LOGF = open(logf, "a", encoding="utf-8")
    P(f"\n===== 发货机器人启动 {time.strftime('%F %T')} =====")
    cookie = fish.load_session()
    dv = load_deliveries()

    # ---- IM 监听线程：买家咨询 → 按货物配置自动回复（每会话 6h 防重） ----
    def _on_msg(sender, text, item_id, order_id, cid):
        try:
            gid = None
            for g in all_gids():
                iid = (load_meta(g).get("listings", {}).get("xianyu") or {}).get("item_id")
                if iid and str(iid) == str(item_id):
                    gid = g
                    break
            if not gid:
                return
            bc = load_bot_cfg(gid)
            reply = bc["auto_reply"]
            if not bc["enabled"] or not reply:
                return
            me = str(fish.self_uid(cookie) or "")
            key = "|".join(sorted([str(sender), me]) + [str(item_id)])
            rep = load_replied()
            now = time.time()
            if now - rep.get(key, 0) < 6 * 3600:
                return
            rep[key] = now
            save_replied({k: v for k, v in rep.items() if now - v < 48 * 3600})
            P(f"[IM] 咨询 {sender}「{text[:30]}」→ 自动回复（{gid}）")
            fish.im_send_text(cookie, buyer_id=str(sender), item_id=str(item_id),
                              order_id=str(order_id or "chat"), text=reply,
                              msg_uuid=str(uuid.uuid5(uuid.NAMESPACE_URL,
                                       "planb-autoreply-" + key + str(int(now // 3600)))))
        except Exception as e:
            P(f"[IM] 自动回复出错: {e}")

    if getattr(args, "im", True):
        import threading
        def _listen():
            while True:
                try:
                    fish.im_listen(cookie, _on_msg)
                except KeyboardInterrupt:
                    return
                except Exception as e:
                    P(f"[IM] 监听线程异常: {e}")
                    time.sleep(10)
        threading.Thread(target=_listen, daemon=True).start()
    else:
        P("[IM] 监听未启用（--no-im）")

    rounds = 0
    while True:
        rounds += 1
        try:
            # 每轮重建 itemId→gid 匹配表：一个机器人自动覆盖所有（含新上架）商品
            meta_by_item = {}
            for gid in all_gids():
                m = load_meta(gid)
                iid = (m.get("listings", {}).get("xianyu") or {}).get("item_id")
                if iid:
                    meta_by_item[iid] = gid
            got = 0
            for page in (1, 2):
                r = fish.sold_orders(cookie, page=page)
                for o in r["orders"]:
                    res = _deliver_one(meta_by_item, o, cookie, dv)
                    if res == "ok":
                        got += 1
                    elif res != "skip":
                        P(f"  [警告] {o['orderId']}: {res}")
                if not r["nextPage"]:
                    break
            if not got:
                P(f"[轮询 {rounds}] 无新订单，等待 {args.loop}s（Ctrl+C 停止）")
        except KeyboardInterrupt:
            P("\n[orders] 已停止")
            return
        except fish.MTopError as e:
            P(f"  [错误] {e}")
        if not args.loop:
            return
        time.sleep(args.loop)


def cmd_fulfill(args, cfg):
    P("""== 自动发货配置指引 ==
一级（推荐，零开发）：闲鱼官方自动发货
  1. 闲鱼 App/网页 → 卖家中心 → 自动发货（或"快捷回复/自动回复"设置）
  2. 为每个商品绑定发货内容 = 网盘链接+提取码（与 goods.py link 设置一致）
  3. 注意：官方自动发货只在买家付款后触发，发货内容变更后记得同步
二级（本流水线兜底）：计划任务跑
  python goods.py orders --loop          # 每 2 分钟扫待发货订单，自动发链接+确认发货
  Windows 计划任务建议：启动本地流水线.bat 里加一行，或 schtasks 注册
幂等保障：发货内容带 uuid 去重（重试不重复发），确认失败只重试确认步""")


def cmd_stage(args, cfg):
    """一键产好放着（人工验收门的前半段）：vet→productize→approve→pack→link 直发→ads，
    停在 reviewed 等人工点发布。每步按当前状态幂等跳过。"""
    gid = args.gid
    meta = load_meta(gid)
    P(f"[{gid}] 一键产好（当前 {meta['state']}）→ 目标 reviewed（停在发布门，等人工验收）")
    ns = argparse.Namespace
    if meta["state"] == "sourced":
        cmd_vet(ns(gid=gid, all=False), cfg)
        meta = load_meta(gid)
    if meta["state"] == "vetted":
        cmd_productize(ns(gid=gid), cfg)
        meta = load_meta(gid)
    if meta["state"] == "productized":
        cmd_approve(ns(gid=gid), cfg)
        meta = load_meta(gid)
    if meta["state"] != "reviewed":
        P(f"[{gid}] 状态链未达 reviewed（现 {meta['state']}），检查后重试")
        return
    pkg_dir = goods_dir(gid) / "package"
    df = pkg_dir / "deliverable.txt"
    if not df.exists():                      # 兼容其它命名的交付 txt
        cands = sorted(pkg_dir.glob("*.txt"), key=lambda p: p.stat().st_size, reverse=True)
        df = cands[0] if cands else df
    if not df.exists():
        cmd_pack(ns(gid=gid), cfg)
        df = pkg_dir / "deliverable.txt"
        if not df.exists():
            cands = sorted(pkg_dir.glob("*.txt"), key=lambda p: p.stat().st_size, reverse=True)
            df = cands[0] if cands else df
    if df.exists() and not (load_meta(gid).get("delivery") or {}).get("text"):
        cmd_link(ns(gid=gid, file=str(df), text="", url="", code=""), cfg)
        P(f"[{gid}] ✓ 发货内容已挂直发（{df.name}，{df.stat().st_size // 1000}KB）")
    if not (goods_dir(gid) / "ads" / "note.json").exists():
        cmd_ads(ns(gid=gid, clip=False, publish=False, cdp="http://localhost:9222",
                   dry_run=False), cfg)
    m2 = load_meta(gid)
    pr = (json.loads((pkg_dir / "product.json").read_text(encoding="utf-8"))
          if (pkg_dir / "product.json").exists() else {}).get("pricing") or []
    price = next((t.get("price") for t in pr if "利润" in str(t.get("label", t.get("name", "")))),
                 (pr[1]["price"] if len(pr) > 1 else (pr[0]["price"] if pr else "?")))
    P(f"[{gid}] ✓ 产好放着：定价梯度 {' / '.join(str(t.get('price')) for t in pr)}，"
      f"建议挂价 ¥{price}")
    P(f"[{gid}] 人工验收后在页面点「确认发布上架」，或 CLI: python goods.py list {gid} --price {price}")


def cmd_ads(args, cfg):
    meta = load_meta(args.gid)
    if meta["type"] == "promptpack":
        pack = _pack_of(args.gid)
        if not pack:
            P(f"[{args.gid}] promptpack 缺 source/pack.json")
            return
        llm = LLM(cfg)
        summary = json.dumps({"title": pack["title"], "intro": pack["intro"],
                              "howto": pack.get("howto", ""),
                              "genres": [s["genre"] for s in pack.get("sections", [])]},
                            ensure_ascii=False)
        P(f"[{args.gid}] 生成引流笔记（提示词包）…")
        copy = extract_json(llm.chat(skill(
            "06_pack_ad.md", repo_id=meta.get("repo_id", ""),
            summary=summary)))
        ads = goods_dir(args.gid) / "ads"
        cards = make_note_cards(args.gid, {
            "title": pack["title"], "intro": pack["intro"],
            "questions": [{"q": f"{s['genre']}：这条指令能帮你起稿",
                           "options": []} for s in pack.get("sections", [])[:3]],
            "tiers": []}, take=3)
        if copy.get("body"):
            import referral
            copy["body"] = referral.wrap_text(cfg, copy["body"], note=args.gid)
        (ads / "note.json").write_text(json.dumps(copy, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        P(f"  ✓ {len(cards)} 张图文卡 + 笔记文案 → {ads}")
        P(f"    标题: {copy.get('title', '?')}")
        if args.publish:
            _ads_publish(args, cfg, args.gid, copy, ads)
        return
    quiz = _quiz_of(args.gid)
    if not quiz:
        P(f"[{args.gid}] 非 quiz 货物或缺 source/quiz.json")
        return
    llm = LLM(cfg)
    qs = quiz["questions"][:3]
    qtxt = json.dumps([{ "q": q["q"], "options": [f"{o['k']}. {o['t']}" for o in q["options"]]}
                       for q in qs], ensure_ascii=False)
    P(f"[{args.gid}] 生成引流笔记…")
    copy = extract_json(llm.chat(skill(
        "03_ad_copy.md", repo_id=meta.get("repo_id", ""),
        override=(meta.get("skills") or {}).get("ad", ""),
        title=quiz["title"], intro=quiz["intro"],
        questions=qtxt, n_q=len(quiz["questions"]), n_tiers=len(quiz["tiers"]))))
    ads = goods_dir(args.gid) / "ads"
    cards = make_note_cards(args.gid, quiz)
    if copy.get("body"):
        import referral
        copy["body"] = referral.wrap_text(cfg, copy["body"], note=args.gid)
    (ads / "note.json").write_text(json.dumps(copy, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    _push_to_media(args.gid, quiz, copy, cards, cfg)
    P(f"  ✓ {len(cards)} 张图文卡 + 笔记文案 → {ads}")
    P(f"    标题: {copy.get('title', '?')}")
    if args.clip:
        try:
            import subprocess
            subprocess.run(["clip.exe"], input=copy.get("body", "").encode("utf-16-le"),
                           check=True)
            P("  ✓ 正文已复制到剪贴板")
        except Exception as e:
            P(f"  剪贴板失败（手动复制 ads/note.json 里的 body）: {e}")
    P(f"  发布：浏览器打开 creator.xiaohongshu.com → 发布图文 → "
      f"按 01→0N 顺序上传 ads/ 图片 → 粘贴正文（知乎/抖音 CDP 发布器 M2）")
    if args.publish:
        _ads_publish(args, cfg, args.gid, copy, ads)


def _ads_publish(args, cfg, gid: str, copy: dict, ads: Path):
    """调 xhs_publish 图文笔记发布器，把试吃版发到小红书。每日 ≤5 条限频。"""
    import xhs_publish
    logf = STORE / "_xhs_note_log.json"
    today = time.strftime("%Y-%m-%d")
    data = {"date": today, "count": 0}
    if logf.exists():
        try:
            d = json.loads(logf.read_text(encoding="utf-8"))
            if d.get("date") == today:
                data = d
        except Exception:
            pass
    if data["count"] >= 5:
        raise SystemExit(f"[限频] 小红书笔记今日已发 {data['count']} 条（≤5/天），明天再发")
    imgs = sorted(ads.glob("*.png"))
    if not imgs:
        raise SystemExit("无图文卡，先重跑 ads 生成")
    cdp = args.cdp or "http://localhost:9222"
    P(f"  [小红书] CDP {cdp} 发布 {len(imgs)} 图…")
    r = xhs_publish.publish_note_cdp(cdp, [str(p) for p in imgs],
                                     copy.get("title", ""), copy.get("body", ""),
                                     copy.get("tags", []), dry_run=args.dry_run)
    data["count"] += 1
    logf.write_text(json.dumps(data), encoding="utf-8")
    meta = load_meta(gid)
    meta.setdefault("ads", {})["xhs"] = {
        "result": r, "at": time.strftime("%F %T"),
        "title": copy.get("title", ""),
    }
    save_meta(gid, meta)
    P(f"  [小红书] 结果: {r}" + ("（试跑未发布）" if r == "DRYRUN_OK" else " ✓ 记入台账计数"))


# ---------------------------------------------------------------- 查看

def cmd_ls(args, cfg):
    gids = all_gids()
    if not gids:
        P("货物库为空。先跑: python goods.py selfgen quiz --topic \"...\" --n 1")
        return
    P(f"{'ID':<7}{'状态':<12}{'类型':<8}{'标题/主题'}")
    for gid in gids:
        m = load_meta(gid)
        title = m["topic"]
        if m["type"] == "quiz":
            f = goods_dir(gid) / "source" / "quiz.json"
            if f.exists():
                title = json.loads(f.read_text(encoding="utf-8")).get("title", m["topic"])
        P(f"{gid:<7}{m['state']:<12}{m['type']:<8}{title}")


def cmd_ledger(args, cfg):
    lg = load_ledger()
    pc = lg["purchases"]
    sp = sum(p["cost"] for p in pc)
    sa = sum(s.get("amount", 0) for s in lg["sales"])
    budget = float(cfg["goods"].get("budget_monthly") or 0)
    P(f"== 钱包 ==")
    P(f"  月度预算: {budget or '不限'}  本月采购: "
      f"{sum(p['cost'] for p in pc if p['t'].startswith(time.strftime('%Y-%m'))):.2f} 元")
    P(f"== 采购（{len(pc)} 笔，合计 {sp:.2f} 元）==")
    for p in pc[-10:]:
        lic = "有凭证" if p.get("license") else "无凭证⚠"
        P(f"  {p['t']}  {p['title']}  {p['cost']}元  {lic}")
    P(f"== 销售（{len(lg['sales'])} 笔，合计 {sa:.2f} 元）==")
    for s in lg["sales"][-10:]:
        P(f"  {s.get('t', '')}  {s.get('platform', '')} {s.get('gid', '')}  {s.get('amount', 0)}元")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="PlanB · 虚拟货物流水线")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("selfgen", help="通道①：AI 自产货物")
    s.add_argument("type", choices=["quiz", "paper", "promptpack"], help="货物类型")
    s.add_argument("--topic", required=True, help="测试类型/主题")
    s.add_argument("--n", type=int, default=1, help="生成套数")
    s.add_argument("--q", type=int, default=0, help="每套题数（默认取配置）")
    s.add_argument("--tiers", type=int, default=0, help="结果档位数（默认取配置）")
    s.add_argument("--repo", default="", help="入库仓库（默认 r_quiz）")
    s.add_argument("--gid", default="", help="为已有工程生成内容（自产工程模式）")
    s.set_defaults(fn=cmd_selfgen)

    s = sub.add_parser("purchase", help="通道②：咸鱼采购登记（转售责任自负）")
    s.add_argument("--title", required=True)
    s.add_argument("--cost", type=float, required=True)
    s.add_argument("--ref", default="", help="订单号/链接")
    s.add_argument("--license", default="", help="授权凭证说明（截图存 source/license/）")
    s.add_argument("--category", default="misc")
    s.add_argument("--repo", default="", help="入库仓库（默认 r_purchase）")
    s.set_defaults(fn=cmd_purchase)

    s = sub.add_parser("vet", help="合规分诊 + 结构校验 + 站内查重")
    s.add_argument("gid", nargs="?", help="货物 ID")
    s.add_argument("-a", "--all", action="store_true", help="全部 sourced 货物")
    s.set_defaults(fn=cmd_vet)

    s = sub.add_parser("productize", help="生成三平台商品包+定价")
    s.add_argument("gid")
    s.set_defaults(fn=cmd_productize)

    s = sub.add_parser("approve", help="审核通过")
    s.add_argument("gid")
    s.set_defaults(fn=cmd_approve)

    s = sub.add_parser("reject", help="打回")
    s.add_argument("gid")
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_reject)

    s = sub.add_parser("list", help="一键上架闲鱼（需先 fish.py login）")
    s.add_argument("gid")
    s.add_argument("--platform", default="xianyu", choices=["xianyu", "taobao", "xhs_shop"])
    s.add_argument("--price", type=float, default=0, help="售价（默认取商品包引流款）")
    s.add_argument("--qty", type=int, default=1, help="库存件数（新卖家账号只能 1，卖完重上）")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("new", help="新建工程（按货物类型填表单）")
    s.add_argument("--repo", default="", help="入库仓库")
    s.add_argument("--type", default="quiz", help="货物类型：" + ",".join(
        __import__("json").loads(json.dumps(list(G_TYPES))) ))
    s.add_argument("--title", default="", help="工程标题（默认取类型主字段）")
    s.add_argument("--field", action="append", help="类型字段：--field topic=xx（可多次）")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("pack", help="生成买家交付文件（完整版测试txt）")
    s.add_argument("gid")
    s.set_defaults(fn=cmd_pack)

    s = sub.add_parser("link", help="设置发货内容（网盘链接+提取码）")
    s.add_argument("gid")
    s.add_argument("--file", default="", help="纯文本货直发（如 package/deliverable.txt，推荐）")
    s.add_argument("--text", default="", help="完整发货文本")
    s.add_argument("--url", default="", help="网盘链接")
    s.add_argument("--code", default="", help="提取码")
    s.set_defaults(fn=cmd_link)

    s = sub.add_parser("orders", help="发货机器人：订单轮询+自动发货+IM自动回复")
    s.add_argument("--loop", nargs="?", const=120, default=0, type=int,
                   metavar="秒", help="常驻轮询（默认 120s 间隔，如 --loop 300；Ctrl+C 停止）")
    s.add_argument("--no-im", dest="im", action="store_false",
                   help="关掉 IM 监听自动回复（只扫单发货）")
    s.set_defaults(fn=cmd_orders)

    s = sub.add_parser("fulfill", help="自动发货配置指引")
    s.set_defaults(fn=cmd_fulfill)

    s = sub.add_parser("stage", help="一键产好放着：vet→定价→交付→笔记，停在 reviewed 等人工发布")
    s.add_argument("gid")
    s.set_defaults(fn=cmd_stage)

    s = sub.add_parser("ads", help="引流笔记生成（小红书图文试吃版）")
    s.add_argument("gid")
    s.add_argument("--clip", action="store_true", help="正文复制到剪贴板")
    s.add_argument("--publish", action="store_true", help="生成后直接发小红书（CDP）")
    s.add_argument("--cdp", default="http://localhost:9222", help="CDP 地址")
    s.add_argument("--dry-run", action="store_true", help="走到发布按钮就绪但不点（验证链路）")
    s.set_defaults(fn=cmd_ads)

    s = sub.add_parser("ls", help="货物列表")
    s.set_defaults(fn=cmd_ls)

    s = sub.add_parser("ledger", help="钱包/采购/销售台账")
    s.set_defaults(fn=cmd_ledger)

    args = ap.parse_args()
    cfg = load_config()
    STORE.mkdir(parents=True, exist_ok=True)
    ensure_migrated()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
