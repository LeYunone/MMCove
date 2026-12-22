#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
planB · 内容变现平台 · 配置台
单文件 / 纯 Python 标准库 / 无外部依赖。运行后自动打开浏览器：
  python novel_ui.py            # 默认 http://127.0.0.1:8765
  python novel_ui.py --port 9000

定位：流水线 + AI 半自动/全自动生产内容，推到验收台，人工把关、调整、上架。

版面：
  - 工作台 / 验收台（全平台待办聚合）
  - 小说工厂 / 搬运引擎 / 自动售货机 / 书单工厂
  - 变现中心 / 拉新流水线 / 台账
  - SKILL 库 / 任务调度 / 账号 · 登录态
仅监听 127.0.0.1，不对外网开放；线上部署由服务器侧反代承担。
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import novel  # 复用配置默认值与工具函数

SKILL_DIR = ROOT / "skills" / "novel"
BACKUP_DIR = SKILL_DIR / ".backups"
STORE = ROOT / "store"
CONFIG_F = ROOT / "config.json"

SKILLS = [
    ("01_outline.md", "种子设定", "① 架构", "前三章产出（provide 用户提供 / generate AI生成 / optimize 优化草稿）→ 设定+人物卡+前三章章纲"),
    ("02_writer.md", "写作", "② 写", "按上下文包逐章写作（衔接上文、只写本章事件、结尾钩子）"),
    ("03_reviewer.md", "评审", "③ 评", "一致性评审：剧情偏移/衔接/前情/OOC/伏笔/时间线/AI味"),
    ("04_refiner.md", "修订", "④ 改", "按评审问题清单做最小改动修订"),
    ("05_extract.md", "设定库回写", "⑤ 记", "提取新人物/状态变化/伏笔埋收/本章摘要，供后续章节注入"),
    ("06_deai.md", "去 AI 味", "⑥ 去味", "完稿后通篇抛光，黑名单句式 + 改写策略，剧情零改动"),
    ("07_summary.md", "全书摘要", "⑦ 摘要", "完结时生成全书摘要（入库用）"),
    ("08_batch.md", "批次章纲", "① 架构", "用户走向 → 本批 n 章逐章章纲（承接前文摘要与伏笔账）"),
]

PLACEHOLDER_DOCS = {
    "target_chapters": "目标总章数（来自 config.novel.total_chapters）",
    "seed_outline": "你写的第三章种子大纲原文",
    "chapter_no": "当前章号",
    "chapter_title": "当前章名",
    "worldview": "世界观（设定库，每章注入）",
    "mainline": "故事主走线（设定库，每章注入）",
    "characters": "人物卡 + 近期状态变更记录",
    "foreshadows": "伏笔账（埋设/回收状态与进展）",
    "chapter_outline": "本章章纲：summary + 事件清单 + 结尾钩子",
    "prev_tail": "上一章末尾约 2200 字（衔接用；第一章为占位提示）",
    "recent_briefs": "第 N-2、N-3 章的前情摘要",
    "words_min": "目标字数下限（words_per_chapter - 300）",
    "words_max": "目标字数上限（words_per_chapter + 500）",
    "review_round": "当前评审轮次（第几轮）",
    "chapter_text": "当前章节全文",
    "issues": "评审问题清单（编号列表文本）",
    "issue_count": "问题条数",
    "title": "书名",
    "logline": "一句话主线",
    "chapter_briefs": "全部章节摘要汇总（每章一行）",
    "warnings": "评审遗留警告（超过轮数仍 REVISE 的章节）",
}

# 编辑后无需重启：novel.py 每次调用时都重新读 SKILL 文件


# ---------------------------------------------------------------- 后台运行管理

running = {}  # book_id -> Popen


def _log_file(book_id: str) -> Path:
    d = STORE / book_id
    d.mkdir(parents=True, exist_ok=True)
    return d / "run.log"


def start_run(book_id: str, step: bool) -> str:
    if book_id in running and running[book_id].poll() is None:
        return "已在运行中"
    log = _log_file(book_id)
    cmd = [sys.executable, str(ROOT / "novel.py"), "run", book_id]
    if step:
        cmd.append("--step")
    f = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(ROOT))
    running[book_id] = proc
    return "已启动"


def is_running(book_id: str) -> bool:
    p = running.get(book_id)
    return p is not None and p.poll() is None


# ---- 搬运工流水线运行器（采集/加工串行，同时只跑一个）----
import media as media  # noqa: E402 —— 复用仓库函数与常量

media_task = {"proc": None}

# ---- 搬运任务队列（手动/定时触发的采集统一记录，UI 可视）----
_TASKS_LOCK = threading.Lock()


def _tasks_file() -> Path:
    return media.MSTORE / "tasks.json"


def _load_tasks() -> list:
    try:
        return json.loads(_tasks_file().read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_tasks(tasks: list):
    media.MSTORE.mkdir(parents=True, exist_ok=True)
    with _TASKS_LOCK:
        _tasks_file().write_text(json.dumps(tasks[:50], ensure_ascii=False),
                                 encoding="utf-8")


def _task_add(label: str) -> str:
    t = {"id": time.strftime("%Y%m%d%H%M%S") + "%03d" % (int(time.time() * 1000) % 1000),
         "label": label, "status": "running",
         "started_at": time.strftime("%m-%d %H:%M:%S"), "ended_at": "", "log_tail": ""}
    tasks = _load_tasks()
    for x in tasks:  # 串行执行：历史遗留 running 一律闭合
        if x.get("status") == "running":
            x["status"], x["ended_at"] = "done", t["started_at"]
    tasks.insert(0, t)
    _save_tasks(tasks)
    return t["id"]


def _task_watch(proc, tid: str):
    rc = proc.wait()
    tasks = _load_tasks()
    for x in tasks:
        if x.get("id") == tid:
            x["status"] = "failed" if rc != 0 else "done"
            x["ended_at"] = time.strftime("%m-%d %H:%M:%S")
            try:
                x["log_tail"] = _media_log_file().read_text(
                    encoding="utf-8", errors="replace")[-500:]
            except Exception:
                pass
    _save_tasks(tasks)


def _agent_hb_write():
    try:
        media.MSTORE.mkdir(parents=True, exist_ok=True)
        (media.MSTORE / "agent_hb.json").write_text(
            json.dumps({"ts": time.time()}), encoding="utf-8")
    except Exception:
        pass


def _media_log_file() -> Path:
    media.MSTORE.mkdir(parents=True, exist_ok=True)
    return media.MSTORE / "run.log"


def media_start(args_list: list, label: str = "") -> str:
    p = media_task["proc"]
    if p is not None and p.poll() is None:
        return "已有任务在运行"
    log = _media_log_file()
    cmd = [sys.executable, str(ROOT / "media.py")] + args_list
    f = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(ROOT))
    media_task["proc"] = proc
    tid = _task_add(label or " ".join(args_list[:3]))
    threading.Thread(target=_task_watch, args=(proc, tid), daemon=True).start()
    return "已启动"


def media_running() -> bool:
    p = media_task["proc"]
    return p is not None and p.poll() is None


def _schedule_tick():
    """定时搬运：检查所有仓库 schedule，到点触发采集（media.py CLI 后台跑）。
    规则存 repo.json schedule 字段：{enabled, freq: daily/weekly, time, weekday, count, last_run}"""
    media._ensure_migrated()
    now = time.localtime()
    cur_time = time.strftime("%H:%M", now)
    today = time.strftime("%Y-%m-%d")
    wday = now.tm_wday  # 0=周一
    changed = False
    for r in media.load_repos():
        sch = r.get("schedule") or {}
        if not sch.get("enabled"):
            continue
        if sch.get("last_run") == today:
            continue
        t_ok = (cur_time == sch.get("time", "09:00"))
        if sch.get("freq", "daily") == "weekly":
            t_ok = t_ok and (int(sch.get("weekday", 1)) == wday)
        if not t_ok:
            continue
        src = r.get("source") or {}
        cmd = [sys.executable, str(ROOT / "media.py"), "collect", r["repo_id"],
               src.get("keyword", ""), "-n", str(sch.get("count", 3)),
               "--type", src.get("type", "video")]
        if src.get("type") == "video":
            cmd += ["--min-dur", str(src.get("min_dur", 15)), "--max-dur", str(src.get("max_dur", 240))]
        elif src.get("type") == "article":
            cmd += ["--min-chars", str(src.get("min_chars", 200)), "--max-chars", str(src.get("max_chars", 3000))]
        log = open(_media_log_file(), "a", encoding="utf-8")
        log.write(chr(10) + "[%s] 定时采集 %s ..." % (time.strftime("%Y-%m-%d %H:%M:%S"), r["repo_id"]) + chr(10))
        log.flush()
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, cwd=str(ROOT))
        media_task["proc"] = proc
        tid = _task_add("定时采集「%s」×%s → %s" % (src.get("keyword", "?"),
                                                 sch.get("count", 3), r["repo_id"]))
        threading.Thread(target=_task_watch, args=(proc, tid), daemon=True).start()
        sch["last_run"] = today
        changed = True
    if changed:
        media.save_repos(media.load_repos())


def _schedule_loop():
    time.sleep(30)
    while True:
        try:
            _schedule_tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(60)


threading.Thread(target=_schedule_loop, daemon=True).start()


# ---- 货物流水线运行器（自产/分诊/商品化/引流素材，同时只跑一个）----
import goods as goods  # noqa: E402 —— 复用仓库函数与常量

goods_task = {"proc": None}


def _goods_log_file() -> Path:
    goods.STORE.mkdir(parents=True, exist_ok=True)
    return goods.STORE / "run.log"


def goods_start(args_list: list, label: str = "") -> str:
    p = goods_task["proc"]
    if p is not None and p.poll() is None:
        return "已有任务在运行"
    log = _goods_log_file()
    cmd = [sys.executable, str(ROOT / "goods.py")] + args_list
    f = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(ROOT))
    goods_task["proc"] = proc
    tid = _task_add(label or " ".join(args_list[:3]))
    threading.Thread(target=_task_watch, args=(proc, tid), daemon=True).start()
    return "已启动"


def goods_running() -> bool:
    p = goods_task["proc"]
    return p is not None and p.poll() is None


# ---------------------------------------------------------------- 变现中心（monetize 家族：拉新/分发/书单/图文/叙事视频）

MSTORE = ROOT / "store_monetize"
MWORKS = {"channels": ROOT / "store_channels", "booklist": ROOT / "store_booklist",
          "articles": ROOT / "store_articles", "narrative": ROOT / "store_narrative"}
monetize_task = {"proc": None}


def monetize_start(module: str, args_list: list, label: str = "") -> str:
    p = monetize_task["proc"]
    if p is not None and p.poll() is None:
        return "已有变现任务在运行"
    MSTORE.mkdir(parents=True, exist_ok=True)
    log = MSTORE / "run.log"
    cmd = [sys.executable, str(ROOT / (module + ".py"))] + args_list
    f = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(ROOT))
    monetize_task["proc"] = proc
    tid = _task_add(label or (module + " " + " ".join(args_list[:2])))
    threading.Thread(target=_task_watch, args=(proc, tid), daemon=True).start()
    return "已启动"


def monetize_running() -> bool:
    p = monetize_task["proc"]
    return p is not None and p.poll() is None


def _m_works(module: str) -> list:
    base = MWORKS.get(module)
    out = []
    if not base or not base.exists():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        item = {"id": d.name}
        if module == "channels":
            pj = d / "plan.json"
            item["plan"] = json.loads(pj.read_text(encoding="utf-8")) if pj.exists() else {}
            item["channels"] = [x.name for x in d.iterdir() if x.is_dir()]
            item["title"] = item["plan"].get("title") or d.name
        elif module == "booklist":
            nj = d / "note.json"
            n = json.loads(nj.read_text(encoding="utf-8")) if nj.exists() else {}
            item.update({"title": n.get("title", "?"), "books": len(n.get("books", [])),
                         "cards": len(list((d / "cards").glob("*.png"))) if (d / "cards").exists() else 0,
                         "video": (d / "video.mp4").exists()})
        elif module == "articles":
            tp = d / "topics.json"
            t = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {}
            item.update({"topics": len(t.get("topics", [])),
                         "pieces": [x.name for x in d.iterdir()
                                    if x.is_dir() and x.name != "images"]})
            item["title"] = t.get("positioning", d.name)
            sj = d / "source.json"
            item["source"] = (json.loads(sj.read_text(encoding="utf-8")).get("book", "")
                              if sj.exists() else "")
            item["images"] = len(list((d / "images").glob("*.png"))) \
                if (d / "images").exists() else 0
        elif module == "narrative":
            sj = d / "shots.json"
            s = json.loads(sj.read_text(encoding="utf-8")) if sj.exists() else {}
            item.update({"title": s.get("title", "?"), "shots": len(s.get("shots", [])),
                         "video": (d / "video.mp4").exists(),
                         "note": (d / "note.json").exists(),
                         "source": s.get("source", "")})
        out.append(item)
    return out


def _m_referral() -> dict:
    try:
        import referral
        r = referral.load_cfg().get("referral") or {}
    except Exception:
        r = {}
    lgf = ROOT / "store_goods" / "_referral_log.json"
    lg = json.loads(lgf.read_text(encoding="utf-8")) if lgf.exists() else {"wrapped": {}, "passthrough": {}}
    links = [{"match": k, "coded": bool(v),
              "hits": (lg["wrapped"].get(v or "x") or {}).get("n", 0)}
             for k, v in (r.get("links") or {}).items()]
    links += [{"match": k, "coded": bool(r.get(k)),
               "hits": (lg["wrapped"].get(r.get(k) or "x") or {}).get("n", 0)}
              for k in ("quark_fallback", "baidu_fallback") if r.get(k) is not None]
    pass_n = sum(v.get("n", 0) for v in lg.get("passthrough", {}).values())
    wrap_n = sum(v.get("n", 0) for v in lg.get("wrapped", {}).values())
    return {"links": links, "wrapped": wrap_n, "passthrough": pass_n}


def _m_log_tail(n: int = 40) -> list:
    f = MSTORE / "run.log"
    if not f.exists():
        return []
    try:
        return f.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def _m_dashboard() -> dict:
    """变现中心（数据面板）聚合：数据全部来自各流水线 store，只读。"""
    lg = goods.load_ledger()
    sales = lg.get("sales") or []
    listed_n = 0
    goods_items = []
    for gid in goods.all_gids():
        try:
            m = goods.load_meta(gid)
        except Exception:
            continue
        lsts = [k for k in (m.get("listings") or {})
                if k == "xianyu" or k.startswith("xianyu_v")]
        listed_n += len(lsts)
        pk = (m.get("package") or {}).get("xianyu") or {}
        xl = (m.get("listings") or {}).get("xianyu") or {}
        goods_items.append({"gid": gid, "title": m.get("topic") or gid,
                            "type": m.get("type", ""), "state": m.get("state", ""),
                            "price": m.get("price") or pk.get("price") or xl.get("price") or "",
                            "listings": len(lsts), "listed": bool(lsts)})
    seed_f = ROOT / "skills" / "booklist" / "seed_books.json"
    seed_n = 0
    if seed_f.exists():
        try:
            seed_n = len([b for b in json.loads(seed_f.read_text(encoding="utf-8")).get("books", [])
                          if b.get("t") and "占位" not in (b.get("angle") or "")])
        except Exception:
            pass
    return {"sales_n": len(sales),
            "sales_sum": round(sum(float(s.get("amount") or 0) for s in sales), 2),
            "listed_n": listed_n, "seed_n": seed_n,
            "goods": goods_items}


def _novel_export(book_id: str):
    """小说书稿导出文件：优先成品/已归档正文.txt，否则拼接 chapters/*.md。"""
    if ".." in book_id or not book_id:
        return None
    d = novel.STORE / book_id
    if not d.exists():
        return None
    f = d / "成品" / "已归档正文.txt"
    if f.exists():
        return f
    chs = sorted((d / "chapters").glob("ch*.md"))
    if not chs:
        return None
    out = d / "变现导出_全文.txt"
    out.write_text("\n\n".join(c.read_text(encoding="utf-8", errors="replace") for c in chs),
                   encoding="utf-8")
    return out


# ---------------------------------------------------------------- HTTP 服务

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静默访问日志
        pass

    # ---- 基础 ----
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    # ---- 路由 ----
    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        try:
            if path == "/" or path == "/index.html":
                self._html()
            elif path.startswith("/api/media/work/") and "/media?token=" in path:
                parts = path.split("/")
                wid = parts[4]
                token_q = unquote(u.query).split("token=")[-1]
                cfg2 = novel.load_config(CONFIG_F)
                if token_q != (cfg2.get("xhs") or {}).get("agent_token", ""):
                    self._json({"error": "token 无效"}, 403)
                    return
                try:
                    wdir = media.work_dir(wid)
                except SystemExit:
                    self._json({"error": "not found"}, 404)
                    return
                files = media.load_meta(wdir).get("files") or {}
                name = files.get("media") or files.get("video") or ""
                f = wdir / "origin" / name if name else None
                if not f or not f.exists():
                    self._json({"error": "no media"}, 404)
                    return
                body = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/skills":
                self._skills()
            elif path == "/api/config":
                self._json(novel.load_config(CONFIG_F))
            elif path == "/api/books":
                self._books()
            elif path == "/api/media/list":
                qs = parse_qs(u.query)
                self._media_list(qs.get("state", [""])[0], qs.get("keyword", [""])[0],
                                 qs.get("repo", [""])[0])
            elif path == "/api/media/publish-queue/claim":
                self._media_claim()
            elif path == "/api/media/repos":
                self._media_repos()
            elif path == "/api/media/tasks":
                self._media_tasks()
            elif path == "/api/media/log":
                qs = parse_qs(u.query)
                self._media_log(int(qs.get("offset", ["0"])[0]))
            elif path == "/api/media/mskills":
                qs = parse_qs(u.query)
                self._media_mskills((qs.get("repo", [""])[0] or "").strip())
            elif path.startswith("/api/media/work/") and path.endswith("/media"):
                self._media_media(path.split("/")[4])
            elif path.startswith("/api/media/work/") and path.endswith("/ready"):
                self._media_file(path.split("/")[4], "work", "video_ready.mp4")
            elif path.startswith("/api/media/work/") and path.endswith("/thumb"):
                self._media_file(path.split("/")[4], "origin", "thumb.jpg")
            elif path.startswith("/api/media/work/") and "/runs/" in path:
                parts = path.split("/")  # /api/media/work/<id>/runs/<record>/<fname>
                if len(parts) == 8 and ".." not in parts[6] + parts[7]:
                    self._media_file(parts[4], "runs/" + parts[6], parts[7])
                else:
                    self._json({"error": "not found"}, 404)
            elif path.startswith("/api/media/work/"):
                self._media_work(path.split("/")[4])
            elif path == "/api/monetize/status":
                self._json({"running": monetize_running(),
                            "referral": _m_referral(),
                            "dash": _m_dashboard(),
                            "works": {k: _m_works(k) for k in MWORKS},
                            "log": _m_log_tail()})
            elif path == "/api/monetize/log":
                self._json({"running": monetize_running(), "log": _m_log_tail(80)})
            elif path == "/api/monetize/file":
                self._monetize_file(parse_qs(u.query))
            elif path == "/api/monetize/work":
                self._monetize_work(parse_qs(u.query))
            elif path == "/api/goods/types":
                self._json({"types": [{"id": k, "label": v["label"],
                                       "channel": v["channel"],
                                       "fields": [{"key": f[0], "label": f[1],
                                                   "tip": f[2], "req": f[3]}
                                                  for f in v["fields"]]}
                                      for k, v in goods.G_TYPES.items()]})
            elif path == "/api/goods/repos":
                self._goods_repos()
            elif path == "/api/goods/list":
                qs = parse_qs(u.query)
                self._goods_list(qs.get("state", [""])[0], qs.get("repo", [""])[0])
            elif path == "/api/goods/ledger":
                self._goods_ledger()
            elif path == "/api/goods/bot":
                self._goods_bot_status()
            elif path == "/api/goods/log":
                qs = parse_qs(u.query)
                self._goods_log(int(qs.get("offset", ["0"])[0]))
            elif path == "/api/goods/skills":
                qs = parse_qs(u.query)
                self._goods_skills((qs.get("repo", [""])[0] or "").strip())
            elif path.startswith("/api/goods/work/") and "/file/" in path:
                parts = path.split("/")
                # /api/goods/work/<gid>/file/<sub>/<fname>
                if len(parts) == 8 and ".." not in parts[4] + parts[6] + parts[7]:
                    self._goods_file(parts[4], parts[6], parts[7])
                else:
                    self._json({"error": "not found"}, 404)
            elif path.startswith("/api/goods/work/"):
                self._goods_work(path.split("/")[4])
            elif path.startswith("/api/bookskills/"):
                self._bookskills(path.split("/")[3])
            elif path.startswith("/api/books/") and path.endswith("/log"):
                qs = parse_qs(u.query)
                self._book_log(path.split("/")[3], int(qs.get("offset", ["0"])[0]))
            elif path.startswith("/api/books/") and path.endswith("/digest"):
                self._book_digest(path.split("/")[3])
            elif path.startswith("/api/books/") and path.endswith("/manual"):
                self._book_manual(path.split("/")[3])
            elif path.startswith("/api/books/") and path.endswith("/read"):
                self._book_read(path.split("/")[3])
            elif path.startswith("/api/books/") and "/chapter/" in path:
                parts = path.split("/")  # /api/books/<id>/chapter/<no>
                if len(parts) == 6 and parts[4] == "chapter":
                    self._book_chapter(parts[3], parts[5])
                else:
                    self._json({"error": "not found"}, 404)
            elif path.startswith("/api/books/") and path.endswith("/runs"):
                self._book_runs(path.split("/")[3])
            elif path.startswith("/api/books/") and "/runs/" in path and path.rstrip("/").endswith(tuple("0123456789")):
                parts = path.split("/")  # /api/books/<id>/runs/<rid>/steps/<no>
                if len(parts) == 8 and parts[6] == "steps":
                    self._run_step(parts[3], parts[5], parts[7])
                    return
                self._json({"error": "not found"}, 404)
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001 —— 统一兜底，避免线程崩溃
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/api/books/create":
                self._book_create(self._body())
            elif path.startswith("/api/skill/"):
                parts = path.split("/")  # /api/skill/<name>[/<restore>]
                name, action = parts[3], (parts[4] if len(parts) > 4 else "save")
                self._save_skill(name, self._body(), action)
            elif path.startswith("/api/bookskill/"):
                parts = path.split("/")  # /api/bookskill/<id>/<name>
                self._save_bookskill(parts[3], parts[4], self._body())
            elif path == "/api/config":
                CONFIG_F.write_text(json.dumps(self._body(), ensure_ascii=False, indent=2),
                                    encoding="utf-8")
                self._json({"ok": True, "saved": str(CONFIG_F)})
            elif path == "/api/media/repo":
                self._media_repo_save(self._body())
            elif path == "/api/media/repo/del":
                self._media_repo_del(self._body())
            elif path == "/api/media/publish-queue/claim":
                self._media_claim()
            elif path == "/api/media/publish-result":
                self._media_publish_result(self._body())
            elif path == "/api/media/collect":
                self._media_collect(self._body())
            elif path == "/api/media/action":
                self._media_action(self._body())
            elif path == "/api/media/conf":
                self._media_conf_save(self._body())
            elif path == "/api/media/mskill-ops":
                self._media_mskill_ops(self._body())
            elif path.startswith("/api/media/mskill/"):
                self._media_mskill_save(unquote(path).split("/")[4], self._body())
            elif path == "/api/goods/repo":
                self._goods_repo_save(self._body())
            elif path == "/api/goods/repo/del":
                self._goods_repo_del(self._body())
            elif path == "/api/goods/new":
                self._goods_new(self._body())
            elif path == "/api/goods/action":
                self._goods_action(self._body())
            elif path == "/api/goods/bot-save":
                self._goods_bot_save(self._body())
            elif path == "/api/monetize/action":
                self._monetize_action(self._body())
            elif path == "/api/monetize/referral-save":
                self._monetize_referral_save(self._body())
            elif path == "/api/monetize/action-novel":
                self._monetize_action_novel(self._body())
            elif path == "/api/goods/conf":
                self._goods_conf_save(self._body())
            elif path == "/api/goods/skill-ops":
                self._goods_skill_ops(self._body())
            elif path.startswith("/api/goods/skill/"):
                self._goods_skill_save(unquote(path).split("/")[4], self._body())
            elif path.startswith("/api/books/") and path.endswith("/manual-save"):
                self._book_manual_save(path.split("/")[3], self._body())
            elif path.startswith("/api/books/"):
                parts = path.split("/")  # /api/books/<id>/<action>
                book_id, action = parts[3], parts[4]
                self._book_action(book_id, action, self._body())
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 500)

    # ---- SKILL ----
    def _skills(self):
        BACKUP_DIR.mkdir(exist_ok=True)
        items = []
        for fname, label, stage, desc in SKILLS:
            f = SKILL_DIR / fname
            content = f.read_text(encoding="utf-8") if f.exists() else f"（缺失：{fname}）"
            items.append({"file": fname, "label": label, "stage": stage, "desc": desc,
                          "content": content,
                          "placeholders": re.findall(r"\{([a-z_0-9]+)\}", content)})
        backups = {}
        for fname, *_ in SKILLS:
            stems = sorted(BACKUP_DIR.glob(fname + ".*.md"), reverse=True)
            backups[fname] = [p.name for p in stems[:30]]
        self._json({"skills": items, "docs": PLACEHOLDER_DOCS, "backups": backups})

    def _save_skill(self, name: str, body: dict, action: str):
        f = SKILL_DIR / name
        if not f.exists() or ".." in name or "/" in name:
            self._json({"error": "未知 SKILL"}, 400)
            return
        if action == "restore":
            bak = BACKUP_DIR / body.get("backup", "")
            if not bak.exists():
                self._json({"error": "备份不存在"}, 400)
                return
            content = bak.read_text(encoding="utf-8")  # 先读源，再做备份（防同名覆盖）
            self._backup(f)
            f.write_text(content, encoding="utf-8")
            self._json({"ok": True, "restored": body["backup"]})
            return
        content = body.get("content", "")
        removed = set(re.findall(r"\{([a-z_0-9]+)\}", f.read_text(encoding="utf-8"))) - \
            set(re.findall(r"\{([a-z_0-9]+)\}", content))
        self._backup(f)
        f.write_text(content, encoding="utf-8")
        self._json({"ok": True, "removed_placeholders": sorted(removed)})

    @staticmethod
    def _backup(f: Path, bdir: Path = None):
        bdir = bdir or BACKUP_DIR
        bdir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1000000:06d}"
        dst = bdir / f"{f.name}.{ts}.md"
        n = 1
        while dst.exists():  # 极端情况下微秒仍撞名时追加序号
            dst = bdir / f"{f.name}.{ts}_{n}.md"
            n += 1
        dst.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
        # 每个文件最多保留 30 份备份
        olds = sorted(bdir.glob(f.name + ".*.md"))
        for p in olds[:-30]:
            p.unlink()

    # ---- 新建书 ----
    def _book_create(self, body: dict):
        title = (body.get("title") or "").strip()
        mode = body.get("mode", "generate")
        if not title:
            self._json({"error": "书名不能为空"}, 400)
            return
        if mode not in ("provide", "generate", "optimize"):
            self._json({"error": "mode 必须是 provide/generate/optimize"}, 400)
            return
        book_id = novel.safe_id(title)
        d = STORE / book_id
        if d.exists():
            self._json({"error": f"项目已存在：{book_id}"}, 400)
            return
        n = novel.snapshot_skills(book_id)
        (d / "input").mkdir(parents=True, exist_ok=True)
        (d / "chapters").mkdir(exist_ok=True)
        (d / "reviews").mkdir(exist_ok=True)
        batch = int(body.get("batch") or 3)
        seed = {"mode": mode, "seed_text": body.get("seed_text", ""),
                "batch": batch, "title": novel.clean_title(title)}
        (d / "input" / "seed.json").write_text(json.dumps(seed, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
        st = {"book_id": book_id, "title": novel.clean_title(title), "stage": "seed_pending",
              "flow": "seed", "batch_no": 0, "batch_size": batch,
              "chapters": [], "warnings": [], "outline_approved": True,
              "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        (d / "state.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        msg = start_run(book_id, False)
        self._json({"ok": True, "book_id": book_id,
                    "msg": f"已创建（{n} 个 SKILL 副本），前三章生成中：{msg}"})

    # ---- 人工设定集 ----
    def _book_manual(self, book_id: str):
        d = STORE / book_id
        if not (d / "state.json").exists():
            self._json({"error": "项目不存在"}, 400)
            return
        lib = novel.load_lib(d)
        self._json({"manual": novel.load_manual(d), "lib": {
            "worldview": lib.get("worldview", ""),
            "mainline": lib.get("mainline", ""),
            "characters": [{"name": c.get("name"), "identity": c.get("identity", "")}
                           for c in lib.get("characters", [])],
            "foreshadows": [{"id": f.get("id"), "desc": f.get("description", ""),
                             "status": f.get("status", "")} for f in lib.get("foreshadows", [])]}})

    def _book_manual_save(self, book_id: str, body: dict):
        d = STORE / book_id
        if not (d / "state.json").exists():
            self._json({"error": "项目不存在"}, 400)
            return
        m = body.get("manual")
        if not isinstance(m, dict):
            self._json({"error": "缺少 manual 数据"}, 400)
            return
        m = {k: m.get(k, "" if k in ("worldview", "mainline") else [])
             for k in ("worldview", "mainline", "characters", "settings", "timeline")}
        for sec in ("characters", "settings", "timeline"):
            if not isinstance(m[sec], list):
                m[sec] = []
            m[sec] = [x for x in m[sec] if isinstance(x, dict)][:200]
        novel.save_manual(d, m)
        self._json({"ok": True, "msg": "设定集已保存，下一次生成即生效"})

    # ---- 前文摘要（提交走向时展示） ----
    def _book_digest(self, book_id: str):
        d = STORE / book_id
        if not (d / "state.json").exists():
            self._json({"error": "项目不存在"}, 400)
            return
        lib = novel.load_lib(d)
        self._json({"briefs": lib.get("chapter_briefs", {}),
                    "characters": novel.fmt_characters(lib),
                    "foreshadows": novel.fmt_foreshadows(lib)})

    # ---- 书页（阅读视图） ----
    def _book_read(self, book_id: str):
        d = STORE / book_id
        if not (d / "state.json").exists():
            self._json({"error": "项目不存在"}, 400)
            return
        st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        chs = []
        for c in st.get("chapters", []):
            f = d / "chapters" / ("ch%03d.md" % c["no"])
            words = 0
            if f.exists():
                words = len(re.sub(r"\s", "", f.read_text(encoding="utf-8")))
            chs.append(dict(c, words=words))
        self._json({"title": st.get("title"), "stage": st.get("stage"),
                    "batch_no": st.get("batch_no", 0), "chapters": chs})

    def _book_chapter(self, book_id: str, no: str):
        d = STORE / book_id
        if not (d / "state.json").exists():
            self._json({"error": "项目不存在"}, 400)
            return
        no_i = int(no)
        st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        meta = next((c for c in st.get("chapters", []) if c["no"] == no_i), {})
        f = d / "chapters" / ("ch%03d.md" % no_i)
        final = f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
        versions = []
        drafts_dir = d / "chapters" / "drafts"
        if drafts_dir.exists():
            for df in sorted(drafts_dir.glob("ch%03d_r*.md" % no_i)):
                m = re.search(r"_r(\d+)\.md$", df.name)
                if m:
                    versions.append({"label": f"第{m.group(1)}轮修订前",
                                     "text": df.read_text(encoding="utf-8", errors="replace")})
            pre = drafts_dir / ("ch%03d_pre_deai.md" % no_i)
            if pre.exists():
                versions.append({"label": "去AI味前",
                                 "text": pre.read_text(encoding="utf-8", errors="replace")})
            prg = drafts_dir / ("ch%03d_pre_regen.md" % no_i)
            if prg.exists():
                versions.append({"label": "重写前旧稿",
                                 "text": prg.read_text(encoding="utf-8", errors="replace")})
        reviews = []
        rev_dir = d / "reviews"
        if rev_dir.exists():
            for rf in sorted(rev_dir.glob("ch%03d_r*.json" % no_i)):
                m = re.search(r"_r(\d+)\.json$", rf.name)
                if m:
                    try:
                        reviews.append({"round": int(m.group(1)),
                                        "verdict": json.loads(rf.read_text(encoding="utf-8"))})
                    except Exception:
                        pass
        steps = []
        runs_dir = d / "runs"
        if runs_dir.exists():
            for rdir in sorted(runs_dir.iterdir(), reverse=True):
                rf = rdir / "run.json"
                if not rf.exists():
                    continue
                try:
                    rmeta = json.loads(rf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                for s in rmeta.get("steps", []):
                    hay = (s.get("note") or "") + (s.get("name") or "")
                    if f"第{no_i}章" in hay:
                        steps.append({"run_id": rmeta.get("run_id"), "no": s["no"],
                                      "name": s.get("name"), "at": s.get("at"),
                                      "llm_ms": s.get("llm_ms", 0)})
        self._json({"no": no_i, "title": meta.get("title", ""), "status": meta.get("status"),
                    "archived": meta.get("archived", False), "final": final,
                    "versions": versions, "reviews": reviews, "steps": steps})

    # ---- 执行会话记录 ----
    def _book_runs(self, book_id: str):
        runs_dir = STORE / book_id / "runs"
        runs = []
        if runs_dir.exists():
            for rdir in sorted(runs_dir.iterdir(), reverse=True):
                f = rdir / "run.json"
                if f.exists():
                    try:
                        runs.append(json.loads(f.read_text(encoding="utf-8")))
                    except Exception:
                        pass
        self._json({"runs": runs})

    def _run_step(self, book_id: str, rid: str, no: str):
        rdir = STORE / book_id / "runs" / rid
        meta_f = rdir / "run.json"
        if not meta_f.exists():
            self._json({"error": "会话不存在"}, 404)
            return
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        step = next((s for s in meta.get("steps", []) if str(s.get("no")) == str(no)), None)
        if not step:
            self._json({"error": "步骤不存在"}, 404)
            return
        prompt = (rdir / step["prompt"]).read_text(encoding="utf-8", errors="replace")
        output = (rdir / step["output"]).read_text(encoding="utf-8", errors="replace")
        rf = rdir / step["result"]
        result = json.loads(rf.read_text(encoding="utf-8")) if rf.exists() else {}
        self._json({"step": step, "prompt": prompt, "output": output, "result": result})

    # ---- 本书 SKILL 副本 ----
    def _bookskills(self, book_id: str):
        d = STORE / book_id
        bsdir = d / "skills"
        if not (d / "state.json").exists():
            self._json({"error": "项目不存在"}, 400)
            return
        items = []
        for fname, label, stage, desc in SKILLS:
            local_f, glob_f = bsdir / fname, SKILL_DIR / fname
            has_local = local_f.exists()
            items.append({"file": fname, "label": label, "stage": stage, "desc": desc,
                          "has_local": has_local,
                          "is_modified": has_local and glob_f.exists() and
                          local_f.read_text(encoding="utf-8") != glob_f.read_text(encoding="utf-8"),
                          "content": (local_f if has_local else glob_f).read_text(encoding="utf-8")
                          if (has_local or glob_f.exists()) else ""})
        self._json({"skills": items})

    def _save_bookskill(self, book_id: str, name: str, body: dict):
        if ".." in name or "/" in name:
            self._json({"error": "非法文件名"}, 400)
            return
        f = STORE / book_id / "skills" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists():
            self._backup(f, f.parent / ".backups")
        f.write_text(body.get("content", ""), encoding="utf-8")
        self._json({"ok": True})

    # ---- 项目 ----
    def _books(self):
        books = []
        if STORE.exists():
            for d in sorted(STORE.iterdir()):
                sf = d / "state.json"
                if sf.exists():
                    st = json.loads(sf.read_text(encoding="utf-8"))
                    books.append({"book_id": d.name, "title": st.get("title"),
                                  "stage": st.get("stage"),
                                  "outline_approved": st.get("outline_approved"),
                                  "chapters": st.get("chapters", []),
                                  "warnings": st.get("warnings", []),
                                  "running": is_running(d.name)})
        self._json({"books": books})

    def _book_log(self, book_id: str, offset: int):
        log = _log_file(book_id)
        size = log.stat().st_size if log.exists() else 0
        content = ""
        if size > offset:
            with open(log, "rb") as fh:
                fh.seek(offset)
                content = fh.read().decode("utf-8", errors="replace")
        self._json({"offset": size, "content": content, "running": is_running(book_id)})

    def _book_action(self, book_id: str, action: str, body: dict):
        if (STORE / book_id / "state.json").exists() is False and action != "open":
            self._json({"error": "项目不存在"}, 400)
            return
        if action in ("run", "step"):
            self._json({"ok": True, "msg": start_run(book_id, action == "step")})
        elif action == "stop":
            p = running.get(book_id)
            if p and p.poll() is None:
                p.terminate()
                self._json({"ok": True, "msg": "已发送终止信号"})
            else:
                self._json({"ok": False, "msg": "没有正在运行的任务"})
        elif action in ("approve", "confirm"):
            out = subprocess.run([sys.executable, str(ROOT / "novel.py"), action, book_id],
                                 capture_output=True, text=True, encoding="utf-8",
                                 timeout=60, cwd=str(ROOT))
            self._json({"ok": out.returncode == 0, "output": out.stdout + out.stderr})
        elif action == "reject":
            chapters = [str(c) for c in body.get("chapters", [])]
            out = subprocess.run([sys.executable, str(ROOT / "novel.py"), "reject", book_id] + chapters,
                                 capture_output=True, text=True, encoding="utf-8",
                                 timeout=60, cwd=str(ROOT))
            self._json({"ok": out.returncode == 0, "output": out.stdout + out.stderr})
        elif action == "regen":
            if is_running(book_id):
                self._json({"error": "项目正在运行，先停止再重写"}, 400)
                return
            r = novel.regen_chapter(book_id, int(body.get("chapter") or 0),
                                    body.get("instruction") or "")
            if "error" in r:
                self._json({"error": r["error"]}, 400)
                return
            start_run(book_id, False)
            self._json({"ok": True, "msg": f"第 {body.get('chapter')} 章按你的要求重写中（完成后重新推送确认）"})
        elif action == "direction":
            d = STORE / book_id
            st = novel.load_state(d)
            if st.get("stage") != "awaiting_direction":
                self._json({"error": f"当前阶段 {st['stage']} 不可提交走向"}, 400)
                return
            text = (body.get("direction") or "").strip()
            if not text:
                self._json({"error": "走向描述不能为空"}, 400)
                return
            n = int(body.get("chapters") or st.get("batch_size", 3))
            (d / "input").mkdir(exist_ok=True)
            (d / "input" / "batch.json").write_text(json.dumps(
                {"direction": text, "chapters": n,
                 "created_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                ensure_ascii=False, indent=2), encoding="utf-8")
            st["batch_no"] = int(st.get("batch_no", 1)) + 1
            st["stage"] = "batch_planning"
            novel.save_state(d, st)
            start_run(book_id, False)
            self._json({"ok": True, "msg": f"已提交 {n} 章走向，本批生成中"})
        elif action == "finish":
            out = subprocess.run([sys.executable, str(ROOT / "novel.py"), "finish", book_id],
                                 capture_output=True, text=True, encoding="utf-8",
                                 timeout=300, cwd=str(ROOT))
            self._json({"ok": out.returncode == 0, "output": out.stdout + out.stderr})
        elif action == "delete":
            if is_running(book_id):
                self._json({"error": "项目正在运行，先停止再删除"}, 400)
                return
            shutil.rmtree(STORE / book_id, ignore_errors=True)
            index_f = novel.LIBRARY / "index.json"
            if index_f.exists():
                try:
                    index = json.loads(index_f.read_text(encoding="utf-8"))
                    removed = [i for i in index if i["book_id"] == book_id]
                    index = [i for i in index if i["book_id"] != book_id]
                    index_f.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
                    for i in removed:
                        p = Path(i.get("path", ""))
                        if p.exists():
                            p.unlink()
                except Exception:
                    pass
            self._json({"ok": True, "msg": "已删除（含章节/执行记录/入库文件）"})
        elif action == "skillsync":
            n = novel.snapshot_skills(book_id)
            self._json({"ok": True, "msg": f"已把 {n} 个全局 SKILL 覆盖同步到本书副本"})
        elif action == "skillreset":
            shutil.rmtree(STORE / book_id / "skills", ignore_errors=True)
            self._json({"ok": True, "msg": "已删除本书副本，恢复跟随全局"})
        elif action == "open":
            import os
            os.startfile(str(STORE / book_id))  # noqa: S606 —— 本地工具，打开项目文件夹
            self._json({"ok": True})
        else:
            self._json({"error": "未知操作"}, 400)

    # ---- 搬运工流水线 ----
    def _media_list(self, state_f: str, keyword_f: str, repo_f: str = ""):
        out = []
        for i in sorted(media.load_index(), key=lambda x: x.get("created_at", ""), reverse=True):
            if state_f and i.get("state") != state_f:
                continue
            if keyword_f and i.get("keyword") != keyword_f:
                continue
            if repo_f and i.get("repo_id", "") != repo_f:
                continue
            try:
                wdir = media.work_dir(i["work_id"])
                meta = media.load_meta(wdir)
            except SystemExit:
                continue
            files = meta.get("files") or {}
            src = meta["source"]
            out.append({"work_id": meta["work_id"], "repo_id": meta.get("repo_id", ""),
                        "type": (meta["source"].get("type") or "video"),
                        "keyword": meta["keyword"],
                        "state": meta["state"],
                        "title": (src.get("title") or "")[:70],
                        "uploader": src.get("uploader", ""),
                        "duration": src.get("duration") or 0,
                        "thumb": bool(files.get("thumb")),
                        "width": files.get("width"), "height": files.get("height"),
                        "size_bytes": files.get("size_bytes"),
                        "license": meta["license"]["status"],
                        "created_at": meta["created_at"]})
        self._json({"works": out, "running": media_running()})

    def _media_work(self, wid: str):
        try:
            wdir = media.work_dir(wid)
        except SystemExit:
            self._json({"error": "工程不存在"}, 404)
            return
        meta = media.load_meta(wdir)

        def rd(pp: Path):
            return pp.read_text(encoding="utf-8", errors="replace") if pp.exists() else ""
        try:
            info = json.loads(rd(wdir / "origin" / "info.json") or "{}")
        except json.JSONDecodeError:
            info = {}
        try:
            copy = json.loads(rd(wdir / "work" / "文案.json") or "{}")
        except json.JSONDecodeError:
            copy = {}
        art_f = wdir / "origin" / "article.md"
        art = rd(art_f)[:4000] if art_f.exists() else ""
        pub = rd(wdir / "work" / "发布信息.txt")
        runs = []
        rdir = wdir / "runs"
        if rdir.exists():
            for r in sorted(rdir.iterdir(), reverse=True):
                if r.is_dir():
                    runs.append({"name": r.name,
                                 "thumb": (r / "thumb.jpg").exists(),
                                 "input": (r / "input.txt").exists(),
                                 "output": (r / "output.txt").exists()})
        self._json({"meta": meta, "info": info, "copy": copy, "pub": pub,
                    "article": art, "runs": runs, "running": media_running()})

    def _media_file(self, wid: str, sub: str, fname: str):
        if ".." in wid or ".." in fname or ".." in sub:
            self._json({"error": "not found"}, 404)
            return
        try:
            wdir = media.work_dir(wid)
        except SystemExit:
            self._json({"error": "not found"}, 404)
            return
        f = wdir / sub / fname
        if not f.exists():
            self._json({"error": "not found"}, 404)
            return
        body = f.read_bytes()
        if fname.endswith(".jpg"):
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json({"text": body.decode("utf-8", errors="replace")})

    def _media_repos(self):
        media._ensure_migrated()
        counts = {}
        for i in media.load_index():
            counts[i.get("repo_id", "")] = counts.get(i.get("repo_id", ""), 0) + 1
        out = []
        for r in media.load_repos():
            r = dict(r)
            r["works"] = counts.get(r["repo_id"], 0)
            out.append(r)
        self._json({"repos": out, "running": media_running()})

    def _media_repo_save(self, body: dict):
        r = body.get("repo") or {}
        rid = (r.get("repo_id") or "").strip()
        if not rid or ".." in rid or "/" in rid:
            self._json({"error": "非法仓库ID"}, 400)
            return
        media.ensure_repo(rid, r.get("title") or rid)
        l = media.load_repos()
        cur = next(x for x in l if x["repo_id"] == rid)
        for k in ("title", "source", "target", "per_run", "schedule"):
            if k in r and r[k] is not None:
                cur[k] = r[k]
        media.save_repos(l)
        self._json({"ok": True, "repo": cur})

    def _media_repo_del(self, body: dict):
        rid = body.get("repo_id") or ""
        if any(i.get("repo_id") == rid for i in media.load_index()):
            self._json({"error": "仓库内还有工程，先清空再删除"}, 400)
            return
        media.save_repos([x for x in media.load_repos() if x["repo_id"] != rid])
        shutil.rmtree(media.MSTORE / rid, ignore_errors=True)
        self._json({"ok": True, "msg": "仓库已删除"})

    def _media_media(self, wid: str):
        try:
            wdir = media.work_dir(wid)
        except SystemExit:
            self._json({"error": "not found"}, 404)
            return
        files = media.load_meta(wdir).get("files") or {}
        name = files.get("media") or files.get("video") or ""
        f = wdir / "origin" / name if name else None
        if not f or not f.exists():
            self._json({"error": "no media"}, 404)
            return
        size = f.stat().st_size
        if name.endswith(".mp4"):
            ctype = "video/mp4"
        elif name.endswith((".jpg", ".jpeg")):
            ctype = "image/jpeg"
        else:
            ctype = "application/octet-stream"
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            try:
                s0 = rng.split("=", 1)[1].split("-", 1)
                start = int(s0[0]) if s0[0] else 0
                if len(s0) > 1 and s0[1]:
                    end = min(int(s0[1]), size - 1)
                code = 206
            except ValueError:
                start, end, code = 0, size - 1, 200
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            remain = length
            while remain > 0:
                chunk = fh.read(min(65536, remain))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remain -= len(chunk)

    _CLAIM_LOCK = threading.Lock()

    def _media_claim(self):
        """本机 agent 领取发布任务：queued → publishing（防重复领取）。
        并发防护：全局锁串行化 claim；publishing 超过 10 分钟视为孤儿
        （agent 崩溃没回报）才复位 queued——不误伤正在发布的其他 agent。"""
        with self._CLAIM_LOCK:
            _agent_hb_write()
            idx = media.load_index()
            now = time.time()
            for i in idx:
                if i.get("state") != "publishing":
                    continue
                try:
                    wdir = media.work_dir(i["work_id"])
                    meta = media.load_meta(wdir)
                except SystemExit:
                    continue
                if meta.get("state") != "publishing":
                    continue
                pat = meta.get("publishing_at") or 0
                if not pat or now - pat > 600:
                    meta["state"] = "queued"
                    meta.pop("publishing_at", None)
                    media.save_meta(wdir, meta)
            for i in sorted(idx, key=lambda x: x.get("created_at", "")):
                if i.get("state") != "queued":
                    continue
                try:
                    wdir = media.work_dir(i["work_id"])
                except SystemExit:
                    continue
                meta = media.load_meta(wdir)
                if meta["state"] != "queued":
                    continue
                meta["state"] = "publishing"
                meta["publishing_at"] = time.time()
                media.save_meta(wdir, meta)
                copy = {}
                copy_f = wdir / "work" / "文案.json"
                if copy_f.exists():
                    try:
                        copy = json.loads(copy_f.read_text(encoding="utf-8"))
                    except json.JSONDecodeError:
                        copy = {}
                host = self.headers.get("Host") or "127.0.0.1:8765"
                self._json({"work_id": meta["work_id"],
                            "pub_type": meta.get("pub_type") or "video",
                            "media_url": "https://%s/api/media/work/%s/media" % (host, meta["work_id"]),
                            "title": copy.get("title", ""),
                            "body": copy.get("body", ""),
                            "tags": copy.get("tags", [])})
                return
        self._json({})

    def _media_publish_result(self, body: dict):
        _agent_hb_write()
        wid = body.get("work_id") or ""
        success = bool(body.get("ok"))
        try:
            wdir = media.work_dir(wid)
        except SystemExit:
            self._json({"error": "工程不存在"}, 404)
            return
        meta = media.load_meta(wdir)
        if meta["state"] == "queued":   # 回报晚于复位（并发窗口）：接受并按回报处理
            pass
        elif meta["state"] != "publishing":
            self._json({"error": f"状态 {meta['state']} 与发布回报不符"}, 400)
            return
        if success and body.get("url") == "scheduled":
            # 定时模式：平台官方定时发布已设置（+1h 自动执行），流程完结
            meta["publish"] = {"url": "", "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "agent": True, "scheduled": True}
            meta["state"] = "published"
            note = "published（定时发布已设置，到点平台自动执行）"
        elif success and body.get("url") == "draft":
            # 草稿模式：物料已存平台草稿箱，等手机端人工发布
            meta["publish"] = {"url": "", "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "agent": True, "draft": True}
            meta["state"] = "ready_publish_manual"
            note = "ready_publish_manual（已存草稿，手机发布后回填链接）"
        elif success:
            meta["publish"] = {"url": body.get("url", ""), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "agent": True}
            meta["state"] = "published"
            note = "published"
        else:
            meta["state"] = "approved"
            note = "approved（回队列，可人工重试）"
        media.save_meta(wdir, meta)
        self._json({"ok": True, "state": note})

    def _media_log(self, offset: int):
        log = _media_log_file()
        size = log.stat().st_size if log.exists() else 0
        content = ""
        if size > offset:
            with open(log, "rb") as fh:
                fh.seek(offset)
                content = fh.read().decode("utf-8", errors="replace")
        self._json({"offset": size, "content": content, "running": media_running()})

    def _media_collect(self, body: dict):
        kw = (body.get("keyword") or "").strip()
        if not kw:
            self._json({"error": "关键词不能为空"}, 400)
            return
        if media_running():
            self._json({"error": "已有采集/加工任务在运行"}, 400)
            return
        rid = (body.get("repo_id") or "").strip()
        if not rid:
            self._json({"error": "请先选择仓库"}, 400)
            return
        args = ["collect", rid, kw, "-n", str(int(body.get("n") or 5)),
                "--type", body.get("type") or "video"]
        if body.get("min_dur"):
            args += ["--min-dur", str(int(body["min_dur"]))]
        if body.get("max_dur"):
            args += ["--max-dur", str(int(body["max_dur"]))]
        msg = media_start(args, "采集「%s」×%s → %s" % (kw, int(body.get("n") or 5), rid))
        self._json({"ok": True, "msg": "采集「" + kw + "」已启动（" + msg + "），完成后在「工程仓库」查看"})

    def _media_tasks(self):
        agent = {"online": False, "ago": None}
        hb_f = media.MSTORE / "agent_hb.json"
        if hb_f.exists():
            try:
                ago = time.time() - float(json.loads(
                    hb_f.read_text(encoding="utf-8")).get("ts") or 0)
                agent = {"online": ago < 120, "ago": int(ago)}
            except Exception:
                pass
        idx = media.load_index()
        queued_list = [{"work_id": i.get("work_id"), "title": (i.get("title") or "")[:40],
                        "repo_id": i.get("repo_id", "")}
                       for i in idx if i.get("state") in ("queued", "publishing")]
        self._json({"running": media_running(), "agent": agent,
                    "queued": sum(1 for i in idx if i.get("state") == "queued"),
                    "publishing": sum(1 for i in idx if i.get("state") == "publishing"),
                    "queued_list": queued_list,
                    "tasks": _load_tasks()[:30]})

    def _media_action(self, body: dict):
        act = body.get("action")
        wid = body.get("work_id") or ""
        if act == "delwork":
            wids = body.get("work_ids") or [body.get("work_id") or ""]
            if media_running():
                self._json({"error": "有任务在运行，稍后再删"}, 400)
                return
            n = 0
            for wid in [w for w in wids if w]:
                try:
                    wdir = media.work_dir(wid)
                except SystemExit:
                    continue
                shutil.rmtree(wdir, ignore_errors=True)
                n += 1
            l = media.load_index()
            media.save_index([x for x in l if x["work_id"] not in set(wids)])
            self._json({"ok": True, "msg": "已删除 %d 个工程" % n})
            return
        if act == "queue":
            made, skipped = [], []
            for wid in body.get("work_ids", []):
                try:
                    wdir = media.work_dir(wid)
                    meta = media.load_meta(wdir)
                except SystemExit:
                    skipped.append(wid)
                    continue
                if meta["state"] != "approved":
                    skipped.append(wid)
                    continue
                meta["state"] = "queued"
                media.save_meta(wdir, meta)
                made.append(wid)
            self._json({"ok": True, "queued": made, "skipped": skipped,
                        "msg": f"已入发布队列 {len(made)} 条" + (f"（跳过 {len(skipped)}）" if skipped else "")})
            return
        if act in ("prepare", "publish", "autopub"):
            if media_running():
                self._json({"error": "已有任务在运行"}, 400)
                return
            if act == "autopub":
                wids = body.get("work_ids") or [wid]
                msg = media_start(["autopub"] + [w for w in wids if w],
                                  "一键发布 %d 条（自动加工+入队）" % len([w for w in wids if w]))
                self._json({"ok": True, "msg": "已启动（" + msg + "），进度在顶部任务队列查看"})
                return
            target = wid or ("all" if act == "prepare" else "")
            msg = media_start([act, target])
            label = "AI 加工" if act == "prepare" else "发布"
            self._json({"ok": True, "msg": label + "已启动（" + msg + "）"})
            return
        cmd = {"license": ["license", wid, "--status", body.get("status") or "已授权",
                           "--proof", body.get("proof") or ""],
               "approve": ["approve", wid],
               "reject": ["reject", wid],
               "publish-note": ["publish-note", wid, body.get("url") or ""]}.get(act)
        if not cmd:
            self._json({"error": "未知操作"}, 400)
            return
        if act in ("approve", "reject"):     # 批量：逐条执行，汇总结果
            wids = body.get("work_ids") or [wid]
            ok_n, out = 0, ""
            for w in [x for x in wids if x]:
                cmd2 = [act, w]
                r = subprocess.run([sys.executable, str(ROOT / "media.py")] + cmd2,
                                   capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=120, cwd=str(ROOT))
                if r.returncode == 0:
                    ok_n += 1
                else:
                    out = (r.stdout + r.stderr)[-300:]
            self._json({"ok": ok_n > 0,
                        "msg": "%s %d/%d 条" % (act, ok_n, len(wids)),
                        "output": out})
            return
        r = subprocess.run([sys.executable, str(ROOT / "media.py")] + cmd,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120, cwd=str(ROOT))
        self._json({"ok": r.returncode == 0, "output": (r.stdout + r.stderr)[-600:]})

    def _media_conf_save(self, body: dict):
        cfg = novel.load_config(CONFIG_F)
        cfg["media"] = body.get("media") or {}
        cfg["xhs"] = body.get("xhs") or {}
        CONFIG_F.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self._json({"ok": True})

    def _media_mskills(self, repo_id: str = ""):
        media.init_skills()
        if repo_id and not (media.MSTORE / repo_id / "skills").exists():
            media.snapshot_skills(repo_id)   # 旧仓库首次访问自动补副本（幂等）
        base = (media.MSTORE / repo_id / "skills") if repo_id else (ROOT / "skills" / "media")
        has_copy = (media.MSTORE / repo_id / "skills").exists() if repo_id else False
        out = []
        if base.exists():
            for f in sorted(base.glob("*.md")):
                bak = sorted((base / ".backups").glob(f.name + ".*.md"), reverse=True) \
                    if (base / ".backups").exists() else []
                out.append({"file": f.name, "content": f.read_text(encoding="utf-8"),
                            "backups": [b.name for b in bak[:20]]})
        self._json({"skills": out, "repo": repo_id, "has_copy": has_copy})

    def _media_mskill_save(self, fname: str, body: dict):
        if ".." in fname or "/" in fname or not fname.endswith(".md"):
            self._json({"error": "非法文件名"}, 400)
            return
        repo_id = (body.get("repo") or "").strip()
        if repo_id and (any(x in repo_id for x in ("..", "/", "\\"))):
            self._json({"error": "非法仓库ID"}, 400)
            return
        d = (media.MSTORE / repo_id / "skills") if repo_id else (ROOT / "skills" / "media")
        if repo_id and not d.exists():
            media.snapshot_skills(repo_id)   # 旧仓库首次保存副本时补齐
        d.mkdir(parents=True, exist_ok=True)
        f = d / fname
        if f.exists():
            bdir = d / ".backups"
            bdir.mkdir(exist_ok=True)
            shutil.copyfile(f, bdir / (fname + "." + time.strftime("%Y%m%d_%H%M%S") + ".md"))
        f.write_text(body.get("content") or "", encoding="utf-8")
        self._json({"ok": True})

    def _media_mskill_ops(self, body: dict):
        """副本操作：sync=全局→仓库副本覆盖；follow=删副本回退全局。"""
        repo_id = (body.get("repo") or "").strip()
        op = body.get("op")
        if not repo_id or any(x in repo_id for x in ("..", "/", "\\")):
            self._json({"error": "非法仓库ID"}, 400)
            return
        d = media.MSTORE / repo_id / "skills"
        if op == "read":                      # 读历史备份内容（回滚用）
            fname, bak = body.get("of") or "", body.get("backup") or ""
            if ".." in fname or ".." in bak or "/" in fname or "/" in bak:
                self._json({"error": "非法文件名"}, 400)
                return
            f = (d if repo_id else (ROOT / "skills" / "media")) / ".backups" / bak
            if not f.exists():
                self._json({"error": "备份不存在"}, 404)
                return
            self._json({"content": f.read_text(encoding="utf-8")})
            return
        if op == "sync":
            shutil.rmtree(d, ignore_errors=True)
            media.snapshot_skills(repo_id)
            self._json({"ok": True, "msg": "已用全局最新覆盖仓库副本"})
            return
        if op == "follow":
            shutil.rmtree(d, ignore_errors=True)
            self._json({"ok": True, "msg": "已删除副本，跟随全局"})
            return
        self._json({"error": "未知操作"}, 400)

    # ---- 货物流水线 ----
    G_STATES = ["sourced", "vetted", "blocked", "productized", "reviewed",
                "rejected", "listed", "selling"]

    def _goods_repos(self):
        goods.ensure_migrated()
        counts = {}
        for i in goods.load_index():
            counts[i.get("repo_id", "")] = counts.get(i.get("repo_id", ""), 0) + 1
        out = []
        for r in goods.load_repos():
            r = dict(r)
            r["works"] = counts.get(r["repo_id"], 0)
            out.append(r)
        self._json({"repos": out, "running": goods_running()})

    def _goods_repo_save(self, body: dict):
        r = body.get("repo") or {}
        rid = (r.get("repo_id") or "").strip()
        if not rid or ".." in rid or "/" in rid:
            self._json({"error": "非法仓库ID"}, 400)
            return
        goods.ensure_repo(rid, r.get("title") or rid, r.get("channel") or "selfgen")
        l = goods.load_repos()
        cur = next(x for x in l if x["repo_id"] == rid)
        for k in ("title", "channel", "price"):
            if k in r and r[k] not in (None, ""):
                cur[k] = r[k]
        goods.save_repos(l)
        self._json({"ok": True, "repo": cur})

    def _goods_repo_del(self, body: dict):
        rid = body.get("repo_id") or ""
        if any(i.get("repo_id") == rid for i in goods.load_index()):
            self._json({"error": "仓库内还有工程，先清空再删除"}, 400)
            return
        goods.save_repos([x for x in goods.load_repos() if x["repo_id"] != rid])
        shutil.rmtree(goods.STORE / rid, ignore_errors=True)
        self._json({"ok": True})

    def _goods_list(self, state_f: str, repo_f: str = ""):
        goods.ensure_migrated()
        out = []
        for i in sorted(goods.load_index(),
                        key=lambda x: x.get("created_at", ""), reverse=True):
            if state_f and i.get("state") != state_f:
                continue
            if repo_f and i.get("repo_id", "") != repo_f:
                continue
            try:
                meta = goods.load_meta(i["id"])
            except SystemExit:
                continue
            out.append({"id": meta["id"], "repo_id": meta.get("repo_id", ""),
                        "type": meta.get("type", ""),
                        "topic": (meta.get("topic") or "")[:50],
                        "title": i.get("title", ""),
                        "state": meta.get("state", ""),
                        "has_quiz": (goods.goods_dir(meta["id"]) / "source" / "quiz.json").exists(),
                        "has_pkg": (goods.goods_dir(meta["id"]) / "package" / "product.json").exists(),
                        "has_ads": (goods.goods_dir(meta["id"]) / "ads" / "note.json").exists(),
                        "listed": bool(meta.get("listings", {}).get("xianyu")),
                        "delivery": bool((meta.get("delivery") or {}).get("text")),
                        "created_at": meta.get("created", "")})
        self._json({"works": out, "running": goods_running(),
                    "states": self.G_STATES})

    def _goods_work(self, gid: str):
        try:
            gd = goods.goods_dir(gid)
        except SystemExit:
            self._json({"error": "工程不存在"}, 404)
            return
        meta = goods.load_meta(gid)

        def rd(pp: Path):
            return pp.read_text(encoding="utf-8", errors="replace") if pp.exists() else ""
        try:
            quiz = json.loads(rd(gd / "source" / "quiz.json") or "{}")
        except json.JSONDecodeError:
            quiz = {}
        try:
            product = json.loads(rd(gd / "package" / "product.json") or "{}")
        except json.JSONDecodeError:
            product = {}
        try:
            note = json.loads(rd(gd / "ads" / "note.json") or "{}")
        except json.JSONDecodeError:
            note = {}
        deliverable = rd(gd / "package" / "deliverable.txt")[:1500]
        ads_imgs = []
        ads_d = gd / "ads"
        if ads_d.exists():
            ads_imgs = sorted([f.name for f in ads_d.glob("*.png")])
        runs = []
        for sub in ("runs",):
            rdir = gd / sub
            if rdir.exists():
                runs = sorted([r.name for r in rdir.iterdir() if r.is_dir()], reverse=True)[:20]
        self._json({"meta": meta, "quiz": quiz, "product": product, "note": note,
                    "deliverable": deliverable, "runs": runs, "ads_imgs": ads_imgs,
                    "running": goods_running(),
                    "dir": str(gd.relative_to(goods.STORE))})

    def _goods_file(self, gid: str, sub: str, fname: str):
        if ".." in gid or ".." in fname or ".." in sub:
            self._json({"error": "not found"}, 404)
            return
        try:
            gd = goods.goods_dir(gid)
        except SystemExit:
            self._json({"error": "not found"}, 404)
            return
        f = gd / sub / fname
        if not f.exists():
            self._json({"error": "not found"}, 404)
            return
        body = f.read_bytes()
        if fname.endswith(".png"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json({"text": body.decode("utf-8", errors="replace")})

    def _monetize_file(self, q: dict):
        """安全供给变现产物文件：m=<module>&id=<bid>&sub=<dir>&f=<name>"""
        module, wid, sub, fname = (q.get(k, [""])[0] for k in ("m", "id", "sub", "f"))
        if module not in MWORKS or ".." in (wid, sub, fname) or not fname:
            self._json({"error": "not found"}, 404)
            return
        f = MWORKS[module] / wid / sub / fname
        if not f.exists():
            self._json({"error": "not found"}, 404)
            return
        body = f.read_bytes()
        if fname.endswith(".png"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif fname.endswith(".mp4"):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json({"text": body.decode("utf-8", errors="replace")})

    def _monetize_action(self, body: dict):
        module = str(body.get("module") or "")
        cmd = str(body.get("cmd") or "")

        def s(k, d=""):
            return str(body.get(k) if body.get(k) is not None else d).strip()

        if module not in ("channels", "booklist", "articles", "narrative", "variants"):
            self._json({"error": "未知模块"}, 400)
            return
        if monetize_running():
            self._json({"error": "已有变现任务在运行，看日志页等待完成"}, 400)
            return
        args = []
        if module == "channels":
            if cmd == "plan":
                args = ["plan", "--file", s("file")]
            elif cmd == "adapt":
                args = ["adapt", "--file", s("file"), "--to", s("to", "zhihu")]
        elif module == "booklist":
            if cmd == "gen":
                args = ["gen", "--theme", s("theme", "治愈系书单"), "--n", s("n", "5")]
            elif cmd == "video":
                args = ["video", s("bid"), "--compact"]
        elif module == "articles":
            if cmd == "topics":
                args = ["topics", "--n", s("n", "5"),
                        "--positioning", s("positioning", "职场与生活观察")]
            elif cmd == "gen":
                args = ["gen", "--topic", s("topic"), "--platform", s("platform", "baijiahao")]
            elif cmd == "gen-brief":
                args = ["gen", "--brief", s("brief"), "--platform", s("platform", "baijiahao")]
            elif cmd == "imggen":
                args = ["imggen", s("aid")]
            elif cmd == "rewrite":
                args = ["rewrite", s("aid"), "--instruction", s("instruction")]
            elif cmd == "video":
                args = ["video", s("aid"), "--scenes", s("scenes", "6")]
        elif module == "narrative":
            if cmd == "board":
                args = ["board", "--story", s("story"), "--scenes", s("scenes", "8")]
            elif cmd == "render":
                args = ["render", s("nid"), "--compact"]
            elif cmd == "note":
                args = ["note", s("nid")]
        elif module == "variants":
            if cmd == "gen":
                args = ["gen", s("gid"), "--n", s("n", "5")]
            elif cmd == "publish":
                args = ["publish", s("gid"), "--all"]
        if not args:
            self._json({"error": "未知命令 " + cmd}, 400)
            return
        if cmd in ("plan", "adapt") and not s("file"):
            self._json({"error": "需要稿件 txt 路径"}, 400)
            return
        if module == "narrative" and cmd == "board" and not s("story"):
            self._json({"error": "需要故事 txt 路径"}, 400)
            return
        if cmd in ("video", "render", "note") and not (s("bid") or s("nid")):
            self._json({"error": "需要工程ID"}, 400)
            return
        if cmd in ("imggen", "rewrite", "video") and module == "articles" and not s("aid"):
            self._json({"error": "需要图文工程ID（aid）"}, 400)
            return
        if cmd == "rewrite" and module == "articles" and not s("instruction"):
            self._json({"error": "改写要求不能为空"}, 400)
            return
        if module == "variants" and not s("gid"):
            self._json({"error": "需要货物 gid"}, 400)
            return
        msg = monetize_start(module, args, module + " " + cmd)
        self._json({"ok": True, "msg": msg + "（" + module + " " + cmd + "）"})

    def _monetize_action_novel(self, body: dict):
        """小说书稿绑定的变现出口动作：src=novel 时由后端解析书稿文件。"""
        book_id = str(body.get("book_id") or "")
        target = str(body.get("target") or "")      # channels / articles / narrative
        cmd = str(body.get("cmd") or "")
        if monetize_running():
            self._json({"error": "已有变现任务在运行"}, 400)
            return
        f = _novel_export(book_id)
        if not f:
            self._json({"error": "该书无已归档章节，先完成写作"}, 400)
            return
        if target == "channels":
            args = ["plan", "--file", str(f)] if cmd == "plan" else \
                   ["adapt", "--file", str(f), "--to", str(body.get("to") or "zhihu")]
        elif target == "articles":
            args = ["gen", "--from-novel", str(f), "--platform",
                    str(body.get("platform") or "baijiahao"),
                    "--mode", str(body.get("mode") or "story"),
                    "--book", str(body.get("book_id") or "")]
        elif target == "narrative":
            args = ["board", "--story", str(f), "--scenes", str(body.get("scenes") or 8)]
        else:
            self._json({"error": "未知出口 " + target}, 400)
            return
        module = {"channels": "channels", "articles": "articles",
                  "narrative": "narrative"}[target]
        msg = monetize_start(module, args, "书稿变现出口 " + target + " " + cmd)
        self._json({"ok": True, "msg": msg + "（" + target + "）", "file": str(f)})

    def _monetize_referral_save(self, body: dict):
        """拉新流水线：保存带佣链接登记表（写入 config.json 的 referral 节）。"""
        import referral as _rf
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8")) \
            if (ROOT / "config.json").exists() else {}
        r = cfg.setdefault("referral", {})
        links = body.get("links") or {}
        r.setdefault("links", {})
        for match, coded in links.items():
            if match in r["links"] or match.startswith("pan\\."):
                r["links"][match] = str(coded or "").strip()
        if body.get("quark_fallback") is not None:
            r["quark_fallback"] = str(body.get("quark_fallback")).strip()
        if body.get("baidu_fallback") is not None:
            r["baidu_fallback"] = str(body.get("baidu_fallback")).strip()
        (ROOT / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self._json({"ok": True, "msg": "带佣链接已保存（%d 条）" % len(r.get("links", {}))})

    def _monetize_work(self, q: dict):
        """产物详情（子工程视图数据）：m=module&id=work_id。
        把磁盘上的产物文件聚合成可直接渲染的 JSON（正文/分镜/卡片/成片/文案）。"""
        module, wid = q.get("m", [""])[0], q.get("id", [""])[0]
        if module not in MWORKS or ".." in wid or not wid:
            self._json({"error": "not found"}, 404)
            return
        d = MWORKS[module] / wid
        if not d.exists():
            self._json({"error": "not found"}, 404)
            return
        out = {"id": wid, "module": module}
        rf = d / "remote.json"
        try:
            out["remote"] = json.loads(rf.read_text(encoding="utf-8")) if rf.exists() else {}
        except Exception:
            out["remote"] = {}

        def txt(p: Path, n=60000):
            try:
                return p.read_text(encoding="utf-8", errors="replace")[:n]
            except OSError:
                return ""
        if module == "channels":
            pj = d / "plan.json"
            out["plan"] = json.loads(pj.read_text(encoding="utf-8")) if pj.exists() else {}
            chans = []
            for sub in sorted(d.iterdir()):
                if not sub.is_dir():
                    continue
                files = sorted(sub.glob("*.txt"))
                chans.append({"channel": sub.name, "title": files[0].stem if files else "",
                              "file": f"{sub.name}/{files[0].name}" if files else "",
                              "chars": len(txt(files[0])) if files else 0})
            out["channels"] = chans
            out["checklist"] = txt(d / "投稿清单.md")
        elif module == "narrative":
            sj = d / "shots.json"
            s = json.loads(sj.read_text(encoding="utf-8")) if sj.exists() else {}
            out.update({"title": s.get("title", ""), "shots": s.get("shots", []),
                        "has_video": (d / "video.mp4").exists(),
                        "note": json.loads((d / "note.json").read_text(encoding="utf-8"))
                                if (d / "note.json").exists() else {}})
        elif module == "articles":
            tp = d / "topics.json"
            t = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {}
            out["positioning"] = t.get("positioning", "")
            out["topics"] = t.get("topics", [])
            sj = d / "source.json"
            out["source"] = (json.loads(sj.read_text(encoding="utf-8")).get("book", "")
                              if sj.exists() else "")
            out["images"] = sorted([f"{x.name}" for x in (d / "images").glob("*.png")]) \
                if (d / "images").exists() else []
            pjf = d / "panels.json"
            out["panels"] = (json.loads(pjf.read_text(encoding="utf-8"))
                             if pjf.exists() else {})
            pieces = []
            for sub in sorted(d.iterdir()):
                if not sub.is_dir():
                    continue
                for f in sorted(sub.glob("*.md")):
                    pieces.append({"platform": sub.name, "title": f.stem,
                                    "file": f"{sub.name}/{f.name}", "chars": len(txt(f))})
            out["pieces"] = pieces
            out["pubcard"] = txt(d / "发布卡.txt")
        elif module == "booklist":
            nj = d / "note.json"
            n = json.loads(nj.read_text(encoding="utf-8")) if nj.exists() else {}
            cards = [c.name for c in sorted((d / "cards").glob("*.png"))] \
                if (d / "cards").exists() else []
            out.update({"note": n, "cards": cards, "has_video": (d / "video.mp4").exists()})
        self._json(out)

    def _goods_ledger(self):
        lg = goods.load_ledger()
        cfg = novel.load_config(CONFIG_F)
        dv = {}
        dvf = goods.STORE / "_deliveries.json"
        if dvf.exists():
            try:
                dv = json.loads(dvf.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                dv = {}
        self._json({"ledger": lg, "conf": cfg.get("goods", {}),
                    "deliveries": dict(list(dv.items())[-30:]),
                    "running": goods_running()})

    def _goods_bot_status(self):
        """发货机器人面板数据：服务状态 + 各在售货配置 + 日志尾 + 最近发货。"""
        import platform
        svc = "unknown"
        if platform.system() == "Linux":
            try:
                r = subprocess.run(["systemctl", "is-active", "planb-goods-bot"],
                                   capture_output=True, text=True, timeout=5)
                svc = (r.stdout or "").strip() or "unknown"
            except Exception:
                pass
        log = []
        logf = goods.STORE / "_bot.log"
        if logf.exists():
            try:
                log = logf.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
            except Exception:
                pass
        out = []
        for gid in goods.all_gids():
            try:
                m = goods.load_meta(gid)
            except SystemExit:
                continue
            xl = (m.get("listings") or {}).get("xianyu") or {}
            if m.get("state") not in ("listed", "selling") and not (xl.get("item_id") or xl.get("url")):
                continue
            out.append({"gid": gid, "title": m.get("topic") or gid,
                        "price": xl.get("price"), "url": xl.get("url"),
                        "item_id": xl.get("item_id"),
                        "cfg": goods.load_bot_cfg(gid)})
        dv = goods.load_deliveries()
        recent = sorted(dv.items(), key=lambda x: x[1].get("t", ""))[-8:]
        self._json({"service": svc, "log": log, "goods": out,
                    "deliveries": [dict(order=k, **v) for k, v in recent]})

    def _goods_bot_save(self, body: dict):
        gid = (body.get("gid") or "").strip()
        if not gid:
            self._json({"error": "缺少 gid"}, 400)
            return
        try:
            cfg = goods.save_bot_cfg(gid, enabled=body.get("enabled"),
                                     auto_reply=body.get("auto_reply"),
                                     delivery_text=body.get("delivery_text"))
        except SystemExit:
            self._json({"error": "货物不存在"}, 404)
            return
        self._json({"ok": True, "msg": "机器人配置已保存，下一轮扫单生效", "cfg": cfg})

    def _goods_log(self, offset: int):
        f = _goods_log_file()
        txt = f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
        if offset:
            txt = txt[-offset:]
        else:
            txt = txt[-6000:]
        self._json({"text": txt, "running": goods_running()})

    def _goods_skills(self, repo_id: str = ""):
        goods.init_skills()
        if repo_id and not (goods.STORE / repo_id / "skills").exists():
            goods.snapshot_skills(repo_id)
        base = (goods.STORE / repo_id / "skills") if repo_id else goods.SKILL_DIR
        has_copy = (goods.STORE / repo_id / "skills").exists() if repo_id else False
        out = []
        if base.exists():
            for f in sorted(base.glob("*.md")):
                bak = sorted((base / ".backups").glob(f.name + ".*.md"), reverse=True) \
                    if (base / ".backups").exists() else []
                out.append({"file": f.name, "content": f.read_text(encoding="utf-8"),
                            "backups": [b.name for b in bak[:20]]})
        self._json({"skills": out, "repo": repo_id, "has_copy": has_copy})

    def _goods_skill_save(self, fname: str, body: dict):
        if ".." in fname or "/" in fname or not fname.endswith(".md"):
            self._json({"error": "非法文件名"}, 400)
            return
        repo_id = (body.get("repo") or "").strip()
        if repo_id and any(x in repo_id for x in ("..", "/", "\\")):
            self._json({"error": "非法仓库ID"}, 400)
            return
        d = (goods.STORE / repo_id / "skills") if repo_id else goods.SKILL_DIR
        if repo_id and not d.exists():
            goods.snapshot_skills(repo_id)
        d.mkdir(parents=True, exist_ok=True)
        f = d / fname
        if f.exists():
            bdir = d / ".backups"
            bdir.mkdir(exist_ok=True)
            shutil.copyfile(f, bdir / (fname + "." + time.strftime("%Y%m%d_%H%M%S") + ".md"))
        f.write_text(body.get("content") or "", encoding="utf-8")
        self._json({"ok": True})

    def _goods_skill_ops(self, body: dict):
        repo_id = (body.get("repo") or "").strip()
        op = body.get("op")
        if not repo_id or any(x in repo_id for x in ("..", "/", "\\")):
            self._json({"error": "非法仓库ID"}, 400)
            return
        d = goods.STORE / repo_id / "skills"
        if op == "read":
            fname, bak = body.get("of") or "", body.get("backup") or ""
            if ".." in fname or ".." in bak or "/" in fname or "/" in bak:
                self._json({"error": "非法文件名"}, 400)
                return
            f = (d if repo_id else goods.SKILL_DIR) / ".backups" / bak
            if not f.exists():
                self._json({"error": "备份不存在"}, 404)
                return
            self._json({"content": f.read_text(encoding="utf-8")})
            return
        if op == "sync":
            shutil.rmtree(d, ignore_errors=True)
            goods.snapshot_skills(repo_id)
            self._json({"ok": True, "msg": "已用全局最新覆盖仓库副本"})
            return
        if op == "follow":
            shutil.rmtree(d, ignore_errors=True)
            self._json({"ok": True, "msg": "已删除副本，跟随全局"})
            return
        self._json({"error": "未知操作"}, 400)

    def _goods_new(self, body: dict):
        rid = (body.get("repo") or "r_quiz").strip()
        gtype = (body.get("type") or "quiz").strip()
        tmeta = goods.G_TYPES.get(gtype)
        if not tmeta:
            self._json({"error": "未知货物类型：" + gtype}, 400)
            return
        fields = body.get("fields") or {}
        for k, label, _tip, req in tmeta["fields"]:
            if req and not str(fields.get(k) or "").strip():
                self._json({"error": "缺必填字段：%s（%s）" % (k, label)}, 400)
                return
        title = (body.get("title") or fields.get("topic") or fields.get("subject")
                 or fields.get("game") or fields.get("name") or gtype)
        if goods_running():
            self._json({"error": "有任务在运行，稍后再建"}, 400)
            return
        argv = ["new", "--repo", rid, "--type", gtype, "--title", str(title)]
        for k, v in fields.items():
            if str(v).strip():
                argv += ["--field", "%s=%s" % (k, str(v).strip())]
        r = subprocess.run([sys.executable, str(ROOT / "goods.py")] + argv,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, cwd=str(ROOT))
        ok = r.returncode == 0
        gid = ""
        import re as _re
        mg = _re.search(r"(G\d{4})", r.stdout or "")
        if mg:
            gid = mg.group(1)
        self._json({"ok": ok, "gid": gid,
                    "msg": ("已创建 " + gid if ok else (r.stdout + r.stderr)[-200:])})

    def _goods_action(self, body: dict):
        act = body.get("action")
        gid = body.get("gid") or ""
        if act == "delwork":
            gids = body.get("gids") or [gid]
            if goods_running():
                self._json({"error": "有任务在运行，稍后再删"}, 400)
                return
            n = 0
            for g in [x for x in gids if x]:
                try:
                    shutil.rmtree(goods.goods_dir(g), ignore_errors=True)
                    n += 1
                except SystemExit:
                    continue
            idx = goods.load_index()
            goods.save_index([x for x in idx if x.get("id") not in set(gids)])
            self._json({"ok": True, "msg": "已删除 %d 个工程" % n})
            return
        if act == "selfgen":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            msg = goods_start(["selfgen", "quiz", "--topic", body.get("topic") or "趣味测试",
                               "--n", str(int(body.get("n") or 3)),
                               "--repo", body.get("repo") or "r_quiz"],
                              "自产测试题「%s」×%s" % (body.get("topic") or "趣味测试",
                                                  int(body.get("n") or 3)))
            self._json({"ok": True, "msg": "自产已启动（" + msg + "），完成后在工程列表查看"})
            return
        if act == "ads":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            msg = goods_start(["ads", gid], "引流笔记生成 " + gid)
            self._json({"ok": True, "msg": "引流素材生成已启动（" + msg + "）"})
            return
        if act == "orders-scan":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            msg = goods_start(["orders"], "订单扫描（自动发货）")
            self._json({"ok": True, "msg": "订单扫描已启动（" + msg + "）"})
            return
        if act in ("link", "price"):
            try:
                meta = goods.load_meta(gid)
            except SystemExit:
                self._json({"error": "工程不存在"}, 404)
                return
            if act == "link":
                text = body.get("text") or ""
                if body.get("url"):
                    text = "你拍的《%s》完整版在这里：%s%s 收到请确认收货哦，有问题随时找我～" % (
                        meta.get("topic", ""), body["url"],
                        ("（提取码：" + body["code"] + "）") if body.get("code") else "")
                if body.get("file") == "deliverable":
                    df = goods.goods_dir(gid) / "package" / "deliverable.txt"
                    if not df.exists():
                        self._json({"error": "先点「生成交付文件」"}, 400)
                        return
                    text = df.read_text(encoding="utf-8")
                if not text:
                    self._json({"error": "发货内容为空"}, 400)
                    return
                meta["delivery"] = {"text": text, "mode": body.get("mode") or "custom",
                                    "set_at": time.strftime("%F %T")}
            else:
                lx = meta.setdefault("listings", {}).get("xianyu") or {}
                lx["price"] = float(body.get("price") or 1.0)
                meta["listings"]["xianyu"] = lx
            goods.save_meta(gid, meta)
            self._json({"ok": True, "msg": "已保存"})
            return
        if act == "listing-plan":
            try:
                meta = goods.load_meta(gid)
            except SystemExit:
                self._json({"error": "工程不存在"}, 404)
                return
            meta["listing_plan"] = body.get("plan") or {}
            goods.save_meta(gid, meta)
            self._json({"ok": True, "msg": "上架计划已保存"})
            return
        if act == "set-skills":
            try:
                meta = goods.load_meta(gid)
            except SystemExit:
                self._json({"error": "工程不存在"}, 404)
                return
            meta["skills"] = body.get("skills") or {}
            goods.save_meta(gid, meta)
            self._json({"ok": True, "msg": "SKILL 环节绑定已保存"})
            return
        if act == "stage":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            try:
                goods.load_meta(gid)
            except SystemExit:
                self._json({"error": "工程不存在"}, 404)
                return
            msg = goods_start(["stage", gid], "一键产好 " + gid)
            self._json({"ok": True, "msg": "产好链已启动（" + msg + "）：分诊→定价→交付→笔记，完成后停在发布门等你验收"})
            return
        if act == "xianyu-list":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            try:
                meta = goods.load_meta(gid)
            except SystemExit:
                self._json({"error": "工程不存在"}, 404)
                return
            if meta.get("state") != "reviewed":
                self._json({"error": "状态 %s，仅 reviewed 可上架" % meta.get("state")}, 400)
                return
            price = body.get("price")
            if not price:   # 未传价 → 自动取商品包利润款（引流款价格战不打）
                try:
                    pf = goods.goods_dir(gid) / "package" / "product.json"
                    tiers = json.loads(pf.read_text(encoding="utf-8")).get("pricing") or []
                    for t in tiers:
                        if "利润" in str(t.get("label", t.get("name", ""))):
                            price = t.get("price")
                            break
                    if not price and len(tiers) > 1:
                        price = tiers[1].get("price")
                except Exception:
                    price = None
            msg = goods_start(["list", gid] + (["--price", str(price)] if price else []),
                              "上架闲鱼 " + gid)
            self._json({"ok": True, "msg": "发布上架已启动（" + msg + "，约 1 分钟）"})
            return
        if act == "selfgen-gid":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            try:
                meta = goods.load_meta(gid)
            except SystemExit:
                self._json({"error": "工程不存在"}, 404)
                return
            f = (meta.get("fields") or {})
            topic = f.get("topic") or meta.get("topic") or "趣味测试"
            argv = ["selfgen", "quiz", "--topic", str(topic), "--gid", gid,
                    "--q", str(body.get("q") or f.get("n_q") or 0),
                    "--tiers", str(body.get("tiers") or f.get("n_tiers") or 0)]
            msg = goods_start(argv, "AI 自产内容 " + gid)
            self._json({"ok": True, "msg": "生成已启动（" + msg + "）"})
            return
        if act == "vet-all":
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            msg = goods_start(["vet", "-a"], "批量合规分诊")
            self._json({"ok": True, "msg": "分诊已启动（" + msg + "）"})
            return
        if act in ("productize", "pack", "approve", "reject", "vet"):
            if goods_running() and act != "approve":
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            if act == "approve":
                try:
                    meta = goods.load_meta(gid)
                except SystemExit:
                    self._json({"error": "工程不存在"}, 404)
                    return
                if meta["state"] != "productized":
                    self._json({"error": "状态 %s，仅 productized 可批准" % meta["state"]}, 400)
                    return
                goods.set_state(gid, "reviewed")
                self._json({"ok": True, "msg": gid + " 已批准 → reviewed"})
                return
            if act == "reject":
                meta = goods.load_meta(gid)
                meta["reject_note"] = body.get("note") or ""
                goods.save_meta(gid, meta)
                goods.set_state(gid, "rejected")
                self._json({"ok": True, "msg": gid + " 已打回"})
                return
            if goods_running():
                self._json({"error": "已有货物任务在运行"}, 400)
                return
            msg = goods_start([act, gid], {"productize": "商品化 ", "pack": "生成交付文件 ",
                                           "vet": "合规分诊 "}[act] + gid)
            self._json({"ok": True, "msg": "已启动（" + msg + "）"})
            return
        self._json({"error": "未知操作"}, 400)

    def _goods_conf_save(self, body: dict):
        cfg = novel.load_config(CONFIG_F)
        cfg["goods"] = body.get("goods") or {}
        CONFIG_F.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        self._json({"ok": True})

    # ---- 页面 ----
    def _html(self):
        body = HTML_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ---------------------------------------------------------------- 前端页面（原生 JS，无外部资源）

HTML_PAGE = r"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>planB · 内容变现平台</title>
<link rel="icon" href='data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="2" y="2" width="28" height="28" rx="6" fill="%23b5382a"/><text x="16" y="22" font-size="15" text-anchor="middle" fill="%23fffdf7" font-family="serif" font-weight="700">印</text></svg>'>
<style>
/* ============ planB 编辑部设计系统 · 纸 / 墨 / 朱砂 ============ */
:root{
color-scheme:light;
--paper:#f6f1e6;--paper2:#efe8d8;--card:#fffdf7;--card2:#faf6ea;
--ink:#211c13;--ink2:#6d6553;--ink3:#a69d87;
--line:#e5ddc9;--line2:#d3c9ae;
--seal:#b5382a;--seal-soft:#f8ebe6;--seal-line:#e2c2ba;--seal-deep:#93281d;
--novel:#5b4a8a;--novel-soft:#f0edf8;--novel-line:#d6cfe8;
--media:#b2641f;--media-soft:#f9efe2;--media-line:#e8d0b0;
--goods:#4a7c59;--goods-soft:#ecf4ec;--goods-line:#c2daca;
--gold:#8a6d1f;--gold-soft:#f7f0da;--gold-line:#e2d5a8;
--ok:#3e7d46;--ok-soft:#eaf3ea;--warn:#9a6b00;--warn-soft:#f9f2dc;--bad:#a93226;--bad-soft:#f9ecea;
--serif:"Times New Roman","Noto Serif SC","Source Han Serif SC","SimSun",serif;
--sans:system-ui,-apple-system,"Microsoft YaHei",sans-serif;
--mono:Consolas,"Cascadia Mono","Microsoft YaHei",monospace;
--eo:cubic-bezier(.16,1,.3,1);--ei:cubic-bezier(.22,.8,.26,1);
--sh:0 1px 2px rgba(64,52,22,.06),0 4px 14px rgba(64,52,22,.07);
--sh-lift:0 2px 4px rgba(64,52,22,.08),0 12px 30px rgba(64,52,22,.13);
--r:10px}
*{box-sizing:border-box;margin:0;padding:0}
html{scroll-behavior:smooth}
body{font:13.5px/1.65 var(--sans);background:var(--paper);color:var(--ink);
background-image:radial-gradient(rgba(64,52,22,.028) 1px,transparent 1px);background-size:22px 22px}
::selection{background:#efc9b8}
button{font-family:inherit;cursor:pointer}
a{color:var(--seal)}
/* ---- 侧栏 ---- */
.side{position:fixed;left:0;top:0;bottom:0;width:212px;background:var(--card);border-right:1px solid var(--line);display:flex;flex-direction:column;z-index:40}
.logo{padding:20px 18px 16px;border-bottom:1px solid var(--line);display:flex;gap:11px;align-items:center}
.logo .mk{width:36px;height:36px;border-radius:8px;background:var(--seal);color:#fffdf7;display:flex;align-items:center;justify-content:center;font:700 17px/1 var(--serif);box-shadow:0 3px 10px rgba(181,56,42,.32);transform:rotate(-2deg)}
.logo b{font:800 14.5px/1.25 var(--serif);display:block;letter-spacing:.5px}
.logo span{font-size:10.5px;color:var(--ink3);letter-spacing:2px}
.nav{padding:6px 12px;flex:1;overflow-y:auto}
.ng{font:700 10px/1 var(--sans);color:var(--ink3);letter-spacing:3px;padding:16px 10px 6px}
.nv{display:flex;align-items:center;gap:10px;width:100%;padding:7.5px 10px;border:0;background:none;border-radius:8px;font-size:13.5px;color:var(--ink2);text-align:left;position:relative;margin-bottom:1px;transition:background .18s var(--ei),color .18s var(--ei),transform .18s var(--ei)}
.nv:hover{background:var(--paper);color:var(--ink);transform:translateX(3px)}
.nv.on{background:var(--seal-soft);color:var(--seal-deep);font-weight:700}
.nv.on::before{content:"";position:absolute;left:0;top:7px;bottom:7px;width:3px;border-radius:2px;background:var(--seal)}
.nv .zi{width:24px;height:24px;border-radius:6px;border:1px solid var(--line2);background:var(--card);display:inline-flex;align-items:center;justify-content:center;font:700 12.5px/1 var(--serif);color:var(--ink2);flex-shrink:0;transition:all .18s var(--ei)}
.nv.on .zi{border-color:var(--seal-line);background:var(--card);color:var(--seal)}
.nv .cnt{margin-left:auto;font:700 11px/1 var(--mono);color:#fffdf7;background:var(--seal);border-radius:9px;padding:3px 7px}
.nv .cnt.zero{display:none}
.side .ft{padding:12px 18px;border-top:1px solid var(--line);font-size:10.5px;color:var(--ink3);line-height:1.8}
.main{margin-left:212px;min-height:100vh}
/* ---- 顶栏 ---- */
.top{position:sticky;top:0;z-index:30;background:rgba(246,241,230,.88);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);padding:0 28px;height:54px;display:flex;align-items:center;gap:12px}
.top h1{font:800 16px/1 var(--serif);letter-spacing:1px}
.top .sp{flex:1}
.pill{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--ink2);padding:4px 12px;border:1px solid var(--line);border-radius:99px;background:var(--card)}
.dot{width:7px;height:7px;border-radius:50%}.dot.g{background:var(--ok)}.dot.y{background:#c78f00}
.inbox-btn{display:inline-flex;align-items:center;gap:7px;font:700 12.5px/1 var(--sans);color:var(--seal-deep);padding:7px 14px;border:1.5px solid var(--seal-line);border-radius:99px;background:var(--card);transition:all .18s var(--ei)}
.inbox-btn:hover{background:var(--seal-soft);border-color:var(--seal);transform:translateY(-1px)}
.inbox-btn .n{font:800 11px/1 var(--mono);color:#fffdf7;background:var(--seal);border-radius:9px;padding:3px 7px}
.inbox-btn .n.zero{background:var(--line2);color:var(--ink2)}
/* ---- 版面 ---- */
.wrap{padding:24px 28px 80px;max-width:1300px}
.view{display:none}.view.on{display:block}
@media(prefers-reduced-motion:no-preference){
.view.on{animation:vin .3s var(--eo)}
@keyframes vin{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.rise{animation:rise .45s var(--eo) both}
@keyframes rise{from{opacity:0;transform:translateY(9px)}to{opacity:1;transform:none}}}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--sh);transition:box-shadow .2s var(--ei),transform .2s var(--ei),border-color .2s var(--ei)}
.card.lift:hover{transform:translateY(-2px);box-shadow:var(--sh-lift);border-color:var(--line2)}
.ch{display:flex;align-items:center;gap:10px;padding:14px 18px 4px;flex-wrap:wrap}
.ch .t{font:800 14.5px/1.3 var(--serif);letter-spacing:.5px}
.ch .s{font-size:12px;color:var(--ink3)}
.ch .sp{flex:1}
.cb{padding:12px 18px 18px}
/* ---- 按钮 / 标签 ---- */
.btn{border:1px solid var(--line2);background:var(--card);border-radius:8px;padding:6.5px 14px;font-size:12.5px;font-weight:700;color:var(--ink2);transition:all .16s var(--ei)}
.btn:hover{background:var(--paper);color:var(--ink);border-color:var(--ink3)}
.btn:active{transform:scale(.965)}
.btn:focus-visible{outline:2px solid var(--seal);outline-offset:1px}
.btn.pri{background:var(--seal);border-color:var(--seal);color:#fffdf7;box-shadow:0 2px 8px rgba(181,56,42,.25)}
.btn.pri:hover{background:var(--seal-deep);border-color:var(--seal-deep);color:#fffdf7}
.btn.red{background:var(--bad);border-color:var(--bad);color:#fffdf7}
.btn.red:hover{background:#8f281e;border-color:#8f281e;color:#fffdf7}
.btn.sm{padding:3.5px 10px;font-size:12px;border-radius:6px}
.btn:disabled{opacity:.4;cursor:default;transform:none}
.btn.ghost{border-color:transparent;background:transparent;color:var(--ink2)}
.btn.ghost:hover{background:var(--paper);color:var(--ink)}
.seal-btn{border:1.5px solid var(--seal);color:var(--seal);background:var(--card);border-radius:7px;padding:5px 13px;font:700 12.5px/1 var(--serif);letter-spacing:2px;transition:all .16s var(--ei)}
.seal-btn:hover{background:var(--seal);color:#fffdf7;box-shadow:0 3px 10px rgba(181,56,42,.3)}
.seal-btn:active{transform:scale(.94)}
.tag{display:inline-flex;align-items:center;font:600 11px/1.4 var(--sans);padding:2.5px 9px;border-radius:5px;border:1px solid var(--line);color:var(--ink2);white-space:nowrap;background:var(--card)}
.tag.b{color:var(--seal-deep);border-color:var(--seal-line);background:var(--seal-soft)}
.tag.g{color:var(--ok);border-color:#c4ddc8;background:var(--ok-soft)}
.tag.w{color:var(--warn);border-color:#e6d5a0;background:var(--warn-soft)}
.tag.r{color:var(--bad);border-color:#e8c3bd;background:var(--bad-soft)}
.tag.v{color:var(--novel);border-color:var(--novel-line);background:var(--novel-soft)}
.tag.o{color:var(--media);border-color:var(--media-line);background:var(--media-soft)}
.tag.t{color:var(--goods);border-color:var(--goods-line);background:var(--goods-soft)}
.tag.y{color:var(--gold);border-color:var(--gold-line);background:var(--gold-soft)}
.mono{font-variant-numeric:tabular-nums}.code{font-family:var(--mono);font-size:12px}
.hint{font-size:11.5px;color:var(--ink3)}
/* ---- 报表 KPI ---- */
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:12px;margin-bottom:16px}
@media(max-width:1150px){.kpis{grid-template-columns:repeat(3,1fr)}}
.kpi{padding:14px 16px;position:relative;overflow:hidden}
.kpi::after{content:"";position:absolute;left:0;top:14px;bottom:14px;width:2px;background:var(--line2);border-radius:2px}
.kpi .l{font-size:12px;color:var(--ink3);letter-spacing:1px}
.kpi .v{font:800 24px/1.2 var(--serif);margin-top:4px;letter-spacing:.5px}
.kpi .v small{font:600 12px var(--sans);color:var(--ink3);letter-spacing:0}
.kpi .d{font-size:11.5px;margin-top:3px;color:var(--ink3)}
/* ---- 表格 ---- */
table.tb{width:100%;border-collapse:collapse;font-size:13px}
.tb th{text-align:left;font-size:11px;color:var(--ink3);font-weight:700;letter-spacing:1.5px;padding:8px 10px;border-bottom:1.5px solid var(--line2);background:var(--card2);white-space:nowrap}
.tb td{padding:8.5px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
.tb tr:last-child td{border-bottom:0}
.tb td.n,.tb th.n{text-align:right;font-variant-numeric:tabular-nums}
.tb tbody tr.rowc{cursor:pointer;transition:background .14s}
.tb tbody tr.rowc:hover{background:var(--card2)}
/* ---- 页签 ---- */
.tabs{display:flex;gap:2px;border-bottom:2px solid var(--line);margin-bottom:18px}
.tab{border:0;background:none;padding:8px 16px;font-size:13.5px;color:var(--ink2);border-bottom:2px solid transparent;margin-bottom:-2px;border-radius:6px 6px 0 0;transition:all .16s var(--ei)}
.tab:hover{background:var(--paper);color:var(--ink)}
.tab.on{color:var(--seal-deep);border-color:var(--seal);font-weight:800;background:var(--seal-soft)}
#v-novel .tab.on{color:var(--novel);border-color:var(--novel);background:var(--novel-soft)}
#v-media .tab.on{color:var(--media);border-color:var(--media);background:var(--media-soft)}
#v-goods .tab.on{color:var(--goods);border-color:var(--goods);background:var(--goods-soft)}
.tp{display:none}.tp.on{display:block}
@media(prefers-reduced-motion:no-preference){.tp.on{animation:vin .24s var(--eo)}}
.hr{border:0;border-top:1px dashed var(--line2);margin:14px 0}
.crumbs{display:flex;align-items:center;gap:8px;font-size:13px;margin-bottom:14px}
.crumbs a{color:var(--seal);cursor:pointer}.crumbs a:hover{text-decoration:underline}
.crumbs .sep{color:var(--line2)}.crumbs b{font-weight:800}.crumbs .sub{color:var(--ink3);font-size:12px}
/* ---- 卡片栅格 / 行 ---- */
.repo-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}
.mrepo-card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:15px 17px;cursor:pointer;box-shadow:var(--sh);transition:transform .18s var(--ei),box-shadow .18s var(--ei),border-color .18s var(--ei)}
.mrepo-card:hover{transform:translateY(-2px);box-shadow:var(--sh-lift);border-color:var(--line2)}
.mrepo-card h4{font:800 15px/1.4 var(--serif);margin-bottom:6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.kv{display:grid;grid-template-columns:96px 1fr;gap:5px 10px;font-size:12.5px}.kv .k{color:var(--ink3)}
.pgbar{display:flex;align-items:center;gap:6px;padding:10px 2px 0;flex-wrap:wrap}
.pgbar .pgn{min-width:26px;height:26px;border-radius:7px;border:1px solid var(--line);background:var(--card);font:700 12px var(--mono);color:var(--ink3);transition:all .14s;padding:0 6px}
.pgbar .pgn:hover:not(:disabled):not(.on){border-color:var(--seal);color:var(--seal)}
.pgbar .pgn.on{background:var(--seal);border-color:var(--seal);color:#fffdf7}
.pgbar .pgn:disabled{opacity:.35;cursor:default}
.pgbar .pginfo{font-size:12px;color:var(--ink3);margin-left:auto}
.mwork{display:flex;gap:11px;padding:9px;border-radius:8px;cursor:pointer;align-items:center;transition:background .15s}
.mwork:hover{background:var(--card2)}
.mthumb{width:112px;height:63px;object-fit:cover;border-radius:6px;flex-shrink:0;background:var(--paper2);border:1px solid var(--line)}
.mbody2{display:flex;flex-direction:column;gap:3px;min-width:0;font-size:13px}
.mbody2 b{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.wlist{display:flex;flex-direction:column}
/* ---- 弹层 ---- */
.modal{position:fixed;inset:0;background:rgba(34,27,14,.42);z-index:70;display:flex;align-items:flex-start;justify-content:center;overflow-y:auto;padding:36px 16px;opacity:0;pointer-events:none;transition:opacity .22s var(--ei);backdrop-filter:blur(2px)}
.modal.open{opacity:1;pointer-events:auto}
.mbox{width:640px;max-width:100%;background:var(--card);border:1px solid var(--line);border-radius:13px;box-shadow:0 24px 70px rgba(40,30,10,.35);transform:translateY(14px) scale(.97);opacity:0;transition:transform .26s var(--eo),opacity .26s var(--eo)}
.modal.open .mbox{transform:none;opacity:1}
.mhead{display:flex;align-items:center;gap:10px;padding:16px 20px;border-bottom:1px solid var(--line)}
.mhead .t{font:800 15.5px/1.3 var(--serif)}.mhead .sp{flex:1}
.mbody{padding:18px 20px;max-height:70vh;overflow-y:auto}
.mfoot{display:flex;gap:10px;padding:14px 20px;border-top:1px solid var(--line)}
.mfoot .info{margin-right:auto;font-size:12px;color:var(--ink3);align-self:center;line-height:1.6}
.fl{font-size:12px;font-weight:800;color:var(--ink2);display:block;margin:12px 0 5px;letter-spacing:1px}
.fin{width:100%;padding:8.5px 12px;border:1px solid var(--line2);border-radius:8px;font-size:13px;background:var(--card);font-family:inherit;resize:vertical;transition:border-color .16s,box-shadow .16s}
.fin:focus{outline:0;border-color:var(--seal);box-shadow:0 0 0 3px var(--seal-soft)}
.modes{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.modec{border:1.5px solid var(--line);border-radius:10px;padding:12px;cursor:pointer;text-align:left;background:var(--card);transition:all .16s var(--ei)}
.modec:hover{border-color:var(--ink3);transform:translateY(-1px)}
.modec.sel{border-color:var(--seal);box-shadow:0 0 0 3px var(--seal-soft)}
.modec .mn{font:800 13px/1.3 var(--serif)}.modec .md{font-size:11px;color:var(--ink3);margin-top:3px}
/* ---- SKILL 编辑 / 终端 ---- */
.skl{display:flex;align-items:center;gap:12px;padding:10px 10px;border-bottom:1px solid var(--line);cursor:pointer;border-radius:8px;transition:background .15s}
.skl:hover{background:var(--card2)}.skl:last-child{border-bottom:0}
.skl.on{background:var(--seal-soft)}
.skl .fn{font-weight:700;font-size:13px}.skl .fu{font-size:11.5px;color:var(--ink3)}.skl .sp{flex:1}
.edbox{display:flex;flex-direction:column;border:1px solid var(--line);border-radius:10px;overflow:hidden}
.edbox textarea{width:100%;min-height:340px;border:0;outline:0;resize:vertical;padding:12px;font:12.5px/1.7 var(--mono);background:#fbf8ef}
.edbar{display:flex;gap:8px;align-items:center;padding:8px 12px;border-top:1px solid var(--line);background:var(--card2);flex-wrap:wrap}
.term,.logstrip{background:#26221a;border-radius:9px;padding:11px 14px;font:11.5px/1.8 var(--mono);color:#d6cfba;max-height:240px;overflow-y:auto;white-space:pre-wrap}
.chstat{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.cs{font-size:12px;padding:2px 8px;border-radius:5px;background:var(--card2);border:1px solid var(--line);color:var(--ink3)}
.cs.done{border-color:#c4ddc8;background:var(--ok-soft);color:var(--ok)}
.cs.reviewing{border-color:#e6d5a0;background:var(--warn-soft);color:var(--warn)}
.btns{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
/* ---- 流程卡 ---- */
.rowform{display:grid;grid-template-columns:110px 1fr;gap:9px 10px;align-items:center}
.rowform .rl{font-size:12.5px;color:var(--ink3);font-weight:600}
.rowform select,.rowform input[type=text],.rowform input[type=number]{padding:7px 11px;border:1px solid var(--line2);border-radius:8px;font-size:13px;background:var(--card);font-family:inherit;min-width:0}
.rowform select{width:auto;min-width:170px}
.rowform input[type=text]{width:100%}
.rowform .act{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.stepc{border:1px solid var(--line);border-radius:12px;padding:14px 16px;background:var(--card);margin-bottom:12px;box-shadow:var(--sh);transition:border-color .18s}
.stepc:hover{border-color:var(--line2)}
.stepc h5{font:800 13.5px/1.4 var(--serif);margin:0 0 4px;display:flex;gap:9px;align-items:center}
.stepc .num{width:22px;height:22px;border-radius:50%;background:var(--seal-soft);color:var(--seal);display:inline-flex;align-items:center;justify-content:center;font:800 11.5px var(--mono);flex-shrink:0;border:1px solid var(--seal-line)}
.stepc .sd{font-size:12px;color:var(--ink2);margin:0 0 10px;line-height:1.8}
.stepc .sd b{color:var(--ink)}
.guide{display:flex;gap:14px;flex-wrap:wrap;font-size:12.5px;color:var(--ink2);background:var(--gold-soft);border:1px dashed var(--gold-line);border-radius:10px;padding:10px 14px;margin-bottom:12px;line-height:1.8}
.guide b{color:var(--gold)}
/* ---- 阅读器 ---- */
.readwrap{display:flex;gap:12px;height:calc(100vh - 210px)}
.toc{width:300px;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow-y:auto;padding:8px;flex-shrink:0}
.toc-item{padding:8px 12px;border-radius:6px;cursor:pointer;font-size:13px;display:flex;gap:8px;align-items:baseline;color:var(--ink2);transition:background .15s,color .15s}
.toc-item:hover{background:var(--card2);color:var(--ink)}
.toc-item.on{background:var(--seal-soft);color:var(--seal-deep);font-weight:700}
.toc-item .no{color:var(--ink3);font-size:12px;min-width:30px;font-family:var(--mono)}
.toc-item .ld{flex:1;border-bottom:1px dotted var(--line2);transform:translateY(-3px)}
.reader{flex:1;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow-y:auto;padding:30px 40px;min-width:0}
.prose{font-size:17.5px;line-height:2.15;max-width:700px;white-space:pre-wrap;font-family:var(--serif);margin:0 auto;text-align:justify}
/* ---- 反馈 ---- */
.toast{position:fixed;right:18px;bottom:18px;z-index:120;background:#2a2419;color:#f5efdf;border-radius:11px;padding:12px 18px 12px 15px;font-size:13px;box-shadow:0 10px 30px rgba(20,15,5,.4);display:none;max-width:460px;border-left:4px solid var(--seal);transform:translateY(12px);opacity:0;transition:transform .28s var(--eo),opacity .28s var(--eo)}
.toast.show{display:block;transform:none;opacity:1}
.toast.ok{border-left-color:#7fb98a}.toast.err{border-left-color:#e06a5c}
.empty{color:var(--ink3);padding:46px 30px;text-align:center;background:var(--card);border:1.5px dashed var(--line2);border-radius:12px;grid-column:1/-1}
.empty .big{font:700 15px/1.6 var(--serif);color:var(--ink2);display:block;margin-bottom:6px}
.skel{border-radius:8px;background:linear-gradient(100deg,#eee7d4 40%,#f6f0e0 50%,#eee7d4 60%);background-size:200% 100%;animation:sk 1.3s infinite linear;height:52px;margin-bottom:8px}
@keyframes sk{to{background-position:-200% 0}}
@media(prefers-reduced-motion:reduce){.skel{animation:none}}
/* ---- 设定集编辑器 ---- */
.nm-card{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:10px;background:var(--card);box-shadow:var(--sh)}
.nm-head{display:flex;align-items:center;gap:10px;margin:16px 0 8px}
.nm-head b{font:800 13.5px var(--serif)}
.nm-head .hint{flex:1}
.nm-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px 10px}
.nm-grid .full{grid-column:1/-1}
.nm-lab{font-size:11px;color:var(--ink3);font-weight:700;display:block;margin-bottom:3px;letter-spacing:1px}
.nm-in{width:100%;padding:7px 10px;border:1px solid var(--line2);border-radius:7px;font-size:13px;background:var(--card);font-family:inherit}
.nm-in:focus{outline:0;border-color:var(--seal);box-shadow:0 0 0 3px var(--seal-soft)}
.nm-row{display:grid;grid-template-columns:64px 110px 1fr 1fr 34px;gap:8px;align-items:center;margin-bottom:8px}
.nm-del{border:0;background:none;color:var(--ink3);font-size:15px;padding:4px;transition:color .15s}
.nm-del:hover{color:var(--bad)}
@media(max-width:768px){.nm-grid{grid-template-columns:1fr}.nm-row{grid-template-columns:56px 1fr 34px;grid-template-areas:"ch when x" "ev ev x" "nt nt x"}.nm-row .r-ch{grid-area:ch}.nm-row .r-when{grid-area:when}.nm-row .r-ev{grid-area:ev}.nm-row .r-nt{grid-area:nt}.nm-row .nm-del{grid-area:x}}
/* ---- 产出列表行 ---- */
.outrow{display:flex;align-items:center;gap:12px;padding:10px;border-bottom:1px solid var(--line);cursor:pointer;transition:background .15s;border-radius:6px}
.outrow:hover{background:var(--card2)}
.outrow:last-child{border-bottom:0}
.outrow .om{font:700 13px var(--serif);flex-shrink:0}
/* ---- 验收台（终点操作台） ---- */
.rv-card{border:1px solid var(--line);border-radius:11px;background:var(--card);box-shadow:var(--sh);transition:transform .18s var(--ei),box-shadow .18s var(--ei),border-color .18s}
.rv-card:hover{transform:translateY(-2px);box-shadow:var(--sh-lift)}
.rv-head{display:flex;gap:12px;align-items:center;padding:13px 15px;cursor:pointer;user-select:none}
.rv-zi{width:38px;height:38px;border-radius:9px;display:flex;align-items:center;justify-content:center;font:700 16px/1 var(--serif);flex-shrink:0;border:1.5px solid}
.rv-zi.novel{color:var(--novel);border-color:var(--novel-line);background:var(--novel-soft)}
.rv-zi.media{color:var(--media);border-color:var(--media-line);background:var(--media-soft)}
.rv-zi.goods{color:var(--goods);border-color:var(--goods-line);background:var(--goods-soft)}
.rv-head .tt{font:800 14px/1.4 var(--serif);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rv-head .ss{font-size:12px;color:var(--ink2);margin-top:2px}
.rv-body{border-top:1px dashed var(--line2);padding:13px 15px}
.rv-chrow{display:flex;gap:6px;flex-wrap:wrap}
.rv-chip{border:1px solid var(--line2);background:var(--card);border-radius:99px;padding:4.5px 13px;font-size:12px;color:var(--ink2);transition:all .15s}
.rv-chip:hover{border-color:var(--ink3);color:var(--ink)}
.rv-chip.on{background:var(--seal-soft);border-color:var(--seal-line);color:var(--seal-deep);font-weight:700}
.rv-prev{margin-top:8px;background:var(--card2);border:1px solid var(--line);border-radius:8px;padding:10px 13px;min-height:46px;max-height:300px;overflow-y:auto}
.rv-prevtxt{font-size:12.5px;color:var(--ink2);line-height:1.85;white-space:pre-wrap;word-break:break-word}
.rv-acts{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;align-items:center}
.rv-thumb{width:132px;height:76px;object-fit:cover;border-radius:8px;border:1px solid var(--line);flex-shrink:0;background:var(--paper2)}
.rv-gwrap{display:flex;gap:12px;align-items:flex-start}
.rv-set{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
.rv-set .rl{font-size:12px;color:var(--ink3);font-weight:700}
.rv-set input[type=number]{width:92px;padding:7px 10px;border:1px solid var(--line2);border-radius:8px;font-size:14px;background:var(--card)}
.rv-set select{padding:7px 10px;border:1px solid var(--line2);border-radius:8px;font-size:13px;background:var(--card);max-width:200px}
.rv-dir{width:100%;margin-top:8px}
/* ============ 移动端适配（≤768px 底部导航 + 单列版面） ============ */
.bnav{display:none}
@media(max-width:768px){
 .side{display:none}
 .main{margin-left:0}
 .top{padding:0 14px;height:50px}
 .top h1{font-size:15px}
 .top .pill{display:none}
 .inbox-btn{padding:8px 12px;font-size:12.5px;min-height:36px}
 .seal-btn{padding:9px 18px;font-size:13.5px}
 .wrap{padding:14px 12px calc(24px + 92px)}
 .kpis{grid-template-columns:repeat(3,1fr);gap:8px}
 .kpi{padding:11px 12px}.kpi .v{font-size:19px}
 .repo-grid{grid-template-columns:1fr}
 table.tb{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch}
 .tb th,.tb td{white-space:nowrap}
 .tabs{overflow-x:auto;flex-wrap:nowrap;scrollbar-width:none}
 .tabs::-webkit-scrollbar{display:none}
 .tab{padding:8px 12px;white-space:nowrap}
 .rowform{grid-template-columns:1fr;gap:6px}
 .rowform select{width:100%;min-width:0}
 .modes{grid-template-columns:repeat(auto-fit,minmax(96px,1fr))}
 .fin,input,select,textarea{font-size:16px}
 .fin{padding:10px 12px}
 .btn{min-height:38px}
 .btn.sm{min-height:32px}
 .ch{padding:12px 14px 4px}
 .cb{padding:10px 14px 14px}
 .modal{padding:14px 8px}
 .mbox{width:100%}
 .mbody{padding:14px;max-height:62vh}
 .mfoot{flex-wrap:wrap}.mfoot .btn{flex:1;min-width:110px}
 .readwrap{flex-direction:column;height:calc(100vh - 150px);gap:8px}
 .toc{width:100%;max-height:130px}
 .reader{padding:18px}
 .prose{font-size:16px;line-height:2}
 .stepc{padding:12px 13px}
 .outrow{flex-wrap:wrap}
 .rv-item{flex-wrap:wrap}
 #bl-theme{width:100% !important}
 .toast{left:12px;right:12px;bottom:calc(88px + env(safe-area-inset-bottom));max-width:none}
 .bnav{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:60;background:var(--card);border-top:1px solid var(--line);box-shadow:0 -4px 18px rgba(64,52,22,.08);padding:5px 6px calc(5px + env(safe-area-inset-bottom));justify-content:space-around}
 .bn{position:relative;display:flex;flex-direction:column;align-items:center;gap:2px;border:0;background:none;font-size:10.5px;color:var(--ink2);padding:5px 8px;min-width:56px;border-radius:10px;transition:color .15s}
 .bn .zi{width:30px;height:30px;font:700 14px/1 var(--serif);border:1px solid var(--line2);background:var(--card);border-radius:8px;display:inline-flex;align-items:center;justify-content:center;color:var(--ink2);transition:all .15s}
 .bn.on{color:var(--seal-deep);font-weight:700}
 .bn.on .zi{border-color:var(--seal-line);color:var(--seal);background:var(--seal-soft)}
 .bn .cnt{position:absolute;top:-1px;right:4px;margin:0;padding:2px 6px;font-size:10px}
 .navsheet .nv{padding:11px 12px;font-size:14.5px}
 .navsheet .zi{width:28px;height:28px;font-size:13px}
 .navsheet .ng{padding:12px 10px 5px}
}
@media(max-width:480px){
 .kpis{grid-template-columns:repeat(2,1fr)}
 .modes{grid-template-columns:1fr}
}
</style>
</head>
<body>
<aside class="side">
 <div class="logo"><div class="mk">印</div><div><b>planB</b><span>内容变现平台</span></div></div>
 <nav class="nav">
  <div class="ng">今 日</div>
  <button class="nv on" data-v="dash"><span class="zi">览</span>工作台</button>
  <button class="nv" data-v="review" id="nv-review"><span class="zi">审</span>验收台<span class="cnt zero" id="nv-cnt">0</span></button>
  <div class="ng">内容线</div>
  <button class="nv" data-v="novel"><span class="zi">书</span>小说工厂</button>
  <button class="nv" data-v="media"><span class="zi">播</span>搬运引擎</button>
  <button class="nv" data-v="goods"><span class="zi">货</span>自动售货机</button>
  <button class="nv" data-v="bookline"><span class="zi">单</span>书单工厂</button>
  <div class="ng">变 现</div>
  <button class="nv" data-v="monetize"><span class="zi">帐</span>变现中心</button>
  <button class="nv" data-v="refline"><span class="zi">荐</span>拉新流水线</button>
  <button class="nv" data-v="ledger"><span class="zi">流</span>台账</button>
  <button class="nv" data-v="bot"><span class="zi">发</span>发货机器人</button>
  <div class="ng">底 座</div>
  <button class="nv" data-v="skillib"><span class="zi">术</span>SKILL 库</button>
  <button class="nv" data-v="tasks"><span class="zi">程</span>任务调度</button>
  <button class="nv" data-v="accts"><span class="zi">钥</span>账号 · 登录态</button>
 </nav>
 <div class="ft">机器生产 · 主编把关<br>novel · media · goods</div>
</aside>
<div class="main">
 <div class="top"><h1 id="pt">工作台</h1><div class="sp"></div>
  <button class="inbox-btn" onclick="nav('review')"><span>验收台</span><span class="n zero" id="ib-cnt">0</span></button>
  <span class="pill" id="tp1"><span class="dot g"></span>平台在线</span>
 </div>
 <div class="wrap">

 <!-- ============ 工作台 ============ -->
 <section class="view on" id="v-dash">
  <div class="card" style="margin-bottom:16px"><div class="cb" id="d-inbox">加载中…</div></div>
  <div class="kpis" id="dk"></div>
  <div class="card"><div class="ch"><span class="t">书稿进度</span><span class="sp"></span><button class="btn sm" onclick="nav('novel')">进入小说工厂</button></div>
   <div class="cb" style="padding-top:6px"><table class="tb"><thead><tr><th>书名</th><th>所处工序</th><th class="n">章节</th><th class="n">已归档</th></tr></thead><tbody id="dbooks"></tbody></table></div></div>
  <div style="height:14px"></div>
  <div class="card"><div class="ch"><span class="t">搬运与在售</span><span class="sp"></span><button class="btn sm" onclick="nav('media')">搬运引擎</button><button class="btn sm" onclick="nav('goods')">售货机</button></div>
   <div class="cb" style="padding-top:6px"><div id="dtasks" class="hint">加载中…</div><div class="hr"></div><div id="dledger" class="hint">加载中…</div></div></div>
 </section>

 <!-- ============ 验收台 ============ -->
 <section class="view" id="v-review">
  <div class="card"><div class="ch"><span class="t">验收台</span><span class="s">看一眼 · 改两笔 · 直接做完最后一步</span><span class="sp"></span>
   <button class="btn sm" onclick="refreshInbox(true).then(()=>renderReview())"><b style="margin-right:4px">↻</b>刷新</button></div>
   <div class="cb"><div id="rv-list"></div></div></div>
  <div class="card" style="margin-top:14px;display:none" id="rv-logcard"><div class="ch"><span class="t">出口任务日志</span><span class="sp"></span><span class="s" id="rv-run"></span></div>
   <div class="cb"><pre class="logstrip" id="rv-log" style="max-height:170px"></pre></div></div>
 </section>

 <!-- ============ 小说工厂 ============ -->
 <section class="view" id="v-novel">
  <div id="nv-list">
   <div class="card"><div class="ch"><span class="t">书架</span><span class="s">一本书 = 一条生产线</span><span class="sp"></span>
    <button class="btn sm pri" onclick="openModal('m-create')">＋ 新建书</button><button class="btn sm ghost" onclick="loadNList()">刷新</button></div>
    <div class="cb"><div class="repo-grid" id="n-repos"></div></div></div>
  </div>
  <div id="nv-pane" style="display:none">
   <div class="crumbs"><a onclick="exitN()">小说工厂</a><span class="sep">›</span><b class="code" id="nc-id"></b><span class="sub" id="nc-title"></span></div>
   <div class="tabs">
    <button class="tab on" data-t="works">书稿</button>
    <button class="tab" data-t="manual">设定集</button>
    <button class="tab" data-t="out">变现出口</button>
    <button class="tab" data-t="skill">SKILL 配置</button>
    <button class="tab" data-t="conf">参数</button>
   </div>
   <div class="tp on" data-t="works" id="nv-works"></div>
   <div class="tp" data-t="manual" id="nv-manual"></div>
   <div class="tp" data-t="out" id="nv-out"></div>
   <div class="tp" data-t="skill">
    <div class="card"><div class="ch"><span class="t">本书 SKILL 副本</span><span class="s" id="nsk-note"></span><span class="sp"></span>
     <button class="btn sm" onclick="nskillSync()">同步全局最新</button><button class="btn sm" onclick="nskillFollow()">恢复跟随全局</button></div>
     <div class="cb" style="padding-top:6px">
      <div id="nsk-list"></div>
      <div class="hr"></div>
      <div class="edbar" style="padding:0 0 8px;border:0;background:none"><b class="code" id="ned-file"></b><span class="hint" id="ned-badge"></span></div>
      <div class="edbox"><textarea id="ned" spellcheck="false"></textarea>
       <div class="edbar"><button class="btn sm pri" onclick="nskillSave()">保存</button><span class="hint">占位符 {xxx} 由流水线自动注入，误删会有警告</span><span style="flex:1"></span><span class="hint" id="ned-dirty"></span></div></div>
     </div></div>
   </div>
   <div class="tp" data-t="conf">
    <div class="card" style="max-width:660px"><div class="ch"><span class="t">写作参数</span><span class="s">只读速览</span></div>
     <div class="cb">
      <div class="kv" id="nconf-kv"></div><div class="hr"></div>
      <span class="hint">完整参数（LLM / 邮箱 / IMAP）在「账号 · 登录态」版面统一管理</span>
     </div></div>
   </div>
  </div>
 </section>

 <!-- ============ 搬运引擎 ============ -->
 <section class="view" id="v-media">
  <div id="mv-list">
   <div class="card"><div class="ch"><span class="t">采集仓库</span><span class="s">一个主题 = 一个仓库，喂关键词自动采集</span><span class="sp"></span>
    <button class="btn sm pri" onclick="openMNew()">＋ 新建仓库</button></div>
    <div class="cb"><div class="repo-grid" id="m-repos"></div></div></div>
  </div>
  <div id="mv-pane" style="display:none">
   <div class="crumbs"><a onclick="exitM()">搬运引擎</a><span class="sep">›</span><b class="code" id="mc-id"></b><span class="sub" id="mc-title"></span></div>
   <div class="tabs">
    <button class="tab on" data-t="works">作品列表</button>
    <button class="tab" data-t="skill">SKILL 配置</button>
    <button class="tab" data-t="conf">仓库信息</button>
   </div>
   <div class="tp on" data-t="works">
    <div class="card"><div class="ch"><span class="t">作品</span>
     <select id="mw-state" style="padding:4px 8px;border:1px solid var(--line2);border-radius:6px;background:var(--card)"><option value="">全部状态</option></select>
     <span class="sp"></span><button class="btn sm pri" onclick="openCollect()">采集一批</button></div>
     <div class="cb"><div class="wlist" id="mw-list"></div><div class="pgbar" id="mw-pg"></div></div></div>
   </div>
   <div class="tp" data-t="skill">
    <div class="card"><div class="ch"><span class="t">仓库 SKILL 副本</span><span class="s" id="msk-note"></span><span class="sp"></span>
     <button class="btn sm" onclick="mskillSync()">同步全局最新</button><button class="btn sm" onclick="mskillFollow()">恢复跟随全局</button></div>
     <div class="cb" style="padding-top:6px">
      <div id="msk-list"></div><div class="hr"></div>
      <div class="edbar" style="padding:0 0 8px;border:0;background:none"><b class="code" id="med-file"></b></div>
      <div class="edbox"><textarea id="med" spellcheck="false"></textarea>
       <div class="edbar"><button class="btn sm pri" onclick="mskillSave()">保存</button></div></div>
     </div></div>
   </div>
   <div class="tp" data-t="conf">
    <div class="card" style="max-width:660px"><div class="ch"><span class="t">仓库信息</span></div>
     <div class="cb"><div class="kv" id="mconf-kv"></div><div class="hr"></div>
      <button class="btn red sm" onclick="delMRepo()">删除仓库</button><span class="hint" style="margin-left:8px">仓库参数由创建时设定；换主题请新建仓库</span></div></div>
   </div>
  </div>
 </section>

 <!-- ============ 自动售货机 ============ -->
 <section class="view" id="v-goods">
  <div id="gv-list">
   <div class="card"><div class="ch"><span class="t">货柜</span><span class="s">一类货源 = 一个货柜</span><span class="sp"></span>
    <button class="btn sm pri" onclick="openGNew()">＋ 新建货柜</button></div>
    <div class="cb"><div class="repo-grid" id="g-repos"></div></div></div>
  </div>
  <div id="gv-pane" style="display:none">
   <div class="crumbs"><a onclick="exitG()">自动售货机</a><span class="sep">›</span><b class="code" id="gc-id"></b><span class="sub" id="gc-title"></span></div>
   <div class="tabs">
    <button class="tab on" data-t="works">货物列表</button>
    <button class="tab" data-t="skill">SKILL 配置</button>
    <button class="tab" data-t="conf">货柜信息</button>
   </div>
   <div class="tp on" data-t="works">
    <div class="card"><div class="ch"><span class="t">货物</span>
     <select id="gw-state" style="padding:4px 8px;border:1px solid var(--line2);border-radius:6px;background:var(--card)"><option value="">全部状态</option></select>
     <span class="sp"></span><button class="btn sm pri" onclick="openSelfgen()">✨ AI 自产一批</button><button class="btn sm" onclick="gAction({action:'orders-scan'})">扫一遍订单</button></div>
     <div class="cb"><div class="wlist" id="gw-list"></div><div class="pgbar" id="gw-pg"></div></div></div>
   </div>
   <div class="tp" data-t="skill">
    <div class="card"><div class="ch"><span class="t">货柜 SKILL 副本</span><span class="s" id="gsk-note"></span><span class="sp"></span>
     <button class="btn sm" onclick="gskillSync()">同步全局最新</button><button class="btn sm" onclick="gskillFollow()">恢复跟随全局</button></div>
     <div class="cb" style="padding-top:6px">
      <div id="gsk-list"></div><div class="hr"></div>
      <div class="edbar" style="padding:0 0 8px;border:0;background:none"><b class="code" id="ged-file"></b></div>
      <div class="edbox"><textarea id="ged" spellcheck="false"></textarea>
       <div class="edbar"><button class="btn sm pri" onclick="gskillSave()">保存</button></div></div>
     </div></div>
   </div>
   <div class="tp" data-t="conf">
    <div class="card" style="max-width:660px"><div class="ch"><span class="t">货柜信息</span></div>
     <div class="cb"><div class="kv" id="gconf-kv"></div><div class="hr"></div>
      <button class="btn red sm" onclick="delGRepo()">删除货柜</button></div></div>
   </div>
  </div>
 </section>

 <!-- ============ 书单工厂 ============ -->
 <section class="view" id="v-bookline">
  <div class="card"><div class="ch"><span class="t">书单工厂</span><span class="s">选题 → 书单卡片 → 卡点视频 → 挂车佣金</span><span class="sp"></span>
    <span style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><input type="text" id="bl-theme" placeholder="书单主题，如：内耗自救" style="padding:7px 11px;border:1px solid var(--line2);border-radius:8px;font-size:13px;background:var(--card);width:200px"><select id="bl-n" style="padding:7px 11px;border:1px solid var(--line2);border-radius:8px;font-size:13px;background:var(--card)"><option value="5">5 本</option><option value="7">7 本</option><option value="10">10 本</option></select><button class="btn sm pri" onclick="blGen()">＋ 出书单</button></span></div>
   <div class="cb">
    <div class="guide"><span><b>怎么用</b> 填主题 → 出书单（卡片自动排好）→ 点「出卡点视频」→ 成片发抖音/小红书 → 抖音挂车，佣金 30–50%</span></div>
    <div class="kpis" id="bl-kpi"></div>
    <div class="repo-grid" id="bl-works"></div>
   </div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">车间日志</span><span class="sp"></span><span class="s" id="bl-run"></span></div>
   <div class="cb"><pre class="logstrip" id="bl-log" style="max-height:180px"></pre></div></div>
 </section>

 <!-- ============ 拉新流水线 ============ -->
 <section class="view" id="v-refline">
  <div class="card"><div class="ch"><span class="t">拉新流水线</span><span class="s">把发货/引流链接自动换成带佣链接</span></div>
   <div class="cb">
    <div class="guide"><span><b>怎么用</b> 夸克 App 加入拉新计划 → 联盟后台生成带佣链接 → 填进下表保存。之后发货、引流自动带佣，不用手动换</span></div>
    <div class="kpis" id="rl-kpi"></div>
    <div class="hr"></div>
    <b style="font:800 13px var(--serif)">通道</b>
    <div class="repo-grid" id="rl-channels" style="margin-top:8px"></div>
    <div class="hr"></div>
    <b style="font:800 13px var(--serif)">带佣链接登记表</b>
    <div class="hint" style="margin:4px 0 8px">在联盟后台生成带佣链接后，粘贴到对应行保存即生效</div>
    <div id="rl-links"></div>
    <div class="btns" style="margin-top:8px"><button class="btn sm pri" onclick="rlSave()">保存登记表</button></div>
    <details style="margin-top:10px;font-size:12.5px;color:var(--ink2)"><summary><b>夸克拉新开通指引（一次性，约 10 分钟）</b></summary>
     <div style="padding:8px 4px;line-height:1.9">1. 打开夸克 App → 网盘 → 分享页找「拉新 / 赚钱」入口，实名加入官方计划<br>2. 把分享码生成带佣链接<br>3. 粘贴到上表对应行（匹配键已预置好）<br>4. 保存后，货物发货和引流链接自动带佣；佣金以联盟后台结算为准</div></details>
   </div></div>
 </section>

 <!-- ============ 变现中心 ============ -->
 <section class="view" id="v-monetize">
  <div class="card"><div class="ch"><span class="t">变现中心</span><span class="s">各流水线的产出与进账 · 只读汇总，操作回各内容线</span><span class="sp"></span>
   <button class="btn sm" onclick="mRefresh()">刷新</button></div>
   <div class="cb"><div class="kpis" id="mo-kpi"></div></div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">小说工厂 · 出口产出</span><span class="s">在书的「变现出口」页触发</span></div>
   <div class="cb"><div id="mo-novel"></div></div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">书单工厂 · 产出</span></div>
   <div class="cb"><div id="mo-book"></div></div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">货物流水线 · 商品台账</span><span class="s">选品 → 打包 → 审核 → 上架</span></div>
   <div class="cb"><div id="mo-goods"></div></div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">拉新流水线 · 引用统计</span></div>
   <div class="cb"><div id="mo-ref"></div></div></div>
 </section>

 <!-- ============ SKILL 库 ============ -->
 <section class="view" id="v-skillib">
  <div class="card"><div class="ch"><span class="t">全局 SKILL 库</span><span class="s">skills/ 目录 · 每条流水线的大脑 · 各线副本优先于全局</span></div>
   <div class="cb" style="padding-top:6px" id="slib"></div></div>
 </section>

 <!-- ============ 任务调度 ============ -->
 <section class="view" id="v-tasks">
  <div class="card"><div class="ch"><span class="t">任务队列</span><span class="s">采集 / 改写 / 发布，机器自己排队干</span></div>
   <div class="cb" style="padding-top:6px"><div id="tk-queue" class="hint">加载中…</div></div></div>
  <div style="height:14px"></div>
  <div class="card"><div class="ch"><span class="t">定时采集</span><span class="s">搬运仓库的闹钟</span></div>
   <div class="cb" style="padding-top:6px"><table class="tb"><thead><tr><th>仓库</th><th>关键词</th><th>频率</th><th>时间</th><th class="n">每轮条数</th></tr></thead><tbody id="tk-sched"></tbody></table></div></div>
  <div style="height:14px"></div>
  <div class="card"><div class="ch"><span class="t">常驻服务</span></div>
   <div class="cb" style="font-size:12.5px;color:var(--ink2);line-height:2.1">
    <div><span class="dot g"></span> 发货机器人 · 每 2 分钟扫一遍订单，买家付款自动发货</div>
    <div><span class="dot g"></span> 平台配置台 · 就是你现在看的这个页面</div>
   </div></div>
 </section>

 <!-- ============ 账号 ============ -->
 <section class="view" id="v-accts">
  <div class="card"><div class="ch"><span class="t">账号与外部依赖</span><span class="s">平台用到的钥匙都在这把环上</span></div>
   <div class="cb" style="padding-top:6px"><table class="tb"><thead><tr><th>依赖</th><th>状态</th><th>说明</th></tr></thead><tbody id="ac-body"></tbody></table></div></div>
  <div style="height:14px"></div>
  <div class="card" style="max-width:760px"><div class="ch"><span class="t">配置编辑</span><span class="s">保存即生效（写入 config.json）</span></div>
   <div class="cb">
    <b style="font:800 13px var(--serif)">AI 接口（LLM）</b>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px">
     <div><label class="fl" style="margin-top:0">接口地址 base_url</label><input class="fin" id="cf-lurl"></div>
     <div><label class="fl" style="margin-top:0">模型 model</label><input class="fin" id="cf-lmodel"></div>
     <div><label class="fl">api_key（留空 = 不改）</label><input class="fin" id="cf-lkey" type="password" placeholder="••••"></div>
     <div><label class="fl">temperature</label><input class="fin" id="cf-ltemp"></div>
    </div>
    <div class="hr"></div><b style="font:800 13px var(--serif)">审核邮箱（发件 SMTP）</b>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px">
     <div><label class="fl" style="margin-top:0">smtp_host</label><input class="fin" id="cf-ehost" placeholder="smtp.qq.com"></div>
     <div><label class="fl" style="margin-top:0">smtp_port</label><input class="fin" id="cf-eport" placeholder="465"></div>
     <div><label class="fl">发件邮箱</label><input class="fin" id="cf-euser"></div>
     <div><label class="fl">授权码</label><input class="fin" id="cf-ecode" type="password" placeholder="留空 = 不改"></div>
     <div><label class="fl">收件邮箱</label><input class="fin" id="cf-eto"></div>
    </div>
    <div class="hr"></div><b style="font:800 13px var(--serif)">邮件回执（收件 IMAP）</b>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px">
     <div><label class="fl" style="margin-top:0">host</label><input class="fin" id="cf-ihost" placeholder="imap.qq.com"></div>
     <div><label class="fl" style="margin-top:0">port</label><input class="fin" id="cf-iport" placeholder="993"></div>
     <div><label class="fl">user</label><input class="fin" id="cf-iuser"></div>
     <div><label class="fl">auth_code</label><input class="fin" id="cf-icode" type="password" placeholder="留空 = 不改"></div>
    </div>
    <div class="hr"></div><b style="font:800 13px var(--serif)">小红书发布方式</b>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px">
     <div><select class="fin" id="cf-xhs"><option value="false">本机发布代理（推荐）</option><option value="true">服务器 Playwright</option></select></div>
    </div>
    <p style="margin-top:16px"><button class="btn pri" onclick="saveAccts()">保存配置</button></p>
   </div></div>
 </section>

 <!-- ============ 台账 ============ -->
 <section class="view" id="v-ledger">
  <div class="card"><div class="ch"><span class="t">收支台账</span><span class="s" id="lg-sum"></span></div>
   <div class="cb" style="padding-top:6px">
    <table class="tb"><thead><tr><th>时间</th><th>类型</th><th>事项</th><th class="n">金额</th></tr></thead><tbody id="lg-body"></tbody></table></div></div>
  <div style="height:14px"></div>
  <div class="card"><div class="ch"><span class="t">自动发货记录</span><span class="s">买家付款后机器人经手的每一单</span></div>
   <div class="cb" style="padding-top:6px"><div id="lg-deliv" class="hint">加载中…</div></div></div>
 </section>

 <!-- ============ 发货机器人 ============ -->
 <section class="view" id="v-bot">
  <div class="card"><div class="ch"><span class="t">发货机器人</span><span class="s">买家付款自动发货 · 买家咨询自动回复 · 服务器 24h 常驻</span><span class="sp"></span>
   <span class="pill" id="bot-svc"><span class="dot y"></span>读取中…</span></div>
   <div class="cb">
    <div class="guide"><span><b>怎么用</b> 货在验收台上架后自动出现在下面；填好发货内容和自动回复话术保存即可，机器人下一轮自动生效</span></div>
    <div id="bot-goods"></div>
   </div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">最近发货</span><span class="s">付款 → 发内容 → 确认发货，全自动</span></div>
   <div class="cb" id="bot-deliv"></div></div>
  <div class="card" style="margin-top:14px"><div class="ch"><span class="t">机器人日志</span><span class="sp"></span><button class="btn sm ghost" onclick="loadBot()">刷新</button></div>
   <div class="cb"><pre class="logstrip" id="bot-log" style="max-height:220px">暂无日志</pre></div></div>
 </section>

 </div>
</div>

<!-- ============ 弹层 ============ -->
<div class="modal" id="m-odetail"><div class="mbox" style="width:880px">
 <div class="mhead"><span class="t" id="od-title">产物详情</span><span class="tag" id="od-kind"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-odetail')">✕ 关闭</button></div>
 <div class="mbody" id="od-body"></div>
</div></div>

<div class="modal" id="m-create"><div class="mbox">
 <div class="mhead"><span class="t">新建书</span><span class="tag v">全局 SKILL 会复制一份给本书</span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-create')">✕ 关闭</button></div>
 <div class="mbody">
  <label class="fl" style="margin-top:0">书名</label><input class="fin" id="c-title" placeholder="例：长安快递铺">
  <label class="fl">怎么开工</label>
  <div class="modes" id="c-modes">
   <button class="modec sel" data-m="generate"><div class="mn">AI 生成</div><div class="md">给一句话创意就行</div></button>
   <button class="modec" data-m="provide"><div class="mn">我提供大纲</div><div class="md">粘贴前三章大纲</div></button>
   <button class="modec" data-m="optimize"><div class="mn">优化我的草稿</div><div class="md">AI 补设定、修节奏</div></button>
  </div>
  <label class="fl" id="c-seed-l">创意</label>
  <textarea class="fin" id="c-seed" rows="3" placeholder="一句话创意：现代快递员穿越盛唐长安…"></textarea>
  <label class="fl">每批章数</label><select class="fin" id="c-batch" style="max-width:200px"><option>3</option><option>5</option></select>
 </div>
 <div class="mfoot"><span class="info">创建后自动跑：设定 → 前三章（写→评→改）→ 去AI味 → 送验收台等你</span>
  <button class="btn pri" onclick="submitCreate()">开工</button></div>
</div></div>

<div class="modal" id="m-dir"><div class="mbox">
 <div class="mhead"><span class="t">给下一批指路</span><span class="tag v" id="d-book"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-dir')">✕ 关闭</button></div>
 <div class="mbody">
  <div class="hint" style="margin-bottom:8px">前情提要（机器续写靠它，不用改）</div>
  <pre id="d-digest" style="max-height:220px;overflow:auto;background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:12px;font:12px/1.7 var(--mono);white-space:pre-wrap"></pre>
  <label class="fl">下一批剧情走向（大白话，几句话就够）</label>
  <textarea class="fin" id="d-text" rows="3" placeholder="例如：林默查明真相，沈青背叛组织帮他，结尾两人在钟楼被围堵"></textarea>
  <label class="fl">本批章数（留空 = 默认）</label><input class="fin" id="d-n" style="max-width:140px">
 </div>
 <div class="mfoot"><button class="btn pri" onclick="submitDirection()">按这个走向写</button></div>
</div></div>

<div class="modal" id="m-regen"><div class="mbox">
 <div class="mhead"><span class="t">重写本章</span><span class="tag v" id="rg-tag"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-regen')">✕ 关闭</button></div>
 <div class="mbody">
  <label class="fl" style="margin-top:0">重写要求（说人话，越具体越好）</label>
  <textarea class="fin" id="rg-text" rows="4" placeholder="例：开头接上一章结尾，打斗提前，删内心戏"></textarea>
 </div>
 <div class="mfoot"><button class="btn pri" onclick="submitRegen()">提交重写</button></div>
</div></div>

<div class="modal" id="m-mnew"><div class="mbox">
 <div class="mhead"><span class="t">新建采集仓库</span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-mnew')">✕ 关闭</button></div>
 <div class="mbody">
  <label class="fl" style="margin-top:0">仓库名（给自己看的）</label><input class="fin" id="mn-title" placeholder="例：猫咪狗狗">
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:14px">
   <div><label class="fl">来源</label><select class="fin" id="mn-src"><option>youtube</option><option>bilibili</option></select></div>
   <div><label class="fl">关键词</label><input class="fin" id="mn-kw" placeholder="cute cats and dogs"></div>
  </div>
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:14px">
   <div><label class="fl">每次采集</label><select class="fin" id="mn-n"><option>1</option><option>3</option><option selected>5</option></select></div>
   <div><label class="fl">调度</label><select class="fin" id="mn-sched"><option>手动</option><option>每日定时</option></select></div>
  </div>
 </div>
 <div class="mfoot"><span class="info">仓库建好后随时可来一批采集，定时仓库到点自己跑</span><button class="btn pri" onclick="submitMNew()">创建仓库</button></div>
</div></div>

<div class="modal" id="m-gnew"><div class="mbox">
 <div class="mhead"><span class="t">新建货柜</span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-gnew')">✕ 关闭</button></div>
 <div class="mbody">
  <label class="fl" style="margin-top:0">货柜名（给自己看的）</label><input class="fin" id="gn-title" placeholder="例：考研资料">
  <label class="fl">货源通道</label>
  <div class="modes" id="gn-modes">
   <button class="modec sel" data-m="selfgen"><div class="mn">AI 自产</div><div class="md">测试题 / 模拟卷 / 模板</div></button>
   <button class="modec" data-m="purchase"><div class="mn">授权采购</div><div class="md">闲鱼采购登记 + 凭证</div></button>
  </div>
 </div>
 <div class="mfoot"><span class="info">AI 自产：点「AI 自产一批」，几分钟后货就打包好等上架</span><button class="btn pri" onclick="submitGNew()">创建货柜</button></div>
</div></div>

<div class="modal" id="m-collect"><div class="mbox">
 <div class="mhead"><span class="t">采集一批</span><span class="tag o" id="col-repo"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-collect')">✕ 关闭</button></div>
 <div class="mbody">
  <label class="fl" style="margin-top:0">关键词（留空用仓库默认）</label><input class="fin" id="col-kw">
  <label class="fl">条数</label><select class="fin" id="col-n" style="max-width:140px"><option>1</option><option>3</option><option selected>5</option></select>
 </div>
 <div class="mfoot"><span class="info">采集 → AI 改写重制 → 送验收台</span><button class="btn pri" onclick="submitCollect()">开始采集</button></div>
</div></div>

<div class="modal" id="m-selfgen"><div class="mbox">
 <div class="mhead"><span class="t">AI 自产一批</span><span class="tag t" id="sg-repo"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-selfgen')">✕ 关闭</button></div>
 <div class="mbody">
  <label class="fl" style="margin-top:0">主题</label><input class="fin" id="sg-topic" placeholder="例：MBTI 式人格测试">
  <label class="fl">数量</label><select class="fin" id="sg-n" style="max-width:140px"><option>1</option><option selected>3</option><option>5</option></select>
 </div>
 <div class="mfoot"><span class="info">出题 → 打包定价 → 引流笔记 → 待上架</span><button class="btn pri" onclick="submitSelfgen()">生成</button></div>
</div></div>

<div class="modal" id="m-read" style="padding:20px 16px"><div class="mbox" style="width:1100px;height:92vh;display:flex;flex-direction:column">
 <div class="mhead"><span class="t" id="rd-title"></span><span class="tag v" id="rd-stage"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-read')">✕ 关闭</button></div>
 <div style="flex:1;overflow:hidden;padding:14px 20px 20px"><div class="readwrap">
  <div class="toc" id="rd-toc"></div>
  <div class="reader" id="rd-body"><div class="hint">← 从目录选一章开始读</div></div>
 </div></div>
</div></div>

<div class="modal" id="m-work"><div class="mbox">
 <div class="mhead"><span class="t" id="wk-title"></span><span id="wk-tag"></span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-work')">✕ 关闭</button></div>
 <div class="mbody" id="wk-body"></div>
 <div class="mfoot" id="wk-foot"></div>
</div></div>

<!-- 移动端底部导航 -->
<nav class="bnav">
 <button class="bn on" data-v="dash"><span class="zi">览</span>工作台</button>
 <button class="bn" data-v="review"><span class="zi">审</span>验收台<span class="cnt zero" id="bb-cnt">0</span></button>
 <button class="bn" data-v="novel"><span class="zi">书</span>小说</button>
 <button class="bn" data-v="media"><span class="zi">播</span>搬运</button>
 <button class="bn" onclick="openModal('m-nav')"><span class="zi">⋯</span>更多</button>
</nav>

<!-- 全部版面抽屉（移动端「更多」） -->
<div class="modal" id="m-nav"><div class="mbox navsheet" style="width:420px">
 <div class="mhead"><span class="t">全部版面</span><span class="sp"></span><button class="btn sm ghost" onclick="closeModal('m-nav')">✕ 关闭</button></div>
 <div class="mbody" style="max-height:60vh">
  <div class="ng" style="padding-top:2px">今 日</div>
  <button class="nv" data-v="dash"><span class="zi">览</span>工作台</button>
  <button class="nv" data-v="review"><span class="zi">审</span>验收台</button>
  <div class="ng">内容线</div>
  <button class="nv" data-v="novel"><span class="zi">书</span>小说工厂</button>
  <button class="nv" data-v="media"><span class="zi">播</span>搬运引擎</button>
  <button class="nv" data-v="goods"><span class="zi">货</span>自动售货机</button>
  <button class="nv" data-v="bookline"><span class="zi">单</span>书单工厂</button>
  <div class="ng">变 现</div>
  <button class="nv" data-v="monetize"><span class="zi">帐</span>变现中心</button>
  <button class="nv" data-v="refline"><span class="zi">荐</span>拉新流水线</button>
  <button class="nv" data-v="ledger"><span class="zi">流</span>台账</button>
  <button class="nv" data-v="bot"><span class="zi">发</span>发货机器人</button>
  <div class="ng">底 座</div>
  <button class="nv" data-v="skillib"><span class="zi">术</span>SKILL 库</button>
  <button class="nv" data-v="tasks"><span class="zi">程</span>任务调度</button>
  <button class="nv" data-v="accts"><span class="zi">钥</span>账号 · 登录态</button>
 </div>
</div></div>

<div class="toast" id="toast"></div>
<script>
/* ============ 基础工具 ============ */
const $=s=>document.querySelector(s),$$=s=>Array.from(document.querySelectorAll(s));
const api=(u,m,b)=>fetch(u,{method:m||'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined}).then(r=>r.json());
const esc=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const gv=id=>{const e=document.getElementById(id);return e?e.value.trim():''};
function toast(t,type){const el=$('#toast');if(!el)return;el.textContent=t;el.className='toast show'+(type?' '+type:'');clearTimeout(el._t);el._t=setTimeout(()=>el.classList.remove('show'),2800)}
function openModal(id){const m=document.getElementById(id);if(m)m.classList.add('open')}
function closeModal(id){const m=document.getElementById(id);if(m)m.classList.remove('open')}
document.addEventListener('keydown',e=>{if(e.key==='Escape')$$('.modal.open').forEach(m=>m.classList.remove('open'))});
$$('.modal').forEach(m=>m.addEventListener('mousedown',e=>{if(e.target===m)m.classList.remove('open')}));
/* 列表逐项浮入 */
function stag(box){if(!box)return;Array.from(box.children).forEach((el,i)=>{if(el.classList.contains('skel'))return;el.classList.add('rise');el.style.animationDelay=Math.min(i*26,340)+'ms'})}
function skel(box,n){if(box)box.innerHTML=Array.from({length:n||3}).map(()=>'<div class="skel"></div>').join('')}
/* 分页 */
const PGS={};
function drawPG(barSel,key,total,per,redraw){const bar=$(barSel);if(!bar)return;
 const pages=Math.max(1,Math.ceil(total/per));if((PGS[key]||1)>pages)PGS[key]=pages;PGS[key]=PGS[key]||1;
 bar.innerHTML='';const mk=(t,d,f,on)=>{const b=document.createElement('button');b.className='pgn'+(on?' on':'');b.textContent=t;b.disabled=!!d;b.onclick=f;return b};
 bar.appendChild(mk('‹',PGS[key]===1,()=>{PGS[key]--;redraw()}));
 for(let p=1;p<=pages;p++)bar.appendChild(mk(String(p),false,()=>{PGS[key]=p;redraw()},p===PGS[key]));
 bar.appendChild(mk('›',PGS[key]===pages,()=>{PGS[key]++;redraw()}));
 const i=document.createElement('span');i.className='pginfo';i.textContent='共 '+total+' 条';bar.appendChild(i)}
/* 状态字典：机器状态 → 人话 */
const STAGE_TXT={seed_pending:'种子生成中',seed_review:'前三章待确认',awaiting_direction:'待提供下批走向',batch_planning:'章纲规划中',writing:'写作中',deai:'去AI味',email:'推送邮件',awaiting_confirm:'本批待确认',archived:'已完结'};
const ACTIVE=['seed_pending','seed_review','awaiting_direction','batch_planning','writing','deai','email','awaiting_confirm'];
const MEDIA_TXT={collected:'已采集',ready_review:'待验收',approved:'已放行',queued:'排队发布',publishing:'发布中',ready_publish_manual:'待手动发布',published:'已发布',rejected:'已淘汰',collect_failed:'采集失败'};
const GOODS_TXT={sourced:'已选品',vetted:'已评估',productized:'已打包',reviewed:'待上架',listed:'已上架',selling:'在售',fulfilled:'已售出',blocked:'已冻结'};
const mTag=s=>s==='published'||s==='listed'||s==='selling'||s==='fulfilled'?'g':(s==='ready_review'||s==='reviewed'||s==='ready_publish_manual'||s==='queued'||s==='publishing')?'w':(s==='collect_failed'||s==='rejected'||s==='blocked')?'r':'';
const mState=s=>MEDIA_TXT[s]||s, gState=s=>GOODS_TXT[s]||s;
const TITLES={dash:'工作台',review:'验收台',novel:'小说工厂',media:'搬运引擎',goods:'自动售货机',bookline:'书单工厂',refline:'拉新流水线',monetize:'变现中心',skillib:'SKILL 库',tasks:'任务调度',accts:'账号 · 登录态',ledger:'台账',bot:'发货机器人'};
function nav(v){$$('.nv').forEach(x=>x.classList.toggle('on',x.dataset.v===v));
 $$('.bn[data-v]').forEach(x=>x.classList.toggle('on',x.dataset.v===v));
 closeModal('m-nav');
 $$('.view').forEach(x=>x.classList.remove('on'));$('#v-'+v).classList.add('on');
 $('#pt').textContent=TITLES[v]||v;window.scrollTo({top:0,behavior:'smooth'});
 if(v==='dash')loadDash();if(v==='review')renderReview();if(v==='skillib')loadSlib();if(v==='ledger')loadLedger();if(v==='bot')loadBot();
 if(v==='tasks')loadTasks();if(v==='accts')loadAccts();
 if(v==='bookline')loadBookline();if(v==='refline')loadRefline();
 if(v==='monetize')loadMonetize()}
$$('.nv').forEach(b=>b.onclick=()=>nav(b.dataset.v));
$$('.bn[data-v]').forEach(b=>b.onclick=()=>nav(b.dataset.v));
$$('.tabs').forEach(tb=>tb.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{
 const box=tb.parentElement;box.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
 box.querySelectorAll('.tp').forEach(p=>p.classList.toggle('on',p.dataset.t===t.dataset.t));t.classList.add('on')}));

/* ============ 验收台：全平台待办聚合 + 终点操作 ============ */
let _INBOX={t:0,items:[],archived:[]};
async function refreshInbox(force){
 const now=Date.now();
 if(!force&&now-_INBOX.t<8000)return _INBOX.items;
 const [b,m,g]=await Promise.all([
  api('/api/books').catch(()=>({books:[]})),
  api('/api/media/list?state=ready_review').catch(()=>({works:[]})),
  api('/api/goods/list?state=reviewed').catch(()=>({works:[]}))]);
 const items=[];
 (b.books||[]).forEach(x=>{
  if(x.stage==='seed_review')items.push({line:'novel',key:'n:'+x.book_id,stage:x.stage,book:x,title:'《'+x.title+'》',sub:'前三章写好了，等主编过目'});
  else if(x.stage==='awaiting_confirm')items.push({line:'novel',key:'n:'+x.book_id,stage:x.stage,book:x,title:'《'+x.title+'》',sub:'本批 '+((x.chapters||[]).filter(c=>!c.archived).length||1)+' 章写好了，待确认归档'});
  else if(x.stage==='awaiting_direction')items.push({line:'novel',key:'n:'+x.book_id,stage:x.stage,book:x,title:'《'+x.title+'》',sub:'下一批剧情等你指路'});});
 (m.works||[]).slice(0,30).forEach(w=>items.push({line:'media',key:'m:'+w.work_id,work:w,title:w.title||w.work_id,sub:'搬运改写完，待验收放行'}));
 (g.works||[]).slice(0,30).forEach(w=>items.push({line:'goods',key:'g:'+w.id,work:w,title:w.title||w.topic||w.id,sub:'货已打包定价，待确认上架'}));
 _INBOX={t:now,items,archived:(b.books||[]).filter(x=>x.stage==='archived')};updateBadges(items.length);
 return items}
function updateBadges(n){['nv-cnt','ib-cnt','bb-cnt'].forEach(id=>{const el=document.getElementById(id);if(el){el.textContent=n>99?'99+':n;el.classList.toggle('zero',!n)}})}
const RV_EXP={},RV_DATA={};let RV_CH={};
const LINE_ZI={novel:'书',media:'播',goods:'货'};
const LINE_TXT={novel:'小说工厂',media:'搬运引擎',goods:'自动售货机'};
const LINE_CLS={novel:'v',media:'o',goods:'t'};
const kid=k=>String(k).replace(/:/g,'_');
function rvFind(key){return _INBOX.items.find(x=>x.key===key)}
async function renderReview(){
 const box=$('#rv-list');skel(box,3);
 const items=await refreshInbox(true);
 const archived=_INBOX.archived||[];
 if(!items.length&&!archived.length){box.innerHTML='<div class="empty"><span class="big">现在没有等你拍板的事</span>机器都在安静干活。有产出会自动送到这里。</div>';return}
 let h='<div style="display:flex;flex-direction:column;gap:10px">';
 items.forEach((it,i)=>{const exp=!!RV_EXP[it.key];
  h+='<div class="rv-card rise" style="animation-delay:'+Math.min(i*26,340)+'ms">'+
  '<div class="rv-head" data-k="'+esc(it.key)+'">'+
  '<div class="rv-zi '+it.line+'">'+LINE_ZI[it.line]+'</div>'+
  '<div style="min-width:0;flex:1"><div class="tt">'+esc(it.title)+'</div><div class="ss">'+esc(it.sub)+'</div></div>'+
  '<span class="tag '+LINE_CLS[it.line]+'">'+LINE_TXT[it.line]+'</span>'+
  '<button class="btn sm ghost" tabindex="-1">'+(exp?'收起 ▴':'展开 ▾')+'</button></div>'+
  (exp?'<div class="rv-body" id="rvb-'+kid(it.key)+'"><div class="skel"></div></div>':'')+
  '</div>'});
 h+='</div>';
 if(archived.length){
  h+='<div class="hr"></div><div style="font:800 12px var(--serif);color:var(--ink3);letter-spacing:3px;padding:2px 2px 8px">已完结 · 挑个平台直接变现</div><div style="display:flex;flex-direction:column;gap:10px">';
  archived.forEach((b,i)=>{const ak=(kid(b.book_id)||('b'+i))+'_'+i;
   h+='<div class="rv-card"><div class="rv-head" style="cursor:default">'+
   '<div class="rv-zi novel">完</div>'+
   '<div style="min-width:0;flex:1"><div class="tt">《'+esc(b.title)+'》</div><div class="ss">'+(b.chapters||[]).length+' 章已完结入库 · 一键改成投稿版 / 图文 / 视频</div></div>'+
   '<span class="tag g">可变现</span></div>'+
   '<div class="rv-body" style="display:block"><div class="rv-set">'+
   '<span class="rl">平台</span><select id="rv-ap-'+ak+'"><option value="zhihu">知乎盐选（分成最高）</option><option value="fanqie">番茄连载</option><option value="baijiahao">百家号拆文</option><option value="gzh">公众号图文</option></select>'+
   '<button class="btn sm pri" data-exp1="'+esc(b.book_id)+'" data-src="#rv-ap-'+ak+'">改写投稿版</button>'+
   '<button class="btn sm" data-art1="'+esc(b.book_id)+'">写一篇图文</button>'+
   '<button class="btn sm" data-vid1="'+esc(b.book_id)+'">拆分镜出片</button>'+
   '<button class="btn sm ghost" data-go="'+esc(b.book_id)+'">去书页</button></div></div></div>'});
  h+='</div>'}
 box.innerHTML=h;
 bindRv()}
function bindRv(){
 $$('#rv-list .rv-head[data-k]').forEach(el=>el.onclick=()=>{
  const k=el.dataset.k;RV_EXP[k]=!RV_EXP[k];renderReview();
  if(RV_EXP[k])setTimeout(()=>rvLoad(k),30)});
 $$('#rv-list [data-exp1]').forEach(b=>b.onclick=()=>rvExportBook(b.dataset.exp1,'channels','adapt',{to:$(b.dataset.src).value}));
 $$('#rv-list [data-art1]').forEach(b=>b.onclick=()=>rvExportBook(b.dataset.art1,'articles','',{platform:'baijiahao',mode:'story'}));
 $$('#rv-list [data-vid1]').forEach(b=>b.onclick=()=>rvExportBook(b.dataset.vid1,'narrative','',{scenes:8}));
 $$('#rv-list [data-go]').forEach(b=>b.onclick=()=>enterN(b.dataset.go))}
async function rvLoad(key){const el=document.getElementById('rvb-'+kid(key));if(!el)return;
 const it=rvFind(key);if(!it)return;
 if(it.line==='novel')rvNovel(el,it);else if(it.line==='media')rvMedia(el,it);else rvGoods(el,it)}
/* —— 小说：批次章节预览 + 按阶段终点操作 —— */
function rvNovel(el,it){
 const b=it.book;const bid=b.book_id;
 let batch=(b.chapters||[]).filter(c=>!c.archived&&c.status!=='pending');
 if(!batch.length)batch=(b.chapters||[]).slice(-3);
 let acts='';
 if(it.stage==='seed_review')acts='<button class="btn pri" data-a="approve">通过，继续写</button><button class="btn red" data-a="reject">退回重写</button>';
 else if(it.stage==='awaiting_confirm')acts='<button class="btn pri" data-a="approve">本批通过，归档</button>';
 else if(it.stage==='awaiting_direction')acts='<button class="btn pri" data-dir="1">按这个走向写</button><button class="btn" data-a="finish">完结入库</button>';
 el.innerHTML=
  '<div class="rv-chrow">'+batch.map(c=>'<button class="rv-chip'+(RV_CH[key2(it)]===c.no?' on':'')+'" data-ch="'+c.no+'">第'+c.no+'章 · '+esc(c.title)+(c.words?(' · '+c.words+'字'):'')+'</button>').join('')+'</div>'+
  '<div class="rv-prev" id="rvp-'+kid(it.key)+'"><span class="hint">点上面的章节，这里直接看正文</span></div>'+
  (it.stage==='awaiting_direction'?'<textarea class="fin rv-dir" id="rvd-'+kid(it.key)+'" rows="2" placeholder="下一批走向，大白话几句话：例如 林默查明真相，沈青倒戈帮他，结尾钟楼被围堵"></textarea><div class="rv-set" style="margin-top:6px"><span class="rl">本批章数（留空=默认）</span><input type="number" id="rvn-'+kid(it.key)+'" style="width:80px;padding:7px 10px;border:1px solid var(--line2);border-radius:8px"></div>':'')+
  '<div class="rv-acts">'+acts+'<span style="flex:1"></span><button class="btn sm ghost" data-rd="1">打开书页</button></div>';
 function key2(it){return it.key}
 el.querySelectorAll('.rv-chip').forEach(ch=>ch.onclick=async()=>{
  el.querySelectorAll('.rv-chip').forEach(x=>x.classList.remove('on'));ch.classList.add('on');RV_CH[it.key]=+ch.dataset.ch;
  const p=document.getElementById('rvp-'+kid(it.key));
  p.innerHTML='<div class="skel" style="height:40px"></div>';
  const r=await api('/api/books/'+encodeURIComponent(bid)+'/chapter/'+ch.dataset.ch).catch(()=>null);
  p.innerHTML=(r&&(r.final||r.text))?'<div style="font-size:13.5px;line-height:1.95;white-space:pre-wrap;font-family:var(--serif)">'+esc(r.final||r.text)+'</div>':'<span class="hint">'+((r&&r.error)||'读取失败')+'</span>'});
 el.querySelectorAll('[data-a]').forEach(b=>b.onclick=async()=>{
  const r=await api('/api/books/'+encodeURIComponent(bid)+'/'+b.dataset.a,'POST',{}).catch(e=>({error:String(e)}));
  toast(r.ok?'已处理，机器继续':'('+(r.msg||r.error||'失败')+')',r.ok?'ok':'err');refreshInbox(true).then(()=>{renderReview();if(document.querySelector('#v-dash.on'))dashInbox()})});
 el.querySelectorAll('[data-dir]').forEach(b=>b.onclick=async()=>{
  const t=gv('rvd-'+kid(it.key));if(!t){toast('先写几句走向，机器才知道往哪写','err');return}
  const r=await api('/api/books/'+encodeURIComponent(bid)+'/direction','POST',{text:t,n:parseInt(gv('rvn-'+kid(it.key)))||undefined}).catch(e=>({error:String(e)}));
  toast(r.ok?'本批生成已启动':'('+(r.error||r.msg||'失败')+')',r.ok?'ok':'err');refreshInbox(true).then(()=>{renderReview();if(document.querySelector('#v-dash.on'))dashInbox()})});
 el.querySelectorAll('[data-rd]').forEach(b=>b.onclick=()=>{NB.cur=bid;openRead()})}
/* —— 搬运：文案预览 + 放行 / 发布 / 淘汰 —— */
async function rvMedia(el,it){
 const w=it.work;const wid=w.work_id;
 const d=await api('/api/media/work/'+encodeURIComponent(wid)).catch(()=>null);
 const cp=(d&&d.copy)||{};const body=cp.body||cp.text||cp.content||'';
 el.innerHTML=
  '<div class="rv-gwrap">'+
  (w.thumb?'<img class="rv-thumb" src="api/media/work/'+encodeURIComponent(wid)+'/thumb" loading="lazy">':'')+
  '<div style="min-width:0;flex:1"><b>'+(cp.title?esc(cp.title):esc(w.title||wid))+'</b>'+
  '<div class="hint" style="margin:3px 0">@'+esc(w.uploader||'?')+(w.duration?(' · '+w.duration+'s'):'')+' · '+mState(w.state)+'</div>'+
  '<div class="rv-prevtxt">'+esc(body.slice(0,400))+(body.length>400?'…':'')+'</div>'+
  ((cp.tags||[]).length?'<div style="margin-top:6px">'+cp.tags.map(t=>'<span class="tag">'+esc(t)+'</span>').join(' ')+'</div>':'')+
  '</div></div>'+
  '<div class="rv-acts">'+
  '<button class="btn pri" data-a="autopub">✓ 放行并发布</button>'+
  '<button class="btn" data-a="queue">只放行进队列</button>'+
  '<button class="btn red" data-a="reject">淘汰</button>'+
  '<span style="flex:1"></span><span class="hint">发布走本机代理（自动上传+定时发布）</span></div>';
 el.querySelectorAll('[data-a]').forEach(b=>b.onclick=async()=>{
  const r=await api('/api/media/action','POST',{action:b.dataset.a,work_ids:[wid]}).catch(e=>({error:String(e)}));
  toast(r.ok?(r.msg||'完成'):(r.error||'失败'),r.ok?'ok':'err');refreshInbox(true).then(()=>{renderReview();if(document.querySelector('#v-dash.on'))dashInbox()})})}
/* —— 货物：商品卡预览 + 改挂价选平台 + 上架 —— */
async function rvGoods(el,it){
 const gid=it.work.id;
 const w=await api('/api/goods/work/'+encodeURIComponent(gid)).catch(()=>null);
 if(!w||w.error){el.innerHTML='<span class="hint">'+((w&&w.error)||'读取失败')+'</span>';return}
 const meta=w.meta||{},pr=w.product||{},xy=pr.xianyu||{},note=w.note||{},tiers=pr.pricing||[];
 let pt=tiers.find(t=>String(t.label||t.name||'').indexOf('利润')>=0);
 const price=pt?pt.price:(tiers.length>1?tiers[1].price:(tiers.length?tiers[0].price:9.9));
 RV_DATA[it.key]={price};
 const k=kid(it.key);
 const TL=['引流款','利润款','全集款'];
 el.innerHTML=
  '<div class="rv-gwrap">'+
  '<img class="rv-thumb" src="/api/goods/work/'+encodeURIComponent(gid)+'/file/package/cover.png" onerror="this.style.display=\'none\'">'+
  '<div style="min-width:0;flex:1"><b>'+esc(xy.title||meta.topic||gid)+'</b>'+
  '<div class="rv-prevtxt" style="margin-top:4px">'+esc((xy.desc||'').slice(0,220))+((xy.desc||'').length>220?'…':'')+'</div>'+
  '<div style="margin-top:7px;display:flex;gap:5px;flex-wrap:wrap">'+tiers.map((t,i)=>'<span class="tag'+(t===pt?' t':'')+'">'+esc(String(t.label||t.name||TL[i]||('档位'+(i+1))))+' ¥'+esc(String(t.price!=null?t.price:'—'))+'</span>').join('')+'</div>'+
  (note.title?'<div class="hint" style="margin-top:6px">引流笔记：'+esc(note.title)+'</div>':'')+
  '</div></div>'+
  ((w.deliverable)?'<details style="margin-top:9px"><summary class="hint" style="cursor:pointer">买家拿到手的内容（前 300 字）</summary><pre class="logstrip" style="display:block;max-height:150px;margin-top:6px">'+esc(String(w.deliverable).slice(0,300))+'</pre></details>':'')+
  '<div class="hr" style="margin:10px 0"></div>'+
  '<div class="rv-set"><span class="rl">挂价 ¥</span><input type="number" id="rvp-'+k+'" value="'+esc(String(price))+'" step="0.1" min="0.5">'+
  '<span class="rl">平台</span><select id="rvs-'+k+'"><option value="xianyu">闲鱼（已开通）</option><option disabled>淘宝（预留）</option><option disabled>小红书店铺（预留）</option></select></div>'+
  '<div class="rv-acts"><button class="btn pri" data-list="1">🚀 上架</button><button class="btn" data-det="1">看完整详情</button><span style="flex:1"></span><span class="hint">买家付款后自动发货</span></div>';
 el.querySelectorAll('[data-list]').forEach(b=>b.onclick=async()=>{
  const p=parseFloat(gv('rvp-'+k))||price;
  const plat=gv('rvs-'+k)||'xianyu';
  if(plat!=='xianyu'){toast('该平台还没开通，先选闲鱼','err');return}
  if(!confirm('上架到闲鱼？\n挂价 ¥'+p+'\n买家付款后自动发货'))return;
  const r=await api('/api/goods/action','POST',{action:'xianyu-list',gid,price:p}).catch(e=>({error:String(e)}));
  toast(r.ok?'上架已启动（约 1 分钟）':(r.error||'失败'),r.ok?'ok':'err');
  refreshInbox(true).then(()=>{renderReview();if(document.querySelector('#v-dash.on'))dashInbox()})});
 el.querySelectorAll('[data-det]').forEach(b=>b.onclick=()=>openGWork(gid))}
/* —— 已完结书：出口任务 —— */
async function rvExportBook(bid,target,cmd,extra){
 const r=await api('/api/monetize/action-novel','POST',Object.assign({book_id:bid,target,cmd:cmd||''},extra||{})).catch(e=>({error:String(e)}));
 toast(r.msg||r.error,r.ok?'ok':'err');
 const lc=document.getElementById('rv-logcard');if(lc)lc.style.display='';
 mTickLog('rv-run','rv-log')}
async function dashInbox(){
 const box=$('#d-inbox');if(!box)return;
 const items=await refreshInbox(false);
 if(!items.length){box.innerHTML='<div style="display:flex;align-items:center;gap:10px"><span style="font:700 15px var(--serif);color:var(--ok)">✓ 清爽</span><span class="hint" style="flex:1">没有等你拍板的事，机器都在安静干活</span><button class="btn sm ghost" onclick="refreshInbox(true).then(()=>dashInbox())">刷新</button></div>';return}
 box.innerHTML='<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">'+
  '<span class="rv-zi novel" style="width:34px;height:34px;font-size:14px">审</span>'+
  '<div style="flex:1;min-width:200px"><div style="font:800 14.5px var(--serif)">主编，有 '+items.length+' 件事等你拍板</div>'+
  '<div class="hint" style="margin-top:2px">'+esc(items[0].title)+' 等 '+items.length+' 项</div></div>'+
  '<button class="seal-btn" onclick="nav(\'review\')">去验收</button></div>'}

/* ============ 变现扩展（书单 / 拉新 / 数据面板 + 小说出口） ============ */
let MST=null,mTimer=null;
async function mStatus(){MST=await api('/api/monetize/status').catch(()=>null);return MST}
async function mTickLog(runEl,logEl){
 if(mTimer)clearInterval(mTimer);
 mTimer=setInterval(async()=>{
  const r=await api('/api/monetize/log').catch(()=>null);
  if(!r)return;
  const e1=document.getElementById(runEl);if(e1)e1.textContent=r.running?'⏳ 机器正在干活…':'空闲';
  const e2=document.getElementById(logEl);if(e2)e2.textContent=(r.log||[]).join('\n');
  if(!r.running){clearInterval(mTimer);mTimer=null;mStatus().then(()=>mRenderAll())}
 },3000)}
function mRenderAll(){if(!MST)return;
 const D=MST.dash||{},R=MST.referral||{},W=MST.works||{};
 const inB=document.getElementById('bl-kpi'),inR=document.getElementById('rl-kpi'),inM=document.getElementById('mo-kpi');
 if(inB)inB.innerHTML=[['种子书池',D.seed_n||0,'本'],['书单工程',(W.booklist||[]).length,'单'],['成片',(W.booklist||[]).filter(x=>x.video).length,'支']].map(k=>kpi(k)).join('');
 if(inR)inR.innerHTML=[['带佣包装',R.wrapped||0,'次'],['透传未包装',R.passthrough||0,'次'],['已配置通道',(R.links||[]).filter(x=>x.coded).length+' / '+(R.links||[]).length,'']].map(k=>kpi(k)).join('');
 if(inM)inM.innerHTML=[['销售收入','¥'+(D.sales_sum||0),''],['销售笔数',D.sales_n||0,'单'],['在售链接',D.listed_n||0,'个'],['带佣包装',R.wrapped||0,'次'],['分发工程',(W.channels||[]).length,''],['成片',(W.narrative||[]).filter(x=>x.video).length,'支'],['图文产出',(W.articles||[]).length,'工程']].map(k=>kpi(k)).join('');
 const bl=document.getElementById('bl-works');
 if(bl){bl.innerHTML=(W.booklist||[]).map(w=>'<div class="mrepo-card"><h4>'+esc(w.title)+'</h4>'+
  '<div class="hint" style="margin:4px 0 8px">'+w.books+' 本 · '+w.cards+' 卡 · '+(w.video?'<span class="tag v">视频已出</span>':'<span class="tag">无视频</span>')+'</div>'+
  '<img src="/api/monetize/file?m=booklist&id='+esc(w.id)+'&sub=cards&f=00_cover.png" style="width:100%;border-radius:8px;border:1px solid var(--line)" onerror="this.style.display=\'none\'">'+
  '<div style="margin-top:8px;display:flex;gap:6px">'+
  (w.cards&&!w.video?'<button class="btn sm pri" onclick="mAction(\'booklist\',\'video\',{bid:\''+esc(w.id)+'\'})">出卡点视频</button>':'')+
  (w.video?'<a class="btn sm" href="/api/monetize/file?m=booklist&id='+esc(w.id)+'&sub=&f=video.mp4" target="_blank">下载视频</a>':'')+
  '<button class="btn sm ghost" onclick="openOD(\'booklist\',\''+esc(w.id)+'\')">看详情</button></div></div>').join('')||'<div class="empty"><span class="big">还没有书单</span>右上填个主题（如「内耗自救」），点「出书单」试试</div>';stag(bl)}
 const rl=document.getElementById('rl-channels');
 if(rl)rl.innerHTML=[
  ['夸克拉新',(R.links||[]).filter(x=>x.coded).length>0?'已接入':'未开通',(R.links||[]).filter(x=>x.coded).length>0?'v':'r'],
  ['UC 拉新','预留通道位',''],['百度网盘拉新',(R.baidu_fallback||((R.links||[]).some(x=>x.match.indexOf('baidu')>=0&&x.coded)))?'已接入':'未开通','']]
  .map(c=>'<div class="mrepo-card"><h4>'+c[0]+'</h4><div class="hint" style="margin:4px 0 6px">通道状态</div><span class="tag '+(c[2]||'r')+'">'+c[1]+'</span></div>').join('');
 const rlt=document.getElementById('rl-links');
 if(rlt)rlt.innerHTML='<table class="tb"><thead><tr><th>匹配（发货/引流链接特征）</th><th>带佣链接</th></tr></thead><tbody>'+
  ((R.links||[]).map((l,i)=>'<tr><td class="mono code" style="max-width:260px;word-break:break-all">'+esc(l.match)+'</td>'+
   '<td><input style="width:100%;padding:7px 11px;border:1px solid var(--line2);border-radius:8px;font-size:13px;background:var(--card)" id="rl-c-'+i+'" placeholder="联盟生成的带佣链接" value="'+esc(l.coded_url||'')+'"></td></tr>').join('')||'<tr><td colspan="2" class="hint">无登记</td></tr>')+'</tbody></table>';
 window._rlLinks=R.links||[];
 const mo1=document.getElementById('mo-novel');
 if(mo1)mo1.innerHTML='<table class="tb"><thead><tr><th>渠道分发</th><th>已适配</th></tr></thead><tbody>'+
  ((W.channels||[]).map(w=>'<tr><td>'+esc(w.title)+' <span class="code hint">'+esc(w.id)+'</span></td><td>'+(w.channels||[]).join(' · ')+'</td></tr>').join('')||'<tr><td colspan="2" class="hint">暂无 · 在书的「变现出口」页发起渠道改写</td></tr>')+
  '</tbody></table><div class="hr"></div><table class="tb"><thead><tr><th>图文工程</th><th>选题</th><th>成文</th></tr></thead><tbody>'+
  ((W.articles||[]).map(w=>'<tr><td>'+esc(w.title)+' <span class="code hint">'+(w.source?('《'+esc(w.source)+'》衍生'):'选题池')+'</span></td><td class="n mono">'+w.topics+'</td><td>'+(w.pieces||[]).map(p=>'<span class="tag">'+esc(p)+'</span>').join(' ')+'</td></tr>').join('')||'<tr><td colspan="3" class="hint">暂无</td></tr>')+
  '</tbody></table><div class="hr"></div><table class="tb"><thead><tr><th>叙事视频</th><th class="n">镜头</th><th>成片</th></tr></thead><tbody>'+
  ((W.narrative||[]).map(w=>'<tr><td>'+esc(w.title)+'</td><td class="n mono">'+w.shots+'</td><td>'+(w.video?'<a class="tag v" href="/api/monetize/file?m=narrative&id='+esc(w.id)+'&sub=&f=video.mp4" target="_blank">mp4</a>':'<span class="tag">未渲染</span>')+'</td></tr>').join('')||'<tr><td colspan="3" class="hint">暂无</td></tr>')+
  '</tbody></table>';
 const mo2=document.getElementById('mo-book');
 const blRows=(W.booklist||[]).map(w=>'<tr class="rowc" onclick="nav(\'bookline\')"><td><b>《'+esc(w.title)+'》</b></td><td class="n mono">'+w.books+' 本</td><td>'+(w.video?'<span class="tag v">有视频</span>':'<span class="tag">无视频</span>')+'</td></tr>').join('');
 if(mo2)mo2.innerHTML=blRows?'<table class="tb"><tbody>'+blRows+'</tbody></table>':'<div class="hint">暂无书单工程</div>';
 const moG=document.getElementById('mo-goods');
 if(moG)moG.innerHTML='<table class="tb"><thead><tr><th>货物</th><th class="n">类型</th><th class="n">价</th><th>状态</th><th class="n">闲鱼在售</th></tr></thead><tbody>'+
  ((D.goods||[]).map(g=>'<tr><td><b>'+esc(g.title)+'</b> <span class="code hint">'+esc(g.gid)+'</span></td><td class="n">'+esc(g.type||'')+'</td><td class="n mono">'+esc(String(g.price||'—'))+'</td><td><span class="tag '+(g.listed?'g':'')+'">'+esc(g.state||'')+'</span></td><td class="n mono">'+(g.listed?g.listings+' 个':'—')+'</td></tr>').join('')||'<tr><td colspan="5" class="hint">暂无货物 · 去自动售货机「AI 自产一批」</td></tr>')+
  '</tbody></table>'}
function renderNOutList(id,chs,nars,arts){
 const rows=[];
 const row=(main,hint,actions,odm,odid)=>'<div class="outrow" onclick="openOD(\''+odm+'\',\''+esc(odid)+'\')"><span class="om">'+main+'</span><span class="hint" style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'+hint+'</span><span style="flex:1"></span>'+actions+'</div>';
 (chs||[]).forEach(w=>rows.push(row('渠道改写','《'+esc(w.title)+'》已适配：'+(w.channels||[]).join(' · '),'<span class="tag v">就绪</span>','channels',w.id)));
 (nars||[]).forEach(w=>rows.push(row('叙事视频',esc(w.title)+' · '+w.shots+'镜头',
  (w.video?'<a class="btn sm" href="/api/monetize/file?m=narrative&id='+esc(w.id)+'&sub=&f=video.mp4" target="_blank" onclick="event.stopPropagation()">下载成片</a> <button class="btn sm" onclick="event.stopPropagation();mAction2(\'narrative\',\'note\',{nid:\''+esc(w.id)+'\'})">出发布文案</button>':'<button class="btn sm pri" onclick="event.stopPropagation();mAction2(\'narrative\',\'render\',{nid:\''+esc(w.id)+'\'})">渲染成片</button>'),'narrative',w.id)));
 (arts||[]).forEach(w=>rows.push(row('图文',esc(w.title)+' · 已出：'+(w.pieces||[]).join('/')+(w.images?(' · 配图'+w.images+'张'):''),'<span class="tag v">看详情</span>','articles',w.id)));
 const el=$('#no-outs');el.innerHTML=rows.join('')||'<div class="hint" style="padding:10px 6px">本书还没有出口产出——点上面任意一张卡的按钮，几分钟后回来刷新</div>'}
async function mAction2(module,cmd,extra){
 const r=await api('/api/monetize/action','POST',Object.assign({module,cmd},extra||{})).catch(e=>({error:String(e)}));
 toast(r.msg||r.error,r.ok?'ok':'err');
 const lg=document.getElementById('no-log');if(lg)lg.style.display='';
 mTickLog('no-run','no-log')}
async function openOD(m,id){
 const d=await api('/api/monetize/work?m='+encodeURIComponent(m)+'&id='+encodeURIComponent(id)).catch(e=>null);
 if(!d||d.error){toast(d?d.error:'读取失败','err');return}
 openModal('m-odetail');
 let h='';
 if(m==='channels'){
  document.getElementById('od-title').textContent='渠道分发 · '+(d.plan&&d.plan.title||id);
  document.getElementById('od-kind').textContent=(d.channels||[]).length+' 个改写版';
  h+='<div class="guide"><span>同一本书的多个平台子版本（A-1 / A-2…），每版可单独投稿</span></div>';
  const ctexts=await Promise.all((d.channels||[]).map(c=>odText('channels',id,c.file)));
  (d.channels||[]).forEach((c,i)=>{h+='<div class="stepc"><h5><span class="num">'+esc(c.channel)+'</span>'+esc(c.title||'未命名')+' · '+c.chars+'字</h5>'+
   '<div class="prose" style="font-size:14px;line-height:1.95;max-height:340px;overflow-y:auto;background:#fbf8ef;border:1px solid var(--line);border-radius:8px;padding:14px 18px">'+
   esc(ctexts[i]||'')+'</div></div>'});
  if(d.checklist)h+='<div class="stepc"><h5>投稿清单</h5><pre class="logstrip" style="display:block">'+esc(d.checklist)+'</pre></div>'}
 if(m==='narrative'){
  document.getElementById('od-title').textContent='叙事视频 · '+(d.title||id);
  document.getElementById('od-kind').textContent=(d.shots||[]).length+' 镜头'+(d.has_video?' · 成片已出':'');
  if(d.has_video)h+='<video controls style="width:100%;border-radius:10px;background:#000" src="/api/monetize/file?m=narrative&id='+encodeURIComponent(id)+'&sub=&f=video.mp4"></video>';
  else h+='<div class="guide"><span>成片还没渲染——去书的「变现出口」页点渲染按钮</span></div>';
  if(d.remote&&d.remote.video)h+='<div class="btns" style="justify-content:center;margin-top:6px"><a class="btn sm" href="'+esc(d.remote.video)+'" target="_blank">🔗 成片外链</a></div>';
  h+='<table class="tb"><thead><tr><th class="n">镜</th><th>画面</th><th>字幕</th></tr></thead><tbody>'+
   (d.shots||[]).map(s=>'<tr><td class="n mono">'+s.no+'</td><td>'+esc(s.desc||'')+'</td><td>'+esc(s.sub||'')+'</td></tr>').join('')+'</tbody></table>';
  const nt=d.note||{};
  if(nt.title)h+='<div class="stepc"><h5>发布文案</h5><div class="kv"><span class="k">小红书</span><span>'+esc(nt.title||'')+'</span><span class="k">抖音</span><span>'+esc(nt.dy_title||'')+'</span></div><pre class="logstrip" style="display:block">'+esc(nt.body||'')+'</pre></div>'}
 if(m==='articles'){
  document.getElementById('od-title').textContent='图文 · '+(d.positioning||id);
  document.getElementById('od-kind').textContent=((d.source)?'《'+esc(d.source)+'》衍生 · ':'选题池 · ')+(d.pieces||[]).length+' 篇';
  const ptexts=await Promise.all((d.pieces||[]).map(p=>odText('articles',id,p.file)));
  const pl=d.panels||{};
  if((pl.panels||[]).length){
   h+='<div class="guide"><span><b>条漫配图</b>（'+esc(pl.lead||'简笔小人')+'）——按格序上传，配图注即成漫画文</span></div>'+
    '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(215px,1fr));gap:10px;margin:0 0 10px">'+
    (pl.panels||[]).map((p,i)=>{const f=(i+1<10?'0':'')+(i+1)+'.png';
     return '<figure style="margin:0"><img src="/api/monetize/file?m=articles&id='+encodeURIComponent(id)+'&sub=images&f='+f+'" style="width:100%;border-radius:8px;border:1px solid var(--line)" onerror="this.parentNode.style.display=\'none\'">'+
     '<figcaption class="hint" style="text-align:center;padding:4px 0">'+esc(p.caption||('第'+(i+1)+'格'))+'</figcaption></figure>'}).join('')+'</div>'}
  else if((d.images||[]).length)h+='<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:8px;margin:0 0 10px">'+
   (d.images||[]).map(f=>'<img src="/api/monetize/file?m=articles&id='+encodeURIComponent(id)+'&sub=images&f='+encodeURIComponent(f)+'" style="width:100%;border-radius:8px;border:1px solid var(--line)">').join('')+'</div>';
  if(d.remote&&d.remote.panels&&(d.remote.panels||[]).length)h+='<div class="hint" style="margin:0 0 8px">外链：'+(d.remote.panels||[]).map((u,i)=>'<a href="'+esc(u)+'" target="_blank" style="margin-right:8px">格'+(i+1)+'</a>').join('')+'</div>';
  (d.pieces||[]).forEach((p,i)=>{h+='<div class="stepc"><h5><span class="num">'+esc(p.platform)+'</span>'+esc(p.title)+' · '+p.chars+'字</h5>'+
   '<div class="prose" style="font-size:14px;line-height:1.95;max-height:340px;overflow-y:auto;background:#fbf8ef;border:1px solid var(--line);border-radius:8px;padding:14px 18px">'+
   esc(ptexts[i]||'')+'</div></div>'});
  if(d.pubcard)h+='<div class="stepc"><h5>发布卡（复制粘贴用）</h5><pre class="logstrip" style="display:block">'+esc(d.pubcard)+'</pre></div>';
  h+='<div class="btns" style="justify-content:center;margin-top:6px">'+
   '<button class="btn sm" onclick="mAction2(\'articles\',\'imggen\',{aid:\''+esc(id)+'\'})">重出配图</button>'+
   '<button class="btn sm" onclick="var r=document.getElementById(\'od-rw-row\');if(r)r.style.display=\'grid\'">改写一版</button>'+
   '<button class="btn sm pri" onclick="mAction2(\'articles\',\'video\',{aid:\''+esc(id)+'\',scenes:6})">视频化本篇</button></div>'+
   '<div class="rowform" id="od-rw-row" style="display:none;margin-top:8px">'+
   '<span class="rl">改写要求</span><span class="act">'+
   '<input type="text" id="od-rw" placeholder="例：开头更抓人，加一个真实感案例，结尾引评论" style="padding:8px 11px;border:1px solid var(--line2);border-radius:8px;font-size:13px;width:100%">'+
   '<button class="btn sm pri" onclick="if(!gv(\'od-rw\')){toast(\'先填改写要求\',\'err\');return}mAction2(\'articles\',\'rewrite\',{aid:\''+esc(id)+'\',instruction:gv(\'od-rw\')})">提交改写</button></span></div>'}
 if(m==='booklist'){
  const n=d.note||{};
  document.getElementById('od-title').textContent='书单 · '+(n.title||id);
  document.getElementById('od-kind').textContent=(n.books||[]).length+' 本 · '+(d.cards||[]).length+' 卡';
  if(d.has_video)h+='<video controls style="width:100%;border-radius:10px;background:#000" src="/api/monetize/file?m=booklist&id='+encodeURIComponent(id)+'&sub=&f=video.mp4"></video>';
  if(d.remote&&(d.remote.video||(d.remote.cards||[]).length))h+='<div class="btns" style="justify-content:center;margin-top:6px">'+
   (d.remote.video?'<a class="btn sm" href="'+esc(d.remote.video)+'" target="_blank">🔗 成片外链</a>':'')+
   ((d.remote.cards||[]).length?'<a class="btn sm" href="'+esc(d.remote.cards[0])+'" target="_blank">🔗 卡面外链×'+(d.remote.cards||[]).length+'</a>':'')+'</div>';
  h+='<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:8px;margin:10px 0">'+
   (d.cards||[]).map(c=>'<img src="/api/monetize/file?m=booklist&id='+encodeURIComponent(id)+'&sub=cards&f='+encodeURIComponent(c)+'" style="width:100%;border-radius:8px;border:1px solid var(--line)">').join('')+'</div>';
  h+='<div class="stepc"><h5>发布文案</h5><b>'+esc(n.title||'')+'</b><pre class="logstrip" style="display:block">'+esc(n.body||'')+'</pre>'+
   '<div class="hint">标签：'+esc((n.tags||[]).join(' '))+'</div></div>';
  h+='<table class="tb"><thead><tr><th>书</th><th>推荐语</th></tr></thead><tbody>'+
   (n.books||[]).map(b=>'<tr><td><b>《'+esc(b.t)+'》</b><span class="hint">'+esc(b.a||'')+'</span></td><td>'+esc(b.rec||'')+'</td></tr>').join('')+'</tbody></table>'}
 document.getElementById('od-body').innerHTML=h}
async function odText(m,id,sub){
 const r=await api('/api/monetize/file?m='+encodeURIComponent(m)+'&id='+encodeURIComponent(id)+
  '&sub='+encodeURIComponent((sub||'').split('/')[0]||'')+'&f='+encodeURIComponent((sub||'').split('/').pop()||'')).catch(()=>null);
 return (r&&r.text)||'（文件读取失败）'}
function kpi(k){return '<div class="card kpi lift"><div class="l">'+k[0]+'</div><div class="v">'+k[1]+'</div><div class="d">'+k[2]+'</div></div>'}
async function loadMonetize(){await mStatus();mRenderAll()}
function mRefresh(){toast('刷新中…');loadMonetize()}
async function loadBookline(){await mStatus();mRenderAll();mTickLog('bl-run','bl-log')}
async function loadRefline(){await mStatus();mRenderAll()}
async function blGen(){const t=gv('bl-theme');if(!t){toast('先填个主题，如：内耗自救','err');return}
 const r=await api('/api/monetize/action','POST',{module:'booklist',cmd:'gen',theme:t,n:gv('bl-n')||'5'}).catch(e=>({error:String(e)}));
 toast(r.msg||r.error,r.ok?'ok':'err');mTickLog('bl-run','bl-log')}
async function rlSave(){const links={};
 (window._rlLinks||[]).forEach((l,i)=>{const v=document.getElementById('rl-c-'+i);if(v&&v.value.trim())links[l.match]=v.value.trim()});
 const r=await api('/api/monetize/referral-save','POST',{links}).catch(e=>({error:String(e)}));
 toast(r.msg||r.error,r.ok?'ok':'err');loadRefline()}
async function mAction(module,cmd,extra){
 const r=await api('/api/monetize/action','POST',Object.assign({module,cmd},extra||{})).catch(e=>({error:String(e)}));
 toast(r.msg||r.error,r.ok?'ok':'err');mTickLog('bl-run','bl-log')}
async function nExport(kind,cmd,extra){
 const r=await api('/api/monetize/action-novel','POST',Object.assign({book_id:NB.cur,target:kind,cmd:cmd||''},extra||{})).catch(e=>({error:String(e)}));
 toast(r.msg||r.error,r.ok?'ok':'err');
 if(r.file)toast('书稿已导出：'+r.file);
 const lg=document.getElementById('no-log');if(lg)lg.style.display='';
 mTickLog('no-run','no-log')}

/* ============ 工作台 ============ */
async function loadDash(){
 dashInbox();
 const [books,mt,lg,ms]=await Promise.all([api('/api/books').catch(()=>({books:[]})),api('/api/media/tasks').catch(()=>({})),api('/api/goods/ledger').catch(()=>({})),api('/api/monetize/status').catch(()=>null)]);
 const bs=books.books||[];const arch=bs.reduce((s,b)=>s+(b.chapters||[]).filter(c=>c.archived).length,0);
 const sales=(lg.ledger&&lg.ledger.sales)||[];const buy=(lg.ledger&&lg.ledger.purchases)||[];
 const inc=sales.reduce((s,x)=>s+(+x.amount||0),0),cost=buy.reduce((s,x)=>s+(+x.cost||+x.amount||0),0);
 const listed=(ms&&ms.dash&&ms.dash.listed_n)||0;
 const net=inc-cost;
 $('#dk').innerHTML=[
  ['书项目',bs.length+' 本',''],['已归档章节',arch+' 章',''],
  ['在售商品',listed+' 件','闲鱼'],['销售笔数',sales.length+' 单',''],
  ['销售收入','¥'+inc.toFixed(1),''],['净收（销−购）','<span style="color:'+(net>=0?'var(--ok)':'var(--bad)')+'">'+(net<0?'−¥':'¥')+Math.abs(net).toFixed(1)+'</span>','']]
  .map(k=>kpi(k)).join('');
 $('#dbooks').innerHTML=bs.map(b=>'<tr class="rowc" onclick="enterN(\''+esc(b.book_id)+'\')"><td><b>《'+esc(b.title)+'》</b></td><td><span class="tag '+(b.running?'b':(b.stage==='archived'?'g':'v'))+'">'+(STAGE_TXT[b.stage]||b.stage)+'</span></td><td class="n mono">'+(b.chapters||[]).length+'</td><td class="n mono">'+(b.chapters||[]).filter(c=>c.archived).length+'</td></tr>').join('')||'<tr><td colspan="4" class="hint">还没有书 · 去「小说工厂」新建一本，一句话创意就能开工</td></tr>';
 const tq=mt.tasks||mt.queue||[];
 $('#dtasks').innerHTML=(Array.isArray(tq)?tq:[]).slice(0,5).map(t=>'<div style="padding:7px 12px;display:flex;gap:10px;align-items:center;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;background:var(--card)"><span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'+esc(t.label||t.title||JSON.stringify(t).slice(0,60))+'</span><span class="tag '+(t.status==='done'?'g':'w')+'">'+esc(t.status||'')+'</span></div>').join('')||'<span class="hint">当前无任务——机器即来即走，不占工位</span>';
 $('#dledger').innerHTML='销售 '+sales.length+' 笔 ¥'+inc.toFixed(1)+' · 采购 '+buy.length+' 笔 ¥'+cost.toFixed(1)+' · 净入 <b style="color:'+(net>=0?'var(--ok)':'var(--bad)')+'">'+(net<0?'−¥':'¥')+Math.abs(net).toFixed(1)+'</b>'}
</script>
<script>
/* ============ 小说工厂 ============ */
const NB={cur:null,skills:[],sk:0,conf:null};
async function loadNList(){const d=await api('/api/books');const box=$('#n-repos');if(!box)return;
 if(!(d.books||[]).length){box.innerHTML='<div class="empty"><span class="big">书架还空着</span>点右上「新建书」，一句话创意就能开工。</div>';return}
 box.innerHTML='';
 d.books.forEach(b=>{const c=document.createElement('div');c.className='mrepo-card lift';
  c.innerHTML='<h4>《'+esc(b.title)+'》'+(b.running?'<span class="tag b">运行中</span>':'')+'</h4>'+
   '<div><span class="tag '+(b.stage==='archived'?'g':'v')+'">'+(STAGE_TXT[b.stage]||b.stage)+'</span></div>'+
   '<div class="kv" style="margin-top:8px"><span class="k">章节</span><span>'+(b.chapters||[]).length+' 章 · 已归档 '+(b.chapters||[]).filter(x=>x.archived).length+'</span>'+
   (b.warnings&&b.warnings.length?'<span class="k">提醒</span><span style="color:var(--warn)">'+b.warnings.length+' 条</span>':'')+
   '<span class="k">编号</span><span class="code hint">'+esc(b.book_id)+'</span></div>';
  c.onclick=()=>enterN(b.book_id);box.appendChild(c)});
 stag(box)}
async function enterN(id){NB.cur=id;$('#nv-list').style.display='none';$('#nv-pane').style.display='';nav('novel');
 const d=await api('/api/books');const b=(d.books||[]).find(x=>x.book_id===id);
 if(!b){exitN();return}
 $('#nc-id').textContent=id;$('#nc-title').textContent='《'+b.title+'》';
 renderNWorks(b);loadNSkills();loadNConf(b);loadNManual()}
function exitN(){NB.cur=null;$('#nv-pane').style.display='none';$('#nv-list').style.display='';loadNList()}
function renderNWorks(b){const id=b.book_id;let btns='';
 if(b.stage==='seed_review')btns+='<button class="btn pri" onclick="nAct(\'approve\')">通过，继续写</button><button class="btn red" onclick="nAct(\'reject\')">退回重写</button>';
 else if(b.stage==='awaiting_confirm')btns+='<button class="btn pri" onclick="nAct(\'approve\')">本批通过，归档</button>';
 else if(b.stage==='awaiting_direction')btns+='<button class="btn pri" onclick="openDir()">给下一批指路</button><button class="btn" onclick="nAct(\'finish\')">完结入库</button>';
 else if(b.stage==='archived')btns+='<span class="tag g">已完结入库</span>';
 if(ACTIVE.includes(b.stage))btns+=(b.running?'<button class="btn red" onclick="nAct(\'stop\')">停止</button>':'<button class="btn" onclick="nRun(false)">运行</button><button class="btn" onclick="nRun(true)">单步</button>');
 const chs='<table class="tb"><thead><tr><th>章</th><th>标题</th><th>状态</th><th class="n">轮次</th><th class="n">字数</th><th class="n">操作</th></tr></thead><tbody>'+
  (b.chapters||[]).map(c=>'<tr><td class="mono">'+c.no+'</td><td>'+esc(c.title)+(c.archived?' <span class="hint">✓</span>':'')+'</td>'+
  '<td><span class="tag '+(c.status==='done'?'g':c.status==='reviewing'?'w':'')+'">'+esc(c.status==='done'?'定稿':c.status==='reviewing'?'评审中':c.status)+'</span></td>'+
  '<td class="n mono">'+(c.rounds||'—')+'</td><td class="n mono">'+(c.words||'—')+'</td>'+
  '<td class="n"><button class="btn sm ghost" onclick="openRead('+c.no+')">阅读</button>'+
  (c.archived?'':' <button class="btn sm ghost" onclick="openRegen('+c.no+')">重写</button>')+'</td></tr>').join('')+
  '</tbody></table>';
 const warns=(b.warnings||[]).map(w=>'<div class="hint" style="color:var(--warn);padding:2px 0">⚠ 第'+w.chapter+'章：'+esc(w.note)+'</div>').join('');
 $('#nv-works').innerHTML=
 '<div class="card"><div class="cb">'+
 '<div class="btns">'+btns+'<button class="btn" onclick="openRead()">打开书页</button><button class="btn" onclick="openRegen()">重写某章</button><button class="btn" onclick="nAct(\'open\')">打开文件夹</button><span style="flex:1"></span><button class="btn red sm" onclick="nDel()">删除</button></div>'+
 '<div class="chstat">'+chs+'</div>'+warns+
 '<div class="term" id="nlog" style="display:none;margin-top:8px"></div>'+
 '<div class="hr"></div><b style="font:800 13px var(--serif)">执行记录</b><div id="nruns" style="margin-top:8px"></div>'+
 '</div></div>';
 renderNOut(id);loadNRuns(id);if(b.running)nLog(id)}
async function renderNOut(id){
 await mStatus();
 const W=MST?MST.works||{}:{};
 const chs=(W.channels||[]).filter(w=>((w.plan||{}).source_file||'').indexOf(id)>=0);
 const nars=(W.narrative||[]).filter(w=>w.source&&String(w.source).indexOf(id)>=0);
 const arts=(W.articles||[]).filter(w=>String(w.source||'').indexOf(id)>=0);
 $('#nv-out').innerHTML=
 '<div class="guide"><span><b>①</b> 书稿自动导出（归档章节 → 全文 txt）</span><span><b>②</b> 三张卡各选一种玩法</span><span><b>③</b> 产物在下方「本书产出」，照投稿清单去发布</span></div>'+
 '<div class="stepc"><h5><span class="num">1</span>渠道分发 · 一本书投多个平台，多份稿费</h5>'+
 '<div class="sd">把书稿<b>深度改写</b>成对应平台的版本（不是换个标题）：知乎盐选 = 重构为 8k–16k 字闭环短篇拿会员分成；番茄 = 连载版前 3 章 + 大纲拿阅读分成；百家号 / 公众号 = 拆成图文拿广告分成。产出附<b>投稿清单</b>（入口 + 申报提醒）。</div>'+
 '<div class="rowform">'+
 '<span class="rl">目标平台</span><span class="act"><select id="no-chan"><option value="zhihu">知乎盐选短篇（分成最高）</option><option value="fanqie">番茄连载版</option><option value="baijiahao">百家号拆文</option><option value="gzh">公众号图文</option></select>'+
 '<button class="btn sm pri" onclick="nExport(\'channels\',\'adapt\',{to:gv(\'no-chan\')})">开始改写</button>'+
 '<button class="btn sm" onclick="nExport(\'channels\',\'plan\')">先看四渠道评估</button></span></div></div>'+
 '<div class="stepc"><h5><span class="num">2</span>图文成文 · 书的边角料变流量文</h5>'+
 '<div class="sd">取书里的情节和情绪成文：<b>故事文</b>自带条漫配图（简笔小人漫画，按序上传即成漫画文），<b>观点文</b>带 2 张配图。发出去吃广告分成；同一本书可以反复出文。</div>'+
 '<div class="rowform">'+
 '<span class="rl">发到哪</span><span class="act"><select id="no-art"><option value="baijiahao">百家号（无门槛）</option><option value="gzh">公众号（500 粉开流量主）</option></select>'+
 '<span class="rl">文体</span><span class="act"><select id="no-mode"><option value="story">故事文 + 条漫配图</option><option value="essay">观点文 + 配图 2 张</option></select>'+
 '<button class="btn sm pri" onclick="nExport(\'articles\',\'\',{platform:gv(\'no-art\'),mode:gv(\'no-mode\')})">写一篇</button></span></div></div>'+
 '<div class="stepc"><h5><span class="num">3</span>视频化 · 故事变国风动画成片</h5>'+
 '<div class="sd">书稿 → 分镜表 → AI 生图 → 卡点成片（自动字幕）。发<b>小红书 / 抖音</b>涨粉引流，引流回闲鱼在售链接。耗时几分钟。</div>'+
 '<div class="rowform">'+
 '<span class="rl">镜头数</span><span class="act"><input type="number" id="no-sc" style="width:70px" value="8">'+
 '<button class="btn sm pri" onclick="nExport(\'narrative\',\'\',{scenes:gv(\'no-sc\')})">拆分镜并出片</button></span></div></div>'+
 '<div class="logstrip" id="no-log" style="display:none"></div>'+
 '<div class="card" style="margin-top:6px"><div class="ch"><span class="t">本书产出</span><span class="s">点条目看全文；投稿入口在投稿清单里</span></div><div class="cb" id="no-outs"></div></div>';
 renderNOutList(id,chs,nars,arts)}
async function nAct(a){if(a==='delete')return;
 const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/'+a,'POST',{});
 if(r.output)alert(r.output);toast(r.ok?(r.msg||'完成'):(r.error||'失败'),r.ok?'ok':'err');refreshN();refreshInbox(true).then(()=>{if(document.querySelector('#v-dash.on'))dashInbox()})}
async function nRun(step){const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/'+(step?'step':'run'),'POST',{});
 if(r.error){toast(r.error,'err');return}toast(r.msg||'已启动','ok');refreshN()}
function nDel(){if(!confirm('删除本书？章节、执行记录、入库文件都会一起删掉。'))return;
 api('/api/books/'+encodeURIComponent(NB.cur)+'/delete','POST',{}).then(r=>{toast(r.ok?'已删除':(r.error||'失败'),r.ok?'ok':'err');exitN()})}
async function refreshN(){const d=await api('/api/books');const b=(d.books||[]).find(x=>x.book_id===NB.cur);
 if(b){renderNWorks(b);if(b.running)nLog(NB.cur)}}
let NLOG={off:0,timer:null};
async function nLog(id){const el=$('#nlog');if(!el)return;el.style.display='block';
 if(NLOG.timer)clearInterval(NLOG.timer);
 NLOG={off:0,timer:setInterval(async()=>{const r=await api('/api/books/'+encodeURIComponent(id)+'/log?offset='+NLOG.off);
  if(r.content){el.textContent+=r.content;el.scrollTop=el.scrollHeight}NLOG.off=r.offset;
  if(!r.running){clearInterval(NLOG.timer);NLOG.timer=null;refreshN()}},2000)}}
async function loadNRuns(id){const r=await api('/api/books/'+encodeURIComponent(id)+'/runs');const el=$('#nruns');
 el.innerHTML=(r.runs||[]).map(x=>'<div class="card" style="margin-bottom:8px"><div style="display:flex;align-items:center;gap:8px;padding:9px 13px;cursor:pointer" onclick="toggleRun(\''+esc(x.run_id)+'\')">'+
  '<b class="code">'+esc(x.run_id)+'</b><span class="tag '+(x.status==='done'?'g':'w')+'">'+esc(x.status||'')+'</span>'+
  '<span class="hint">'+(x.steps||[]).length+' 步 · '+esc(x.started_at||'')+'</span><span style="flex:1"></span><span class="hint">展开 ▾</span></div>'+
  '<div id="rn-'+esc(x.run_id)+'" style="display:none;padding:4px 13px 12px">'+
  (x.steps||[]).map(s=>'<div style="padding:6px 10px;border:1px solid var(--line);border-radius:6px;margin-bottom:6px;font-size:12px;background:var(--card2)">'+
   '<span class="code">#'+s.no+' '+esc(s.name)+'</span>'+(s.note?' · '+esc(s.note):'')+'<span class="hint" style="float:right">'+esc(s.at||'')+'</span></div>').join('')+
  '</div></div>').join('')||'<span class="hint">暂无执行记录</span>'}
window.toggleRun=rid=>{const el=document.getElementById('rn-'+rid);if(el)el.style.display=el.style.display==='none'?'':'none'}
function openDir(){openModal('m-dir');$('#d-book').textContent=NB.cur;
 api('/api/books/'+encodeURIComponent(NB.cur)+'/digest').then(r=>{$('#d-digest').textContent=r.digest||r.content||'（无摘要）'})}
async function submitDirection(){const t=$('#d-text').value.trim();if(!t){toast('写几句走向，机器才知道往哪写','err');return}
 const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/direction','POST',{text:t,n:parseInt($('#d-n').value)||undefined});
 toast(r.ok?'本批生成已启动':'（'+(r.error||r.msg||'失败')+'）',r.ok?'ok':'err');closeModal('m-dir');refreshN()}
function openRegen(ch){openModal('m-regen');$('#rg-tag').textContent=NB.cur+(ch?(' · 第'+ch+'章'):'');window.__rgch=ch||null}
async function submitRegen(){const t=$('#rg-text').value.trim();if(!t){toast('先写重写要求','err');return}
 const ch=window.__rgch||parseInt(prompt('重写第几章？','1'));if(!ch)return;
 const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/regen','POST',{chapter:parseInt(ch),note:t});
 toast(r.ok?'重写已启动':(r.error||'失败'),r.ok?'ok':'err');closeModal('m-regen');refreshN()}
let CMODE='generate';
$$('#c-modes .modec').forEach(b=>b.onclick=()=>{$$('#c-modes .modec').forEach(x=>x.classList.remove('sel'));b.classList.add('sel');
 CMODE=b.dataset.m;const s=$('#c-seed');
 if(CMODE==='generate'){$('#c-seed-l').textContent='创意';s.placeholder='一句话创意：现代快递员穿越盛唐长安…'}
 if(CMODE==='provide'){$('#c-seed-l').textContent='完整大纲';s.placeholder='粘贴前三章大纲，每章一段'}
 if(CMODE==='optimize'){$('#c-seed-l').textContent='草稿';s.placeholder='粘贴草稿，AI 补设定、修节奏'}});
async function submitCreate(){const t=$('#c-title').value.trim(),s=$('#c-seed').value.trim();
 if(!t){toast('先起个书名','err');return}if(!s){toast('创意 / 大纲 / 草稿，总得给一样','err');return}
 const r=await api('/api/books/create','POST',{title:t,mode:CMODE,seed_text:s,batch:parseInt($('#c-batch').value)||3});
 toast(r.ok?(r.msg||'已创建，机器开工了'):(r.error||'失败'),r.ok?'ok':'err');closeModal('m-create');
 if(r.ok){$('#c-title').value='';$('#c-seed').value='';loadNList();enterN(r.book_id||t)}}
async function loadNSkills(){const d=await api('/api/bookskills/'+encodeURIComponent(NB.cur));NB.skills=d.skills||[];
 $('#nsk-note').textContent='副本优先于全局 · 共 '+NB.skills.length+' 个';
 $('#nsk-list').innerHTML=NB.skills.map((s,i)=>'<div class="skl" data-i="'+i+'"><div><div class="fn code">'+esc(s.file)+'</div><div class="fu">'+esc(s.desc||'')+'</div></div><span class="sp"></span>'+
  (s.has_local?(s.is_modified?'<span class="tag w">副本已改</span>':'<span class="tag">副本=全局</span>'):'<span class="hint">无副本 · 保存即创建</span>')+'</div>').join('');
 $$('#nsk-list .skl').forEach(el=>el.onclick=()=>{NB.sk=+el.dataset.i;
  $$('#nsk-list .skl').forEach(x=>x.classList.remove('on'));el.classList.add('on');
  const s=NB.skills[NB.sk];$('#ned-file').textContent=s.file;$('#ned').value=s.content||''});
 if(NB.skills.length){const s=NB.skills[0];$('#ned-file').textContent=s.file;$('#ned').value=s.content||'';NB.sk=0}}
async function nskillSave(){const s=NB.skills[NB.sk];if(!s)return;
 const r=await api('/api/bookskill/'+encodeURIComponent(NB.cur)+'/'+s.file,'POST',{content:$('#ned').value});
 toast(r.ok?'已保存到本书副本':(r.error||'失败'),r.ok?'ok':'err');loadNSkills()}
async function nskillSync(){if(!confirm('用全局最新版本覆盖本书全部副本？'))return;
 const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/skillsync','POST',{});toast(r.ok?'已同步':(r.error||'失败'),r.ok?'ok':'err');loadNSkills()}
async function nskillFollow(){const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/skillfollow','POST',{});toast(r.ok?'已恢复跟随全局':(r.error||'失败'),r.ok?'ok':'err');loadNSkills()}
async function loadNConf(b){const c=await api('/api/config');const n=c.novel||{};
 const rows=[['每批章数',b.batch||(n.batch_size||3)],['每章字数',n.words_per_chapter||3000],['评审轮数上限',n.max_review_rounds||3],['模型',(c.llm&&c.llm.model)||'—'],['审核邮箱',(c.email&&c.email.smtp_host)||'（未配置）']];
 $('#nconf-kv').innerHTML=rows.map(r=>'<span class="k">'+r[0]+'</span><span class="code">'+esc(String(r[1]))+'</span>').join('')}
/* ============ 设定集（主编案头） ============ */
const NMAN={m:null,lib:{}};
const NM_ROLES=['主角','重要配角','配角','反派','群像','待定'];
const NM_TYPES=['力量体系','规则','地理','组织','道具','历史','其他'];
function nmIn(sec,i,k,ph,full){const v=NMAN.m[sec][i][k];
 return '<span class="'+(full?'full':'')+'"><label class="nm-lab">'+ph+'</label><input class="nm-in" value="'+esc(String(v==null?'':v))+'" oninput="nmSet(\''+sec+'\','+i+',\''+k+'\',this.value)"></span>'}
function nmCard(head,sec,i,inner,dis){
 return '<div class="nm-card" style="'+(dis?'opacity:.55;':'')+'">'+
 '<div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">'+
 '<label style="font-size:11.5px;color:var(--ink2);display:flex;gap:5px;align-items:center;cursor:pointer"><input type="checkbox" '+(dis?'':'checked ')+'onchange="nmToggle(\''+sec+'\','+i+',this.checked)"> 启用</label>'+
 '<span class="hint" style="flex:1">'+head+'</span>'+
 '<button class="nm-del" title="删除" onclick="nmDel(\''+sec+'\','+i+')">✕</button></div>'+
 '<div class="nm-grid">'+inner+'</div></div>'}
function renderNManual(){
 const m=NMAN.m,lib=NMAN.lib;
 const libsum='<details style="margin-bottom:14px"><summary class="hint" style="cursor:pointer;font-weight:800">机器设定库（AI 自动生成 · 只读参考）</summary><div class="kv" style="margin-top:10px;font-size:12.5px">'+
  '<span class="k">世界观</span><span>'+esc(lib.worldview||'（未生成）')+'</span>'+
  '<span class="k">主线</span><span>'+esc(lib.mainline||'（未生成）')+'</span>'+
  '<span class="k">人物</span><span>'+esc((lib.characters||[]).map(c=>esc(c.name||'?')+'（'+esc(c.identity||'')+'）').join('、')||'（未生成）')+'</span>'+
  '<span class="k">伏笔</span><span>'+esc((lib.foreshadows||[]).map(f=>esc(f.id||'')+' '+esc(f.desc||'')+'［'+esc(f.status||'')+'］').join('；')||'（未生成）')+'</span></div></details>';
 let h=libsum+
 '<div class="guide"><span><b>主编案头</b> 人工填的设定<b>优先级高于</b>机器自动设定，种子 / 章纲 / 写作 / 评审全程注入。建书后先来这里填，再点「运行」。</span></div>'+
 '<div class="card"><div class="cb">'+
 '<label class="nm-lab">世界观补充（世界规则、基调、独特设定——想多具体就多具体）</label>'+
 '<textarea class="fin" rows="3" id="nm-wv" oninput="NMAN.m.worldview=this.value" placeholder="例：雨夜的城市有一家当铺，只在子时开门；收的不是钱，是人舍不得又留不住的东西…">'+esc(m.worldview||'')+'</textarea>'+
 '<label class="nm-lab" style="margin-top:10px">主线补充（你定的故事走向、结局方向）</label>'+
 '<textarea class="fin" rows="2" id="nm-ml" oninput="NMAN.m.mainline=this.value" placeholder="例：弟弟的记忆是最终抵押品；结局当铺关门，姐姐留在雨夜里">'+esc(m.mainline||'')+'</textarea>'+
 '</div></div>';
 h+='<div class="nm-head"><b>角色卡</b><span class="hint">名字 + 任何一栏，机器写作时全程遵守</span><span style="flex:1"></span><button class="btn sm pri" onclick="nmAdd(\'characters\')">＋ 添加角色</button></div>';
 h+=m.characters.length?m.characters.map((c,i)=>nmCard('角色 '+(i+1),'characters',i,
  nmIn('characters',i,'name','名字')+
  '<span><label class="nm-lab">定位</label><select class="nm-in" onchange="nmSet(\'characters\','+i+',\'role\',this.value)">'+NM_ROLES.map(r=>'<option '+(c.role===r?'selected':'')+'>'+r+'</option>').join('')+'</select></span>'+
  nmIn('characters',i,'appearance','外貌特征')+
  nmIn('characters',i,'personality','性格')+
  nmIn('characters',i,'speech','口癖 / 说话风格')+
  nmIn('characters',i,'relations','与他人的关系')+
  nmIn('characters',i,'secret','秘密 / 真实目的',1)+
  nmIn('characters',i,'notes','备注',1),!c.enabled)).join(''):'<div class="hint" style="padding:6px 2px">还没有角色卡</div>';
 h+='<div class="nm-head"><b>设定卡</b><span class="hint">力量体系 / 规则 / 地理 / 组织 / 道具 / 历史…</span><span style="flex:1"></span><button class="btn sm pri" onclick="nmAdd(\'settings\')">＋ 添加设定</button></div>';
 h+=m.settings.length?m.settings.map((s,i)=>nmCard('设定 '+(i+1),'settings',i,
  '<span><label class="nm-lab">类型</label><select class="nm-in" onchange="nmSet(\'settings\','+i+',\'type\',this.value)">'+NM_TYPES.map(t=>'<option '+(s.type===t?'selected':'')+'>'+t+'</option>').join('')+'</select></span>'+
  nmIn('settings',i,'name','设定名')+
  '<span class="full"><label class="nm-lab">内容</label><textarea class="fin" rows="2" oninput="nmSet(\'settings\','+i+',\'content\',this.value)" placeholder="例：当铺三不收——不收活物；不收回忆的原件；不收超过七年的债">'+esc(String(s.content||''))+'</textarea></span>',!s.enabled)).join(''):'<div class="hint" style="padding:6px 2px">还没有设定卡</div>';
 h+='<div class="nm-head"><b>时间线</b><span class="hint">定好的事件先后，行文与章纲不得矛盾（填 0 或「前」= 开局之前）</span><span style="flex:1"></span><button class="btn sm pri" onclick="nmAdd(\'timeline\')">＋ 添加事件</button></div>';
 h+=m.timeline.length?'<div class="nm-card">'+m.timeline.map((t,i)=>
  '<div class="nm-row">'+
  '<span class="r-ch"><input class="nm-in" value="'+esc(String(t.ch==null?'':t.ch))+'" placeholder="第几章" oninput="nmSet(\'timeline\','+i+',\'ch\',this.value)"></span>'+
  '<span class="r-when"><input class="nm-in" value="'+esc(String(t.when||''))+'" placeholder="时间点" oninput="nmSet(\'timeline\','+i+',\'when\',this.value)"></span>'+
  '<span class="r-ev"><input class="nm-in" value="'+esc(String(t.event||''))+'" placeholder="发生了什么" oninput="nmSet(\'timeline\','+i+',\'event\',this.value)"></span>'+
  '<span class="r-nt"><input class="nm-in" value="'+esc(String(t.notes||''))+'" placeholder="备注" oninput="nmSet(\'timeline\','+i+',\'notes\',this.value)"></span>'+
  '<button class="nm-del" onclick="nmDel(\'timeline\','+i+')">✕</button></div>').join('')+'</div>':'<div class="hint" style="padding:6px 2px">还没有时间线事件</div>';
 h+='<div class="btns" style="margin-top:14px"><button class="btn pri" onclick="saveNManual()">保存设定集</button><span class="hint" style="align-self:center">保存后，下一次生成（种子 / 章纲 / 写作）即生效</span></div>';
 $('#nv-manual').innerHTML=h}
function nmSet(sec,i,k,v){if(NMAN.m&&NMAN.m[sec]&&NMAN.m[sec][i])NMAN.m[sec][i][k]=v}
function nmToggle(sec,i,v){NMAN.m[sec][i].enabled=v;renderNManual()}
function nmDel(sec,i){NMAN.m[sec].splice(i,1);renderNManual()}
function nmAdd(sec){
 if(sec==='characters')NMAN.m.characters.push({name:'',role:'配角',appearance:'',personality:'',speech:'',relations:'',secret:'',notes:'',enabled:true});
 if(sec==='settings')NMAN.m.settings.push({type:'其他',name:'',content:'',enabled:true});
 if(sec==='timeline')NMAN.m.timeline.push({ch:'',when:'',event:'',notes:''});
 renderNManual();
 setTimeout(()=>{const box=$('#nv-manual');const ins=box.querySelectorAll('.nm-in');if(ins.length)ins[ins.length-1].focus()},50)}
async function loadNManual(){const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/manual').catch(()=>null);
 if(!r||r.error){$('#nv-manual').innerHTML='<div class="hint">'+((r&&r.error)||'读取失败')+'</div>';return}
 NMAN.m=r.manual||{};NMAN.lib=r.lib||{};
 ['worldview','mainline'].forEach(k=>{if(typeof NMAN.m[k]!=='string')NMAN.m[k]=''});
 ['characters','settings','timeline'].forEach(k=>{if(!Array.isArray(NMAN.m[k]))NMAN.m[k]=[]});
 renderNManual()}
async function saveNManual(){if(!NMAN.m)return;
 const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/manual-save','POST',{manual:NMAN.m}).catch(e=>({error:String(e)}));
 toast(r.ok?'设定集已保存，下一次生成即生效':(r.error||'失败'),r.ok?'ok':'err')}

/* 书页阅读器 */
const RD={chapters:[],no:null};
async function openRead(jump){openModal('m-read');const d=await api('/api/books/'+encodeURIComponent(NB.cur)+'/read');
 if(d.error){toast(d.error,'err');return}
 RD.chapters=d.chapters||[];$('#rd-title').textContent='《'+d.title+'》';$('#rd-stage').textContent=STAGE_TXT[d.stage]||d.stage||'';
 renderToc();if(jump)loadCh(jump)}
function renderToc(){const tw=RD.chapters.reduce((s,c)=>s+(c.words||0),0);
 $('#rd-toc').innerHTML='<div class="hint" style="padding:4px 12px;font-weight:800">目录 · '+RD.chapters.length+' 章 · '+tw+' 字</div>'+
 RD.chapters.map(c=>'<div class="toc-item'+(c.no===RD.no?' on':'')+'" onclick="loadCh('+c.no+')"><span class="no">'+c.no+'</span><span>'+esc(c.title)+'</span><span class="ld"></span><span style="font-size:11px;color:var(--ink3);white-space:nowrap">'+(c.words?c.words+'字':'未生成')+(c.archived?' ✓':'')+'</span></div>').join('')}
async function loadCh(no){RD.no=no;renderToc();
 const r=await api('/api/books/'+encodeURIComponent(NB.cur)+'/chapter/'+no);
 const c=RD.chapters.find(x=>x.no===no)||{};
 $('#rd-body').innerHTML=r.error?'<div class="hint">'+esc(r.error)+'</div>':
  '<h2 style="margin-bottom:18px;font:800 20px var(--serif)">第'+no+'章 · '+esc(r.title||c.title||'')+'</h2><div class="prose">'+esc(r.final||r.text||'')+'</div>'}

/* ============ 搬运引擎 ============ */
const MB={repo:null,items:[],states:['collected','ready_review','approved','queued','publishing','ready_publish_manual','published','rejected','collect_failed'],cur:null};
async function loadMList(){const d=await api('/api/media/repos');const box=$('#m-repos');if(!box)return;
 if(!(d.repos||[]).length){box.innerHTML='<div class="empty"><span class="big">还没有采集仓库</span>点「新建仓库」，填个关键词，采集就会自己跑。</div>';return}
 box.innerHTML='';
 (d.repos||[]).forEach(r=>{const c=document.createElement('div');c.className='mrepo-card lift';
  const sch=r.schedule&&r.schedule.enabled?('每日 '+r.schedule.time):'手动';
  c.innerHTML='<h4>'+esc(r.title)+'<span class="tag o">'+esc(r.source&&r.source.type||r.type||'video')+'</span></h4>'+
   '<div class="kv"><span class="k">关键词</span><span>'+esc(r.source&&r.source.keyword||r.keyword||'—')+'</span>'+
   '<span class="k">调度</span><span>'+sch+'</span><span class="k">编号</span><span class="code hint">'+r.repo_id+'</span></div>'+
   '<div class="btns"><button class="btn sm pri" onclick="event.stopPropagation();openCollect(\''+r.repo_id+'\')">采集一批</button></div>';
  c.onclick=()=>enterM(r.repo_id);box.appendChild(c)});
 stag(box)}
async function enterM(rid){MB.repo=rid;$('#mv-list').style.display='none';$('#mv-pane').style.display='';nav('media');
 const d=await api('/api/media/repos');const r=(d.repos||[]).find(x=>x.repo_id===rid)||{};
 $('#mc-id').textContent=rid;$('#mc-title').textContent=r.title||'';
 const sel=$('#mw-state');const cv=sel.value;sel.innerHTML='<option value="">全部状态</option>'+MB.states.map(s=>'<option value="'+s+'">'+mState(s)+'</option>').join('');sel.value=cv;
 loadMWorks();loadMSkills();
 const sch=r.schedule&&r.schedule.enabled;
 $('#mconf-kv').innerHTML=[['仓库编号',rid],['名称',r.title||''],['来源',(r.source&&r.source.type)||'video'],['关键词',(r.source&&r.source.keyword)||''],['每轮采集',(r.source&&r.source.per_run)||r.per_run||''],['调度',sch?('每日 '+(r.schedule.time||'')):'手动']]
  .map(x=>'<span class="k">'+x[0]+'</span><span class="code">'+esc(String(x[1]))+'</span>').join('')}
function exitM(){MB.repo=null;$('#mv-pane').style.display='none';$('#mv-list').style.display='';loadMList()}
$('#mw-state').onchange=()=>{PGS.mw=1;loadMWorks()};
async function loadMWorks(){if(!MB.repo)return;
 const d=await api('/api/media/list?state='+encodeURIComponent($('#mw-state').value||'')+'&repo='+encodeURIComponent(MB.repo));
 MB.items=d.works||[];PGS.mw=1;renderMW()}
function renderMW(){const box=$('#mw-list');const PER=20;
 const pages=Math.max(1,Math.ceil(MB.items.length/PER));if((PGS.mw||1)>pages)PGS.mw=pages;PGS.mw=PGS.mw||1;
 const page=MB.items.slice((PGS.mw-1)*PER,PGS.mw*PER);
 box.innerHTML='<div class="hint" style="padding:4px 8px">作品 · '+MB.items.length+' 条</div>'+
  page.map(w=>'<div class="mwork" data-id="'+w.work_id+'">'+
   (w.thumb?'<img class="mthumb" src="api/media/work/'+encodeURIComponent(w.work_id)+'/thumb" loading="lazy">':'<div class="mthumb"></div>')+
   '<div class="mbody2"><b title="'+esc(w.title)+'">'+esc(w.title||'(无标题)')+'</b>'+
   '<span class="hint">@'+esc(w.uploader||'?')+(w.duration?' · '+w.duration+'s':'')+'</span>'+
   '<div><span class="tag '+mTag(w.state)+'">'+mState(w.state)+'</span></div></div></div>').join('')||
  '<div class="hint" style="padding:14px 8px">这个仓库还没有作品：点右上「采集一批」试试</div>';
 if(pages>1)drawPG('#mw-pg','mw',MB.items.length,PER,renderMW);
 box.querySelectorAll('.mwork').forEach(el=>el.onclick=()=>openMWork(el.dataset.id));
 stag(box)}
async function openMWork(wid){const w=MB.items.find(x=>x.work_id===wid);if(!w)return;
 openModal('m-work');$('#wk-title').textContent=w.title||wid;
 $('#wk-tag').innerHTML='<span class="tag '+mTag(w.state)+'">'+mState(w.state)+'</span>';
 $('#wk-body').innerHTML='<div class="kv">'+[['作品编号',w.work_id],['时长',(w.duration||'—')+' 秒'],['关键词',w.keyword||'—'],['授权登记',w.license?'已登记':'未登记']].map(r=>'<span class="k">'+r[0]+'</span><span class="code">'+esc(String(r[1]))+'</span>').join('')+'</div>'+
  (w.thumb?'<div style="margin-top:12px"><img src="api/media/work/'+encodeURIComponent(wid)+'/thumb" style="max-width:100%;border-radius:10px;border:1px solid var(--line)"></div>':'');
 const F=$('#wk-foot');F.innerHTML='';
 const mk=(t,fn,cls)=>{const b=document.createElement('button');b.className='btn sm '+(cls||'');b.textContent=t;b.onclick=fn;F.appendChild(b)};
 if(w.state==='ready_review')mk('✓ 放行进发布队列',()=>mActionM({action:'queue',work_ids:[wid]}),'pri');
 if(w.state==='ready_review')mk('淘汰',()=>mActionM({action:'reject',work_ids:[wid]}));
 if(w.state==='approved'||w.state==='queued')mk('确认发布（走本机代理）',()=>mActionM({action:'autopub',work_ids:[wid]}),'pri');
 mk('删除',()=>mActionM({action:'delwork',work_id:wid}),'red')}
async function mActionM(body){const r=await api('/api/media/action','POST',body);
 toast(r.ok?(r.msg||'完成'):(r.error||'失败'),r.ok?'ok':'err');loadMWorks();refreshInbox(true)}
function openCollect(rid){const repo=rid||MB.repo;if(!repo){toast('先进入一个仓库，或从仓库卡片点采集','err');return}
 MB.repo=repo;$('#col-repo').textContent=repo;openModal('m-collect')}
async function submitCollect(){const r=await api('/api/media/collect','POST',{keyword:$('#col-kw').value.trim(),repo_id:MB.repo,type:'video',n:parseInt($('#col-n').value)||5});
 toast(r.ok?(r.msg||'采集已启动'):(r.error||'失败'),r.ok?'ok':'err');closeModal('m-collect');setTimeout(loadMWorks,1500)}
function openMNew(){openModal('m-mnew')}
async function submitMNew(){const t=$('#mn-title').value.trim();if(!t){toast('给仓库起个名','err');return}
 const id='r_'+Date.now().toString(36);
 const r=await api('/api/media/repo','POST',{repo:{repo_id:id,title:t,source:{type:$('#mn-src').value,keyword:$('#mn-kw').value.trim(),per_run:parseInt($('#mn-n').value)},schedule:$('#mn-sched').value==='每日定时'?{enabled:true,freq:'daily',time:'17:03'}:undefined}});
 toast(r.ok?'仓库建好了':(r.error||'失败'),r.ok?'ok':'err');closeModal('m-mnew');loadMList()}
async function delMRepo(){if(!confirm('删除仓库 '+MB.repo+'？仓库里的作品不受影响，但调度会停。'))return;
 const r=await api('/api/media/repo/del','POST',{repo_id:MB.repo});toast(r.ok?'已删除':(r.error||'失败'),r.ok?'ok':'err');exitM()}
const MSK={list:[],cur:0};
async function loadMSkills(){const d=await api('/api/media/mskills?repo='+encodeURIComponent(MB.repo));MSK.list=d.skills||[];
 $('#msk-note').textContent='共 '+MSK.list.length+' 个';
 $('#msk-list').innerHTML=MSK.list.map((s,i)=>'<div class="skl" data-i="'+i+'"><div><div class="fn code">'+esc(s.file)+'</div><div class="fu">'+esc(s.desc||'')+'</div></div><span class="sp"></span>'+
  (s.has_local?'<span class="tag '+(s.is_modified?'w':'')+'">副本</span>':'<span class="hint">用全局</span>')+'</div>').join('');
 $$('#msk-list .skl').forEach(el=>el.onclick=async()=>{MSK.cur=+el.dataset.i;const s=MSK.list[MSK.cur];
  const r=await api('/api/media/mskill-ops','POST',{op:'read',repo:MB.repo,of:s.file});
  $('#med-file').textContent=s.file;$('#med').value=r.content||''});
 if(MSK.list.length){const s=MSK.list[0];const r=await api('/api/media/mskill-ops','POST',{op:'read',repo:MB.repo,of:s.file}).catch(()=>({}));
  $('#med-file').textContent=s.file;$('#med').value=r.content||'';MSK.cur=0}}
async function mskillSave(){const s=MSK.list[MSK.cur];if(!s)return;
 const r=await api('/api/media/mskill/'+encodeURIComponent(s.file),'POST',{content:$('#med').value,repo:MB.repo});
 toast(r.ok?'已保存仓库副本':(r.error||'失败'),r.ok?'ok':'err')}
async function mskillSync(){const r=await api('/api/media/mskill-ops','POST',{op:'sync',repo:MB.repo});toast(r.ok?'已同步':(r.error||'失败'),r.ok?'ok':'err');loadMSkills()}
async function mskillFollow(){const r=await api('/api/media/mskill-ops','POST',{op:'follow',repo:MB.repo});toast(r.ok?'已恢复跟随全局':(r.error||'失败'),r.ok?'ok':'err');loadMSkills()}

/* ============ 自动售货机 ============ */
const GB={repo:null,items:[],states:['sourced','vetted','productized','reviewed','listed','selling','fulfilled','blocked'],cur:null};
async function loadGList(){const d=await api('/api/goods/repos');const box=$('#g-repos');if(!box)return;
 if(!(d.repos||[]).length){box.innerHTML='<div class="empty"><span class="big">货柜还空着</span>点「新建货柜」，AI 自产一批货，打包好等上架。</div>';return}
 box.innerHTML='';
 (d.repos||[]).forEach(r=>{const c=document.createElement('div');c.className='mrepo-card lift';
  c.innerHTML='<h4>'+esc(r.title)+'<span class="tag t">'+(r.channel==='purchase'?'授权采购':'AI 自产')+'</span></h4>'+
   '<div class="kv"><span class="k">货物</span><span>'+(r.works||0)+' 件</span><span class="k">编号</span><span class="code hint">'+r.repo_id+'</span></div>';
  c.onclick=()=>enterG(r.repo_id);box.appendChild(c)});
 stag(box)}
async function enterG(rid){GB.repo=rid;$('#gv-list').style.display='none';$('#gv-pane').style.display='';nav('goods');
 const d=await api('/api/goods/repos');const r=(d.repos||[]).find(x=>x.repo_id===rid)||{};
 $('#gc-id').textContent=rid;$('#gc-title').textContent=r.title||'';
 const sel=$('#gw-state');const cv=sel.value;sel.innerHTML='<option value="">全部状态</option>'+GB.states.map(s=>'<option value="'+s+'">'+gState(s)+'</option>').join('');sel.value=cv;
 loadGWorks();loadGSkills();
 $('#gconf-kv').innerHTML=[['货柜编号',rid],['名称',r.title||''],['通道',r.channel||'selfgen'],['定价',r.price||'—'],['创建',r.created_at||'']]
  .map(x=>'<span class="k">'+x[0]+'</span><span class="code">'+esc(String(x[1]))+'</span>').join('')}
function exitG(){GB.repo=null;$('#gv-pane').style.display='none';$('#gv-list').style.display='';loadGList()}
$('#gw-state').onchange=()=>{PGS.gw=1;loadGWorks()};
async function loadGWorks(){if(!GB.repo)return;
 const d=await api('/api/goods/list?repo='+encodeURIComponent(GB.repo)+'&state='+encodeURIComponent($('#gw-state').value||''));
 GB.items=d.works||[];PGS.gw=1;renderGW()}
function renderGW(){const box=$('#gw-list');const PER=20;
 const pages=Math.max(1,Math.ceil(GB.items.length/PER));if((PGS.gw||1)>pages)PGS.gw=pages;PGS.gw=PGS.gw||1;
 const page=GB.items.slice((PGS.gw-1)*PER,PGS.gw*PER);
 box.innerHTML='<div class="hint" style="padding:4px 8px">货物 · '+GB.items.length+' 件</div>'+
  page.map(w=>'<div class="mwork" data-id="'+w.id+'"><div class="mbody2"><b>'+esc(w.title||w.topic||'(未命名)')+'</b>'+
   '<span class="hint">'+esc(w.type||'')+' · '+esc(w.created_at||'')+'</span>'+
   '<div style="display:flex;gap:4px;flex-wrap:wrap"><span class="tag '+mTag(w.state)+'">'+gState(w.state)+'</span>'+
   (w.listed?'<span class="tag g">在售</span>':'')+(w.delivery?'<span class="tag g">发货✓</span>':'<span class="tag">发货✗</span>')+'</div></div></div>').join('')||
  '<div class="hint" style="padding:14px 8px">货柜还没有货：点右上「AI 自产一批」试试</div>';
 if(pages>1)drawPG('#gw-pg','gw',GB.items.length,PER,renderGW);
 box.querySelectorAll('.mwork').forEach(el=>el.onclick=()=>openGWork(el.dataset.id));
 stag(box)}
async function openGWork(gid){GB.cur=gid;
 const w=await api('/api/goods/work/'+encodeURIComponent(gid)).catch(e=>null);
 if(!w||w.error){toast(w?w.error:'读取失败','err');return}
 const meta=w.meta||{},pr=w.product||{},note=w.note||{},xy=pr.xianyu||{};
 const tiers=pr.pricing||[];
 let pt=tiers.find(t=>String(t.label||t.name||'').indexOf('利润')>=0);
 const price=pt?pt.price:(tiers.length>1?tiers[1].price:(tiers.length?tiers[0].price:0));
 const del=(meta.delivery||{}).text||'';
 openModal('m-work');$('#wk-title').textContent=meta.topic||gid;
 $('#wk-tag').innerHTML='<span class="tag '+mTag(meta.state)+'">'+gState(meta.state)+'</span>';
 $('#wk-body').innerHTML=
  '<div class="kv">'+[['货物编号',gid],['类型',meta.type||''],['状态',gState(meta.state)||''],['建议挂价',price?('¥'+price):'待定价'],['发货内容',del?'已设 · 直发':'未设'],['创建',meta.created||'—']]
   .map(r=>'<span class="k">'+r[0]+'</span><span class="code">'+esc(String(r[1]))+'</span>').join('')+'</div>'+
  '<div class="hr"></div><div class="stepc"><h5><span class="num">卡</span>闲鱼商品卡（流水线已备好）</h5><b>'+esc(xy.title||meta.topic||'')+'</b>'+
  '<div class="hint">定价梯度：'+(tiers.map(t=>esc(String(t.label||t.name||''))+' ¥'+esc(String(t.price||''))).join(' · ')||'未定价（先「一键产好」）')+'</div>'+
  '<pre class="logstrip" style="display:block">'+esc(xy.desc||'（无描述）')+'</pre></div>'+
  '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;margin:8px 0">'+
   ['package/cover.png'].concat((w.ads_imgs||[]).map(x=>'ads/'+x)).map(f=>'<img src="/api/goods/work/'+encodeURIComponent(gid)+'/file/'+f+'" style="width:100%;border-radius:8px;border:1px solid var(--line)" onerror="this.remove()">').join('')+'</div>'+
  '<div class="stepc"><h5><span class="num">发</span>买家拿到手的内容'+(w.deliverable?'':'（未生成，先「一键产好」）')+'</h5><pre class="logstrip" style="display:block">'+esc((w.deliverable||'').slice(0,600)||'—')+'</pre></div>'+
  ((note.title||note.body)?'<div class="stepc"><h5><span class="num">引</span>引流笔记（小红书试吃版）</h5><b>'+esc(note.title||'')+'</b><pre class="logstrip" style="display:block">'+esc((note.body||'').slice(0,400))+'</pre></div>':'');
 const F=$('#wk-foot');F.innerHTML='';
 const mk=(t,fn,cls)=>{const b=document.createElement('button');b.className='btn sm '+(cls||'');b.textContent=t;b.onclick=fn;F.appendChild(b)};
 if(['sourced','vetted','productized'].includes(meta.state))mk('⚡ 一键产好放着',()=>{closeModal('m-work');gAction({action:'stage',gid})},'pri');
 if(meta.state==='reviewed')mk('🚀 上架闲鱼'+(price?('（¥'+price+'）'):''),()=>{if(confirm('发布上架到闲鱼？\n挂价 ¥'+(price||'9.9')+'（利润款）\n买家付款后自动直发全文')){closeModal('m-work');gAction({action:'xianyu-list',gid})}},'pri');
 if(meta.state==='listed'){
  const xl=(meta.listings||{}).xianyu;
  if(xl&&xl.url)mk('🔗 闲鱼在架',()=>window.open(xl.url,'_blank'));
  if(!del)mk('设发货（聊天直发）',()=>gAction({action:'link',gid,file:'deliverable',mode:'im_direct'}));}
 mk('AI 重产此货',()=>gAction({action:'selfgen-gid',gid}));
 mk('删除',()=>gAction({action:'delwork',gid}),'red')}
async function gAction(body){const r=await api('/api/goods/action','POST',body);
 if(r.output)alert(r.output);toast(r.ok?(r.msg||'完成'):(r.error||'失败'),r.ok?'ok':'err');loadGWorks();refreshInbox(true)}
function openSelfgen(){if(!GB.repo){toast('先进入一个货柜','err');return}$('#sg-repo').textContent=GB.repo;openModal('m-selfgen')}
async function submitSelfgen(){const t=$('#sg-topic').value.trim();if(!t){toast('先填主题，如：MBTI 式人格测试','err');return}
 const r=await api('/api/goods/new','POST',{repo:GB.repo,topic:t,n:parseInt($('#sg-n').value)||3,type:'quiz'});
 toast(r.ok?(r.msg||'生成已启动，几分钟后回来'):(r.error||'失败'),r.ok?'ok':'err');closeModal('m-selfgen');setTimeout(loadGWorks,1500)}
function openGNew(){openModal('m-gnew')}
async function submitGNew(){const t=$('#gn-title').value.trim();if(!t){toast('给货柜起个名','err');return}
 const id='r_'+Date.now().toString(36);
 const mode=document.querySelector('#gn-modes .modec.sel').dataset.m;
 const r=await api('/api/goods/repo','POST',{repo:{repo_id:id,title:t,channel:mode,price:1}});
 toast(r.ok?'货柜建好了':(r.error||'失败'),r.ok?'ok':'err');closeModal('m-gnew');loadGList()}
$$('#gn-modes .modec').forEach(b=>b.onclick=()=>{$$('#gn-modes .modec').forEach(x=>x.classList.remove('sel'));b.classList.add('sel')});
async function delGRepo(){if(!confirm('删除货柜 '+GB.repo+'？'))return;
 const r=await api('/api/goods/repo/del','POST',{repo_id:GB.repo});toast(r.ok?'已删除':(r.error||'失败'),r.ok?'ok':'err');exitG()}
const GSK={list:[],cur:0};
async function loadGSkills(){const d=await api('/api/goods/skills?repo='+encodeURIComponent(GB.repo));GSK.list=d.skills||[];
 $('#gsk-note').textContent='共 '+GSK.list.length+' 个';
 $('#gsk-list').innerHTML=GSK.list.map((s,i)=>'<div class="skl" data-i="'+i+'"><div><div class="fn code">'+esc(s.file)+'</div><div class="fu">'+esc(s.desc||'')+'</div></div><span class="sp"></span>'+
  (s.has_local?'<span class="tag '+(s.is_modified?'w':'')+'">副本</span>':'<span class="hint">用全局</span>')+'</div>').join('');
 $$('#gsk-list .skl').forEach(el=>el.onclick=async()=>{GSK.cur=+el.dataset.i;const s=GSK.list[GSK.cur];
  const r=await api('/api/goods/skill-ops','POST',{op:'read',repo:GB.repo,of:s.file});
  $('#ged-file').textContent=s.file;$('#ged').value=r.content||''});
 if(GSK.list.length){const s=GSK.list[0];const r=await api('/api/goods/skill-ops','POST',{op:'read',repo:GB.repo,of:s.file}).catch(()=>({}));
  $('#ged-file').textContent=s.file;$('#ged').value=r.content||'';GSK.cur=0}}
async function gskillSave(){const s=GSK.list[GSK.cur];if(!s)return;
 const r=await api('/api/goods/skill/'+encodeURIComponent(s.file),'POST',{content:$('#ged').value,repo:GB.repo});
 toast(r.ok?'已保存货柜副本':(r.error||'失败'),r.ok?'ok':'err')}
async function gskillSync(){const r=await api('/api/goods/skill-ops','POST',{op:'sync',repo:GB.repo});toast(r.ok?'已同步':(r.error||'失败'),r.ok?'ok':'err');loadGSkills()}
async function gskillFollow(){const r=await api('/api/goods/skill-ops','POST',{op:'follow',repo:GB.repo});toast(r.ok?'已恢复跟随全局':(r.error||'失败'),r.ok?'ok':'err');loadGSkills()}

/* ============ 发货机器人 ============ */
async function loadBot(){
 const box=$('#bot-goods');if(!box)return;skel(box,2);
 const d=await api('/api/goods/bot').catch(()=>null);
 if(!d||d.error){box.innerHTML='<span class="hint">'+((d&&d.error)||'读取失败')+'</span>';return}
 const svc=$('#bot-svc');
 svc.innerHTML=d.service==='active'?'<span class="dot g"></span> 运行中（服务器常驻）':
  d.service==='unknown'?'<span class="dot y"></span> 本地模式（服务器上看运行状态）':
  '<span class="dot y"></span> 未运行';
 const lg=$('#bot-log');lg.textContent=(d.log||[]).slice(-25).join('\n')||'暂无日志——机器人安静待命中';
 window._BOTG=d.goods||[];
 box.innerHTML=window._BOTG.length?window._BOTG.map((g,i)=>{const k='bg'+i;
  return '<div class="card lift" style="margin-bottom:12px"><div class="ch"><span class="t">'+esc(g.title)+'</span>'+
   (g.price?'<span class="tag t">¥'+esc(String(g.price))+'</span>':'')+
   (g.url?'<a class="btn sm ghost" href="'+esc(g.url)+'" target="_blank">在架 ↗</a>':'')+
   '<span class="sp"></span>'+
   '<label style="font-size:12px;color:var(--ink2);display:flex;gap:7px;align-items:center;cursor:pointer"><input type="checkbox" id="bt-on-'+k+'" '+(g.cfg.enabled?'checked':'')+'> 启用自动发货</label></div>'+
   '<div class="cb">'+
   '<label class="fl" style="margin-top:0">发货内容（买家付款后自动发到聊天）</label>'+
   '<textarea class="fin" id="bt-dv-'+k+'" rows="4" spellcheck="false">'+esc(g.cfg.delivery_text)+'</textarea>'+
   '<label class="fl">自动回复（买家咨询时自动回 · 每个会话 6 小时至多一次）</label>'+
   '<textarea class="fin" id="bt-ar-'+k+'" rows="2" spellcheck="false" placeholder="例：拍下后机器人秒发全部内容到聊天里；有问题直接留言，看到就回～">'+esc(g.cfg.auto_reply)+'</textarea>'+
   '<div class="btns" style="margin-top:8px"><button class="btn sm pri" onclick="saveBotCfg('+i+')">保存配置</button><span class="hint" style="align-self:center">保存后下一轮扫单生效（≤2 分钟）</span></div>'+
   '</div></div>'}).join(''):
  '<div class="empty"><span class="big">还没有在售货物</span>货在验收台上架后会自动出现在这里，回来填发货内容和自动回复就行。</div>';
 const dl=$('#bot-deliv');
 dl.innerHTML=(d.deliveries||[]).slice().reverse().map(x=>'<div style="display:flex;gap:8px;padding:5px 0;font-size:12.5px;align-items:center"><span class="code">'+esc(x.order)+'</span><span class="hint" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">'+esc(x.t||'')+' · '+esc(x.gid||'')+'</span><span class="tag '+(x.stage==='confirmed'?'g':x.stage==='sent'?'w':'b')+'">'+(x.stage==='confirmed'?'已发货确认':x.stage==='sent'?'内容已发':'处理中')+'</span></div>').join('')||'<span class="hint">暂无发货记录——有订单成交会自动出现在这里</span>'}
async function saveBotCfg(i){
 const g=window._BOTG[i];if(!g)return;const k='bg'+i;
 const r=await api('/api/goods/bot-save','POST',{gid:g.gid,
  enabled:document.getElementById('bt-on-'+k).checked,
  auto_reply:document.getElementById('bt-ar-'+k).value,
  delivery_text:document.getElementById('bt-dv-'+k).value}).catch(e=>({error:String(e)}));
 toast(r.ok?'已保存，机器人下一轮扫单生效':(r.error||'失败'),r.ok?'ok':'err');
 if(r.ok)loadBot()}

/* ============ SKILL 库 ============ */
async function loadSlib(){const d=await api('/api/skills');
 const w=$('#slib');w.innerHTML='<div class="hint" style="padding:6px 2px 10px">这里是各条流水线的「大脑」提示词。全局版本是母本，每本书 / 每个仓库可以拉副本自己改。</div>';
 const g=document.createElement('div');g.className='hint';g.style.cssText='margin:8px 6px 4px;font:800 12px var(--serif);color:var(--ink2)';g.textContent='📚 小说（全局 '+((d.skills||[]).length)+'）';w.appendChild(g);
 (d.skills||[]).forEach(s=>{const r=document.createElement('div');r.className='skl';
  r.innerHTML='<div><div class="fn code">'+esc(s.file)+'</div><div class="fu">'+esc(s.desc||'')+'</div></div><span class="sp"></span><span class="tag v">全局</span>';w.appendChild(r)});
 [['/api/media/mskills','🎬 搬运','o','media'],['/api/goods/skills','📦 货物','t','goods']].forEach(async([u,label,cls,view])=>{
  const dd=await api(u).catch(()=>({}));const list=dd.skills||[];
  const g2=document.createElement('div');g2.className='hint';g2.style.cssText='margin:14px 6px 4px;font:800 12px var(--serif);color:var(--ink2)';g2.textContent=label+'（全局 '+list.length+'）';w.appendChild(g2);
  list.forEach(s=>{const r=document.createElement('div');r.className='skl';
   r.innerHTML='<div><div class="fn code">'+esc(s.file)+'</div><div class="fu">'+esc(s.desc||'')+'</div></div><span class="sp"></span><span class="tag '+cls+'">去对应线编辑</span>';
   r.onclick=()=>nav(view);w.appendChild(r)})})}

/* ============ 台账 ============ */
async function loadLedger(){const d=await api('/api/goods/ledger');
 const lg=d.ledger||{};const sales=lg.sales||[],buy=lg.purchases||[];
 const inc=sales.reduce((s,x)=>s+(+x.amount||0),0),cost=buy.reduce((s,x)=>s+(+x.cost||+x.amount||0),0);
 $('#lg-sum').textContent='销售 '+sales.length+' 笔 ¥'+inc.toFixed(1)+' · 采购 '+buy.length+' 笔 ¥'+cost.toFixed(1)+' · 净 ¥'+(inc-cost).toFixed(1);
 const rows=[...sales.map(x=>({t:x.t||x.time||'',k:'销售',n:x.title||x.gid||'',a:(+x.amount||0),c:true})),
  ...buy.map(x=>({t:x.t||x.time||'',k:'采购',n:x.title||'',a:-(+x.cost||+x.amount||0)}))].sort((a,b)=>(b.t||'').localeCompare(a.t||''));
 $('#lg-body').innerHTML=rows.map(r=>'<tr><td class="mono code">'+esc(r.t)+'</td><td><span class="tag '+(r.c?'t':'w')+'">'+r.k+'</span></td><td>'+esc(r.n)+'</td><td class="n mono" style="font-weight:700;color:'+(r.a>0?'var(--ok)':'var(--ink2)')+'">'+(r.a>0?'+':'−')+'¥'+Math.abs(r.a).toFixed(2)+'</td></tr>').join('')||'<tr><td colspan="4" class="hint">还没有流水 · 第一单进来就会记在这里</td></tr>';
 const dv=d.deliveries||{};const dk=Object.keys(dv);
 $('#lg-deliv').innerHTML=dk.slice(-10).map(k=>'<div style="padding:3px 0" class="code">'+esc(k)+' → '+esc(JSON.stringify(dv[k]).slice(0,80))+'</div>').join('')||'<span class="hint">暂无自动发货记录</span>'}

/* ============ 任务调度 / 账号 ============ */
async function loadTasks(){
 const [mt,mr]=await Promise.all([api('/api/media/tasks').catch(()=>({})),api('/api/media/repos').catch(()=>({repos:[]}))]);
 const tq=mt.tasks||mt.queue||[];
 const q=$('#tk-queue');
 q.innerHTML=(Array.isArray(tq)?tq:[]).map(t=>'<div style="display:flex;align-items:center;gap:10px;padding:8px 12px;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;font-size:12.5px;background:var(--card)">'+
  '<b>'+esc(t.label||t.title||t.id||'任务')+'</b>'+
  '<span class="tag '+(t.status==='done'?'g':t.status==='running'?'b':'w')+'">'+esc(t.status||'pending')+'</span>'+
  '<span class="hint">'+esc(t.started_at||t.at||'')+'</span><span style="flex:1"></span>'+
  (t.status!=='done'?'<span class="hint">进行中…</span>':'')+'</div>').join('')||'<span class="hint">当前没有排队任务——都是即来即走</span>';
 const rows=(mr.repos||[]).filter(r=>r.schedule&&r.schedule.enabled).map(r=>
  '<tr><td class="code">'+r.repo_id+'</td><td>'+esc(r.source&&r.source.keyword||'')+'</td><td>'+esc(r.schedule.freq||'daily')+'</td><td class="mono">'+esc(r.schedule.time||'')+'</td><td class="n mono">'+(r.schedule.count||r.source&&r.source.per_run||'')+'</td></tr>').join('');
 $('#tk-sched').innerHTML=rows||'<tr><td colspan="5" class="hint">没有定时仓库 · 新建仓库时选「每日定时」即可</td></tr>'}
async function loadAccts(){
 const c=await api('/api/config');window.__CFG=c;const llm=c.llm||{},em=c.email||{},im=c.imap||{},xh=c.xhs||{};
 const keyOK=!!(llm.api_key&&llm.api_key.length>5);
 const rows=[
  ['AI 接口 · '+(llm.model||''),keyOK?'ok':'warn',keyOK?('已配置 · '+(llm.base_url||'')):'api_key 未配置——流水线会以干跑模式跑，不出真内容'],
  ['审核邮箱（SMTP）',(em.user&&em.auth_code)?'ok':'warn',(em.user&&em.auth_code)?(em.user+' → '+(em.to||em.user)):'未配置：批次完成不推邮件，直接在验收台确认'],
  ['邮件回执（IMAP）',(im.user&&im.auth_code)?'ok':'warn',(im.user&&im.auth_code)?im.user:'未配置：不能通过回邮件来确认'],
  ['小红书发布',(xh.enabled===true)?'ok':'info',xh.enabled?'服务器 Playwright 自动上传':'本机发布代理模式（推荐，扫码在自己电脑上发）'],
  ['闲鱼（fish.py）','info','登录态存在 store_goods/_xianyu_session.json · 失效就跑 python fish.py login 重新扫码'],
 ];
 $('#ac-body').innerHTML=rows.map(r=>'<tr><td><b>'+esc(r[0])+'</b></td><td><span class="tag '+(r[1]==='ok'?'g':r[1]==='warn'?'w':'')+'">'+(r[1]==='ok'?'✓ 正常':r[1]==='warn'?'待配置':'· 信息')+'</span></td><td class="hint">'+esc(r[2])+'</td></tr>').join('');
 const set=(id,v)=>{const el=document.getElementById(id);if(el&&v!=null)el.value=v};
 set('cf-lurl',llm.base_url);set('cf-lmodel',llm.model);set('cf-ltemp',llm.temperature);
 set('cf-ehost',em.smtp_host);set('cf-eport',em.smtp_port);set('cf-euser',em.user);set('cf-eto',em.to);
 set('cf-ihost',im.host);set('cf-iport',im.port);set('cf-iuser',im.user);
 const xs=document.getElementById('cf-xhs');if(xs)xs.value=String(xh.enabled===true)}
async function saveAccts(){
 const c=window.__CFG||await api('/api/config');
 c.llm=Object.assign({},c.llm,{base_url:$('#cf-lurl').value.trim(),model:$('#cf-lmodel').value.trim()});
 if($('#cf-ltemp').value.trim())c.llm.temperature=parseFloat($('#cf-ltemp').value)||c.llm.temperature;
 if($('#cf-lkey').value.trim())c.llm.api_key=$('#cf-lkey').value.trim();
 c.email={smtp_host:$('#cf-ehost').value.trim(),smtp_port:parseInt($('#cf-eport').value)||465,
  user:$('#cf-euser').value.trim(),auth_code:$('#cf-ecode').value.trim()||(c.email||{}).auth_code||'',
  to:$('#cf-eto').value.trim()};
 c.imap={host:$('#cf-ihost').value.trim(),port:parseInt($('#cf-iport').value)||993,
  user:$('#cf-iuser').value.trim(),auth_code:$('#cf-icode').value.trim()||(c.imap||{}).auth_code||''};
 c.xhs=Object.assign({},c.xhs,{enabled:$('#cf-xhs').value==='true'});
 const r=await api('/api/config','POST',c);
 toast(r.ok?'已保存，立即生效':(r.error||'保存失败'),r.ok?'ok':'err');loadAccts()}

/* ============ 启动 ============ */
loadDash();loadNList();loadMList();loadGList();refreshInbox(false);
if(location.hash){const v=location.hash.slice(1);if(TITLES[v])nav(v)}
</script>
</body>
</html>


"""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="PlanB 小说流水线可视化配置台")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    port, url = args.port, None
    for i in range(10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port + i), Handler)
            url = f"http://127.0.0.1:{port + i}"
            break
        except OSError:
            continue
    if not url:
        raise SystemExit("[错误] 8765~8774 端口均被占用")
    P = print
    P(f"[配置台] {url} （仅本机可访问，Ctrl+C 退出）")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        P("\n[退出] 配置台已关闭（流水线子进程不受影响，可重新打开查看）")


if __name__ == "__main__":
    main()
