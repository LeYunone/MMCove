#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PlanB 视频工厂 · 采集加工流水线
关键词 → YouTube 检索 → 下载入库（一作品一仓库）→ AI 小红书文案 + 转码
→ 授权台账 → 人工确认 → 发布（xhs_publish Playwright 或发布包兜底）

单文件；复用 novel.py 的 LLM/配置。yt-dlp 未安装或无代理时 --mock 干跑。
"""
import argparse
import json
import urllib.parse
import urllib.request
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import novel  # noqa: E402 —— 复用 LLM / load_config / extract_json / P

ROOT = novel.ROOT
MSTORE = ROOT / "store_media"
SKILL_DIR = ROOT / "skills" / "media"

MEDIA_DEF = {"proxy": "", "per_run": 5, "min_dur": 15, "max_dur": 600,
             "ytdlp": "yt-dlp", "ffmpeg": "ffmpeg", "attribution": True, "short_first": True}
XHS_DEF = {"enabled": False, "profile": str(MSTORE / ".xhs_profile")}


def P(msg=""):
    print(msg, flush=True)


def load_mcfg(cfg: dict):
    m = dict(MEDIA_DEF)
    m.update(cfg.get("media") or {})
    x = dict(XHS_DEF)
    x.update(cfg.get("xhs") or {})
    return m, x


def mcfg_set(cfg_path: Path, section: str, key: str, value):
    cfg = novel.load_config(cfg_path)
    cfg.setdefault(section, {})[key] = value
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 仓库

def safe_kw(kw: str) -> str:
    s = re.sub(r"[^\w一-鿿]+", "", kw.strip().lower())
    return s or "kw"


def index_path() -> Path:
    return MSTORE / "index.json"


def load_index() -> list:
    _ensure_migrated()
    f = index_path()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_index(idx: list):
    MSTORE.mkdir(parents=True, exist_ok=True)
    index_path().write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")


def index_upsert(meta: dict):
    idx = [i for i in load_index() if i["work_id"] != meta["work_id"]]
    idx.append({"work_id": meta["work_id"], "repo_id": meta.get("repo_id", ""),
                "keyword": meta["keyword"],
                "state": meta["state"], "title": meta["source"].get("title", ""),
                "uploader": meta["source"].get("uploader", ""),
                "source_id": meta["source"].get("id", ""),
                "license": meta["license"]["status"],
                "created_at": meta["created_at"]})
    save_index(idx)


def refresh_index_entry(wdir: Path):
    meta = json.loads((wdir / "meta.json").read_text(encoding="utf-8"))
    index_upsert(meta)


REPOS_DEF = {"title": "", "source": {"type": "video", "platform": "youtube", "keyword": "",
             "min_dur": 15, "max_dur": 240, "min_chars": 200, "max_chars": 3000},
             "target": {"platform": "xiaohongshu", "account": "", "mode": "manual"},
             "per_run": 5}

_MIGRATED = [False]


def repos_path() -> Path:
    return MSTORE / "repos.json"


def load_repos() -> list:
    f = repos_path()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_repos(l: list):
    MSTORE.mkdir(parents=True, exist_ok=True)
    repos_path().write_text(json.dumps(l, ensure_ascii=False, indent=2), encoding="utf-8")


def repo_dir(repo_id: str) -> Path:
    if any(x in repo_id for x in ("..", "/", "\\")) or not repo_id:
        raise SystemExit("[错误] 非法仓库ID")
    d = MSTORE / repo_id
    (d / "works").mkdir(parents=True, exist_ok=True)
    return d


def ensure_repo(repo_id: str, title: str = "") -> dict:
    for r in load_repos():
        if r["repo_id"] == repo_id:
            return r
    cfg = json.loads(json.dumps(REPOS_DEF))
    cfg.update({"repo_id": repo_id, "title": title or repo_id,
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S")})
    l = load_repos()
    l.append(cfg)
    save_repos(l)
    repo_dir(repo_id)
    snapshot_skills(repo_id)   # 对标小说建书：静态化全局 SKILL 副本
    return cfg


def migrate_flat():
    """老结构（store_media/<work_id>/）迁入 默认仓库/works/"""
    if not MSTORE.exists():
        return
    legacy = [d for d in MSTORE.iterdir() if d.is_dir() and (d / "meta.json").exists()]
    if not legacy:
        return
    ensure_repo("r_default", "默认仓库")
    wd = MSTORE / "r_default" / "works"
    wd.mkdir(parents=True, exist_ok=True)
    idx = load_index()
    for d in legacy:
        dest = wd / d.name
        if not dest.exists():
            shutil.move(str(d), str(dest))
        meta_f = dest / "meta.json"
        if meta_f.exists():
            m = json.loads(meta_f.read_text(encoding="utf-8"))
            m["repo_id"] = "r_default"
            meta_f.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        for i in idx:
            if i["work_id"] == d.name:
                i["repo_id"] = "r_default"
    save_index(idx)
    save_repos(load_repos())
    P(f"[迁移] {len(legacy)} 条老工程已并入 默认仓库")


def _ensure_migrated():
    if not _MIGRATED[0]:
        _MIGRATED[0] = True
        try:
            migrate_flat()
        except Exception as e:  # noqa: BLE001
            P(f"[迁移] 跳过（{e}）")


def work_dir(work_id: str) -> Path:
    for i in load_index():
        if i["work_id"] == work_id and i.get("repo_id"):
            d = MSTORE / i["repo_id"] / "works" / work_id
            if (d / "meta.json").exists():
                return d
            break
    d = MSTORE / work_id
    if (d / "meta.json").exists():
        return d
    raise SystemExit(f"[错误] 工程不存在：{work_id}")


def load_meta(wdir: Path) -> dict:
    return json.loads((wdir / "meta.json").read_text(encoding="utf-8"))


def save_meta(wdir: Path, meta: dict):
    (wdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    refresh_index_entry(wdir)


def set_state(wdir: Path, state: str):
    meta = load_meta(wdir)
    meta["state"] = state
    save_meta(wdir, meta)


def log_step(wdir: Path, action: str, payload: str, output: str):
    """执行会话归档：每动作一组 输入/输出 文件（同小说线 runs/ 风格，简化为平铺）"""
    rdir = wdir / "runs"
    rdir.mkdir(exist_ok=True)
    tag = time.strftime("%Y%m%d_%H%M%S")
    (rdir / f"{tag}_{action}.input.txt").write_text(str(payload), encoding="utf-8")
    (rdir / f"{tag}_{action}.output.txt").write_text(str(output), encoding="utf-8")


def probe_video(path) -> dict:
    """ffprobe 提取视频基本信息（时长/分辨率/编码/大小）"""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not Path(path).exists():
        return {}
    cmd = [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
        d = json.loads(r.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        return {}
    v = next((x for x in d.get("streams", []) if x.get("codec_type") == "video"), {})
    fmt = d.get("format", {})
    try:
        size = int(fmt.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {"duration_sec": round(float(fmt.get("duration") or v.get("duration") or 0), 1),
            "width": v.get("width"), "height": v.get("height"),
            "codec": v.get("codec_name"), "size_bytes": size}


def inspect_work(wdir: Path, mcfg: dict, entry: dict, dlog: str = "") -> tuple:
    """采集后体检：缩略图统一 thumb.jpg + ffprobe 基本信息 + info.json + 执行记录目录。
    按类型适配：video（转 jpg 封面+探测）、image（图即封面）、article（无媒体，记字数）。"""
    origin = wdir / "origin"
    meta = load_meta(wdir)
    styp = (meta["source"].get("type") or "video")
    ffmpeg = shutil.which(mcfg.get("ffmpeg") or "ffmpeg")
    thumb = ""
    media_name = ""
    if styp == "article":
        media_name = "article.md" if (origin / "article.md").exists() else ""
    elif styp == "image":
        img = origin / "image.jpg"
        if img.exists():
            media_name = "image.jpg"
            if not (origin / "thumb.jpg").exists():
                shutil.copyfile(img, origin / "thumb.jpg")
                thumb = "thumb.jpg"
    else:
        jpg = sorted(origin.glob("video*.jpg")) or sorted(origin.glob("*.jpg"))
        webp = sorted(origin.glob("*.webp"))
        if jpg:
            shutil.copyfile(jpg[0], origin / "thumb.jpg")
            thumb = "thumb.jpg"
        elif webp and ffmpeg:
            try:
                subprocess.run([ffmpeg, "-y", "-i", str(webp[0]), "-vf", "scale=480:-2",
                                str(origin / "thumb.jpg")], capture_output=True, timeout=60)
            except (subprocess.TimeoutExpired, OSError):
                pass
            thumb = "thumb.jpg" if (origin / "thumb.jpg").exists() else ""
        v = None
        for name in ("video.mp4", "video.mkv", "video.webm"):
            g = sorted(origin.glob(name))
            if g:
                v = g[0]
                break
        if v is None:
            g = [x for x in origin.glob("video.*") if x.suffix.lstrip(".") in ("mp4", "mkv", "webm")]
            v = g[0] if g else None
        if v:
            media_name = v.name
    probe_target = origin / media_name if (media_name and styp != "article") else None
    info = probe_video(probe_target) if probe_target else {}
    src = meta["source"]
    wc = 0
    if styp == "article" and (origin / "article.md").exists():
        wc = len((origin / "article.md").read_text(encoding="utf-8"))
    full = {"work_id": meta["work_id"], "repo_id": meta.get("repo_id", ""),
            "keyword": meta["keyword"], "type": styp,
            "platform": src.get("platform"), "source_url": src.get("url"),
            "uploader": src.get("uploader"), "upload_date": src.get("upload_date"),
            "title": src.get("title"), "desc": (src.get("desc") or "")[:1500],
            "duration_sec": info.get("duration_sec") or src.get("duration"),
            "width": info.get("width"), "height": info.get("height"),
            "codec": info.get("codec"), "size_bytes": info.get("size_bytes"),
            "word_count": wc, "view_count": src.get("view_count"),
            "license": meta["license"], "collected_at": meta["created_at"]}
    (origin / "info.json").write_text(json.dumps(full, ensure_ascii=False, indent=2), encoding="utf-8")
    meta["files"] = {"media": media_name, "thumb": thumb,
                     "size_bytes": info.get("size_bytes"), "width": info.get("width"),
                     "height": info.get("height"), "word_count": wc}
    save_meta(wdir, meta)
    rdir = wdir / "runs" / (time.strftime("%Y%m%d_%H%M%S") + "_collect")
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "input.txt").write_text(json.dumps(
        {"keyword": meta["keyword"], "type": styp, "action": "collect", "result": dlog,
         "search_entry": entry}, ensure_ascii=False, indent=2), encoding="utf-8")
    (rdir / "output.txt").write_text(json.dumps(full, ensure_ascii=False, indent=2), encoding="utf-8")
    if thumb:
        shutil.copyfile(origin / thumb, rdir / "thumb.jpg")
    shutil.copyfile(origin / "info.json", rdir / "info.json")
    shutil.copyfile(wdir / "meta.json", rdir / "meta.json")
    return thumb, full


def skill(name: str, **kw) -> str:
    """读 SKILL 提示词。repo_id 传入且仓库有副本时优先读副本，否则读全局（对标小说流水线）。"""
    p = None
    if kw.get("repo_id"):
        p = MSTORE / str(kw["repo_id"]) / "skills" / name
        if not p.exists():
            p = None
    if p is None:
        p = SKILL_DIR / name
    tpl = p.read_text(encoding="utf-8")
    for k, v in kw.items():
        tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


# ---------------------------------------------------------------- SKILL 体系（五环节，全局 skills/media/ + 仓库副本）
MEDIA_SKILLS = {
    "01_collect_video.md": """# SKILL · 视频搬运候选筛选

你是小红书选题策划。系统按关键词从 YouTube 检索到一批候选视频，你按「适合搬运到小红书发布」的程度排序，选出最优的 {count} 条。

【仓库关键词】{keyword}

【候选列表（JSON：id / 标题 / 作者 / 时长秒 / 播放量）】
{candidates}

## 筛选偏好
1. 标题有钩子（悬念 / 反差 / 情绪 / 数字），中文用户不点开也能被吸引；
2. 时长 15~90 秒优先（完播率高）；超过 3 分钟降权；
3. 播放量 1 万~500 万最佳（过高可能已被搬运过，过低内容质量风险大）；
4. 泛文化内容优先：搞笑 / 萌宠 / 美食 / 手工 / 奇闻；政治 / 时事 / 敏感议题直接排除；
5. 作者名含官方媒体 / 新闻机构的排除。

## 输出格式
只输出一个 JSON 数组（按优到劣排列的 id，最多 {count} 个），不要解释、不要代码块：

["id1", "id2", "id3"]
""",
    "02_collect_article.md": """# SKILL · 文章搬运候选筛选

你是小红书内容编辑。系统从 Reddit 版块抓到一批文字帖候选，你按「适合改写成小红书笔记」的程度排序，选出最优的 {count} 条。

【仓库关键词 / 版块】{keyword}

【候选列表（JSON：id / 标题 / 作者 / 正文摘要）】
{candidates}

## 筛选偏好
1. 故事性强 / 有情节 / 有反转的帖子优先（经验帖、真实经历、吐槽都好）；
2. 话题普适（爱情 / 职场 / 家庭 / 人际），中文读者无需文化背景也能共鸣；
3. 新闻类、政治类、争议敏感类直接排除；
4. 标题本身有钩子的优先。

## 输出格式
只输出一个 JSON 数组（按优到劣排列的 id，最多 {count} 个），不要解释：

["id1", "id2"]
""",
    "03_collect_image.md": """# SKILL · 图片搬运候选筛选

你是小红书图片编辑。系统从 Reddit 版块抓到一批图片帖候选，你按「适合发小红书图片笔记」的程度排序，选出最优的 {count} 条。

【仓库关键词 / 版块】{keyword}

【候选列表（JSON：id / 标题 / 作者 / 帖子热度）】
{candidates}

## 筛选偏好
1. 图片观感可预期（标题描述具体场景：萌宠 / 美食 / 风景 / 手工 / 设计）；
2. 纯文字梗图、需要英文语境才能懂的降权；
3. 新闻 / 政治 / 敏感内容排除。

## 输出格式
只输出一个 JSON 数组（按优到劣排列的 id，最多 {count} 个），不要解释：

["id1", "id2"]
""",
    "04_copy.md": """# SKILL · 小红书搬运文案生成

你是小红书爆款运营。用户搬运了一条海外平台内容到小红书发布，你根据原始信息生成发布所需的标题、正文和标签。只生成文案，不改内容。

## 输入信息

【搜索关键词】{keyword}

【原标题】{title}

【原简介】{desc}

【原作者】{uploader}

【来源链接】{url}

【时长】{duration} 秒

## 生成规则

1. 标题：不超过 20 个字符（小红书上限），带钩子——悬念/反差/数字/情绪四选一，禁止标题党到与内容无关。
2. 正文：100-200 字，分行短句，每行可用一个 emoji 开头；口语化、具体、有画面感；结尾留一个互动问题（引导评论）。
3. 标签：5-6 个，从最宽到最窄排列（如 #搞笑 #海外生活 #沙雕日常 #动物 #萌宠），第一个必须是 {keyword} 相关的大词。
4. 署名段（正文末尾固定追加，生成时不要自己加）：系统会自动追加"视频来源：YouTube @{uploader}"，你不用处理。
5. 语言：中文为主；原内容是英文时可保留 1-2 个简单英文词增加原味，但正文必须中文可读。
6. 反 AI 味：不用"值得一提的是/总而言之/仿佛/堪称"，不排比堆砌，不升华总结；句子长短交错，像真人发帖。

## 输出格式
只输出一个 JSON 对象，不要解释、不要 markdown 代码块：

{
  "title": "标题（≤20字符）",
  "body": "正文（分行用\\n）",
  "tags": ["#标签1", "#标签2", "#标签3", "#标签4", "#标签5"]
}
""",
    "05_publish.md": """# SKILL · 发布前终检

你是小红书发布质检员。系统即将发布以下文案，你做最后一道检查：能小修就小修，不要重写、不要改变语气风格。

【标题】{title}

【正文】{body}

【标签】{tags}

## 检查项
1. 标题 ≤ 20 个字符，超出则精简（保留钩子词）；
2. 正文 ≤ 1000 字，分行短句；删除"值得一提的是 / 总而言之 / 仿佛 / 堪称"等 AI 味词；
3. 标签 3~6 个，均以 # 开头，无重复；
4. 无敏感词 / 引流词（加微信 / 关注领取 / 点击链接 / 私信）；有则删掉所在句子；
5. 不新增内容，只做删减与微调。

## 输出格式
全部通过：{"pass": true}
需要修正：{"pass": false, "fixed": {"title": "…", "body": "…", "tags": ["#…"]}}
只输出 JSON，不要解释。
""",
}


def init_skills():
    """首次运行生成全局 SKILL 五件套（幂等：已有文件不覆盖）；
    旧版 01_copy.md 内容自动迁移为 04_copy.md。"""
    SKILL_DIR.mkdir(parents=True, exist_ok=True)
    old = SKILL_DIR / "01_copy.md"
    if old.exists() and not (SKILL_DIR / "04_copy.md").exists():
        shutil.copyfile(old, SKILL_DIR / "04_copy.md")
        old.unlink()
    for name in MEDIA_SKILLS:
        f = SKILL_DIR / name
        if not f.exists():
            f.write_text(MEDIA_SKILLS[name], encoding="utf-8")
            P(f"[SKILL] 初始化 {name}")


def snapshot_skills(repo_id: str):
    """仓库创建时静态化全局 SKILL 副本到 store_media/<repo>/skills/（对标小说建书）；
    已有副本不覆盖——之后仓库副本独立演化，UI 可同步/恢复跟随。"""
    init_skills()
    d = MSTORE / repo_id / "skills"
    if d.exists() and any(d.glob("*.md")):
        return
    d.mkdir(parents=True, exist_ok=True)
    for f in sorted(SKILL_DIR.glob("*.md")):
        shutil.copyfile(f, d / f.name)


def rank_candidates(cands: list, kw: str, n: int, repo_id: str, skill_file: str, llm) -> list:
    """采集 SKILL 接线：把检索候选交给 LLM 按 SKILL 偏好排序；LLM 不可用回落原顺序。"""
    if llm is None or getattr(llm, "mock", True) or len(cands) <= n:
        return cands
    try:
        brief = json.dumps([{ "id": c.get("id", ""), "title": (c.get("title") or "")[:70],
                              "uploader": (c.get("uploader") or "")[:30],
                              "duration": c.get("duration"),
                              "views": c.get("view_count") or 0} for c in cands[:40]],
                           ensure_ascii=False)
        prompt = skill(skill_file, repo_id=repo_id, keyword=kw, count=n, candidates=brief)
        raw = (llm.chat(prompt) or "").strip()
        order = None
        m = re.search(r"\[.*\]", raw, re.S)     # 排序输出是 JSON 数组（extract_json 只认对象）
        if m:
            try:
                order = json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        if order is None:
            order = novel.extract_json(raw)
        if isinstance(order, list):
            by = {str(c.get("id")): c for c in cands}
            out, seen = [], set()
            for i in [str(x) for x in order]:
                if i in by and i not in seen:
                    out.append(by[i])
                    seen.add(i)
            for c in cands:            # LLM 漏掉的按原顺序补尾
                if str(c.get("id")) not in seen:
                    out.append(c)
                    seen.add(str(c.get("id")))
            P(f"  [排序] 采集 SKILL 重排候选（选中 {min(len(out), n)}/{len(cands)}）")
            return out
    except Exception as e:  # noqa: BLE001
        P(f"  [排序] LLM 排序失败，回落默认顺序：{str(e)[:80]}")
    return cands


def publish_check(copy: dict, meta: dict, llm) -> dict:
    """发布 SKILL 接线：文案发布前终检，小修返回 fixed 合并结果；LLM 不可用原样返回。"""
    if llm is None or getattr(llm, "mock", True) or not copy:
        return copy
    try:
        prompt = skill("05_publish.md", repo_id=meta.get("repo_id", ""),
                       title=copy.get("title", ""),
                       body=(copy.get("body") or "")[:800],
                       tags=" ".join(copy.get("tags") or []))
        raw = (llm.chat(prompt) or "").strip()
        v = novel.extract_json(raw)
        if isinstance(v, dict) and v.get("pass") is False and isinstance(v.get("fixed"), dict):
            fixed = {k: v["fixed"][k] for k in ("title", "body", "tags")
                     if v["fixed"].get(k)}
            P("  [终检] 发布 SKILL 修正了文案")
            return {**copy, **fixed}
        P("  [终检] 发布 SKILL 通过")
    except Exception as e:  # noqa: BLE001
        P(f"  [终检] 跳过（{str(e)[:60]}）")
    return copy


# ---------------------------------------------------------------- yt-dlp 采集

def _deno_runtime() -> str:
    """yt-dlp 解 YouTube 签名挑战需要 JS runtime（deno）。返回 --js-runtimes 参数值，找不到返回空。"""
    deno = shutil.which("deno")
    if deno:
        return "deno"
    for p in (Path.home() / "AppData" / "Local" / "deno_bin" / "deno.exe",
              Path("/usr/local/bin/deno"), Path("/usr/bin/deno")):
        if p.exists():
            return "deno:" + str(p)
    return ""


def ytdlp_base(mcfg: dict) -> list:
    cmd = [mcfg["ytdlp"], "--ignore-config", "--no-warnings", "--socket-timeout", "20"]
    if mcfg.get("proxy"):
        cmd += ["--proxy", mcfg["proxy"]]
    rt = _deno_runtime()
    if rt:
        cmd += ["--js-runtimes", rt]   # 无 JS runtime 时 YouTube 元数据/格式解析会挂
    ff = mcfg.get("ffmpeg") or shutil.which("ffmpeg")
    if ff and Path(ff).exists():
        cmd += ["--ffmpeg-location", ff]   # 供 yt-dlp 合并音视频流
    return cmd


def have_ytdlp(mcfg: dict) -> bool:
    return shutil.which(mcfg["ytdlp"]) is not None


def mock_search(keyword: str, n: int) -> list:
    P("[mock] 未检测到 yt-dlp 或无代理，使用假数据干跑")
    out = []
    for i in range(n):
        out.append({"id": f"mock{i}" if i else "mockabc",
                    "title": f"【mock】{keyword} 搞笑片段 {i + 1} 号",
                    "uploader": f"funny_channel_{i}" if i else "lol_toast",
                    "url": f"https://www.youtube.com/watch?v=mock{i}",
                    "duration": 47 + i * 13, "view_count": 100000 * (i + 1),
                    "upload_date": "20261130", "desc": f"(mock) a hilarious {keyword} clip"})
    return out


def real_search(keyword: str, n: int, mcfg: dict) -> list:
    # short_first=True 用 YouTube「短视频(<4分钟)」筛选，避免全是长合集
    if mcfg.get("short_first", True):
        kw = urllib.parse.quote_plus(keyword)
        target = f"https://www.youtube.com/results?search_query={kw}&sp=EgIYAQ%3D%3D"
    else:
        target = f"ytsearch{n}:{keyword}"
    cmd = ytdlp_base(mcfg) + ["--flat-playlist", "--dump-json", target]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    out = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        out.append({"id": e.get("id"), "title": e.get("title", ""),
                    "uploader": e.get("uploader") or e.get("channel", ""),
                    "url": e.get("url") or (f"https://www.youtube.com/watch?v={e.get('id')}" if e.get("id") else ""),
                    "duration": e.get("duration") or 0, "view_count": e.get("view_count") or 0,
                    "upload_date": e.get("upload_date", ""), "desc": ""})
    return [e for e in out if e["id"]]


def real_full_meta(url: str, mcfg: dict) -> dict:
    for attempt in range(2):
        cmd = ytdlp_base(mcfg) + ["--dump-json", "--skip-download", url]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=120)
        except subprocess.TimeoutExpired:
            continue
        if r.stdout.strip().startswith("{"):
            try:
                return json.loads(r.stdout.strip().splitlines()[0])
            except json.JSONDecodeError:
                pass
        P("  [元数据] 拉取视频详情失败，重试 ...")
    return {}


def real_download(url: str, wdir: Path, mcfg: dict) -> bool:
    out_tmpl = str(wdir / "origin" / "video.%(ext)s")
    cmd = ytdlp_base(mcfg) + ["-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
                              "--merge-output-format", "mp4", "--write-thumbnail", "--convert-thumbnails", "jpg",
                              "--no-playlist", "-o", out_tmpl, url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        return False
    ok = any((wdir / "origin").glob("video.*")) and r.returncode == 0
    return ok


def _opener(mcfg: dict):
    handlers = []
    proxy = mcfg.get("proxy") or ""
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def http_get_json(url: str, mcfg: dict, timeout=45):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 PlanB-Media/0.2"})
        with _opener(mcfg).open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception as e:  # noqa: BLE001
        P(f"  [网络] 获取失败：{e}")
        return None


def http_download(url: str, dest: Path, mcfg: dict, timeout=300) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 PlanB-Media/0.2"})
        with _opener(mcfg).open(req, timeout=timeout) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        return dest.exists() and dest.stat().st_size > 500
    except Exception as e:  # noqa: BLE001
        P(f"  [下载] 失败：{e}")
        return False


def reddit_entries(sub: str, mcfg: dict, limit=40) -> list:
    """Reddit 公开 JSON：r/<sub> 月度热帖。文章取 selftext，图片取帖内图。"""
    d = http_get_json(f"https://www.reddit.com/r/{sub}/top.json?t=month&limit={limit}", mcfg)
    out = []
    for c in (d or {}).get("data", {}).get("children", []):
        p = c.get("data", {})
        dest = str(p.get("url_overridden_by_dest", "")).lower()
        img = p.get("url_overridden_by_dest", "") if dest.endswith((".jpg", ".jpeg", ".png")) else ""
        if not img and p.get("preview"):
            try:
                img = p["preview"]["images"][0]["source"]["url"].replace("&amp;", "&")
            except (KeyError, IndexError):
                img = ""
        out.append({"id": p.get("id", ""), "title": p.get("title", ""),
                    "author": p.get("author", ""), "sub": p.get("subreddit", sub),
                    "url": "https://www.reddit.com" + (p.get("permalink") or ""),
                    "selftext": p.get("selftext", ""), "score": p.get("score", 0),
                    "image_url": img})
    return [e for e in out if e["id"]]


def mock_article_entries(kw: str, n: int) -> list:
    P("[mock] 文章采集使用假数据干跑")
    return [{"id": f"mart{i}", "title": f"【mock】关于 {kw} 的长文 {i + 1} 号",
             "author": f"writer_{i}", "sub": kw,
             "url": f"https://www.reddit.com/r/{kw}/comments/mock{i}",
             "selftext": f"(mock 正文) 关于{kw}的长文内容。" + "详细论述。" * (120 + i * 80),
             "score": 100 * (i + 1), "image_url": ""} for i in range(n)]


def mock_image_entries(kw: str, n: int) -> list:
    P("[mock] 图片采集使用假数据干跑")
    return [{"id": f"mimg{i}", "title": f"【mock】{kw} 摄影作品 {i + 1} 号",
             "author": f"photographer_{i}", "sub": kw,
             "url": f"https://www.reddit.com/r/{kw}/comments/mimg{i}",
             "selftext": "", "score": 200 * (i + 1),
             "image_url": "mock"} for i in range(n)]


def new_work(repo_id: str, works_root: Path, kw: str, e: dict, typ: str) -> Path:
    ts = time.strftime("%Y%m%d_%H%M%S")
    work_id = re.sub(r"[^\w一-鿿-]", "_", f"{safe_kw(kw)}_{ts}_{e.get('id', '')[:12]}")[:80]
    wdir = works_root / work_id
    (wdir / "origin").mkdir(parents=True)
    (wdir / "work").mkdir()
    meta = {"work_id": work_id, "repo_id": repo_id, "keyword": kw, "state": "collected",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": {"id": e.get("id", ""), "url": e.get("url", ""),
                       "title": e.get("title", ""),
                       "uploader": e.get("author") or e.get("uploader", ""),
                       "duration": e.get("duration", 0), "view_count": e.get("score", 0),
                       "upload_date": "", "desc": (e.get("selftext", "") or "")[:2000],
                       "platform": "youtube" if typ == "video" else "reddit",
                       "type": typ, "image_url": e.get("image_url", "")},
            "license": {"status": "待授权", "proof": ""}}
    save_meta(wdir, meta)
    return wdir


def filter_ok(e: dict, mcfg: dict) -> tuple[bool, str]:
    dur = e.get("duration") or 0
    if dur and not (mcfg["min_dur"] <= dur <= mcfg["max_dur"]):
        return False, f"时长{dur}s 超出 {mcfg['min_dur']}~{mcfg['max_dur']}s"
    if not e.get("url"):
        return False, "无链接"
    return True, ""


def known_ids() -> set:
    """已入库的视频源 id（去重用）。collect_failed 的不计——下载失败不该挡住重试。"""
    return {i.get("source_id") for i in load_index()
            if i.get("state") != "collect_failed"}


def collect_video(repo_id: str, works_root: Path, kw: str, n: int, mcfg: dict,
                  llm=None) -> int:
    if have_ytdlp(mcfg):
        cands = real_search(kw, max(n * 4, n), mcfg)
        if not cands:
            P("[采集] 检索无结果（检查代理配置 media.proxy）")
            return 0
        cands = rank_candidates(cands, kw, n, repo_id, "01_collect_video.md", llm)
    else:
        cands = mock_search(kw, n)
    seen = known_ids()
    made = 0
    for e in cands:
        if e["id"] in seen:
            continue
        okc, why = filter_ok(e, mcfg)
        if not okc:
            P(f"  [过滤] 《{e.get('title', '')[:30]}》 {why}")
            continue
        wdir = new_work(repo_id, works_root, kw, e, "video")
        meta = load_meta(wdir)
        if have_ytdlp(mcfg):
            P(f"  [下载] {e['title'][:40]} ...")
            full = real_full_meta(e["url"], mcfg)
            if full:
                meta["source"]["desc"] = (full.get("description") or "")[:2000]
                meta["source"]["duration"] = full.get("duration") or meta["source"]["duration"]
                meta["source"]["view_count"] = full.get("view_count") or 0
                meta["source"]["uploader"] = full.get("uploader") or meta["source"]["uploader"]
                save_meta(wdir, meta)
            ok = real_download(e["url"], wdir, mcfg)
            if not ok:
                P("    [下载] 首次失败，重试 ...")
                time.sleep(3)
                ok = real_download(e["url"], wdir, mcfg)
            if not ok:
                log_step(wdir, "download", json.dumps(e, ensure_ascii=False), "FAIL:下载失败")
                meta["state"] = "collect_failed"
                save_meta(wdir, meta)
                P("    下载失败，标记 collect_failed")
                continue
            dlog = "OK"
        else:
            (wdir / "origin" / "video.mp4").write_bytes(b"mock-video")
            dlog = "MOCK"
        thumb, info = inspect_work(wdir, mcfg, entry=e, dlog=dlog)
        meta = load_meta(wdir)
        meta["state"] = "collected"
        save_meta(wdir, meta)
        res = f"{info.get('width') or '?'}x{info.get('height') or '?'}"
        kb = (info.get("size_bytes") or 0) // 1024
        P(f"  [入库] {wdir.name}（collected · {res} · {kb}KB · 缩略图{'✓' if thumb else '✗'}）")
        made += 1
        if made >= n:
            break
    return made


def collect_article(repo_id: str, works_root: Path, kw: str, n: int, mcfg: dict,
                    min_chars: int, max_chars: int, llm=None) -> int:
    probe = http_get_json(f"https://www.reddit.com/r/{kw}/hot.json?limit=1", mcfg) if mcfg.get("proxy") else None
    if probe:
        cands = reddit_entries(kw, mcfg)
        cands = rank_candidates(cands, kw, n, repo_id, "02_collect_article.md", llm)
    else:
        cands = mock_article_entries(kw, n)
    seen = known_ids()
    made = 0
    for e in cands:
        if e["id"] in seen:
            continue
        text = (e.get("selftext") or "").strip()
        if not (min_chars <= len(text) <= max_chars):
            P(f"  [过滤] 《{e.get('title', '')[:30]}》 正文 {len(text)} 字，超出 {min_chars}~{max_chars}")
            continue
        wdir = new_work(repo_id, works_root, kw, e, "article")
        (wdir / "origin" / "article.md").write_text("# " + e.get("title", "") + chr(10) + chr(10) + text, encoding="utf-8")
        inspect_work(wdir, mcfg, entry=e, dlog="OK")
        meta = load_meta(wdir)
        meta["state"] = "collected"
        save_meta(wdir, meta)
        P(f"  [入库] {wdir.name}（article · {len(text)}字 · r/{e.get('sub', kw)}）")
        made += 1
        if made >= n:
            break
    return made


def collect_image(repo_id: str, works_root: Path, kw: str, n: int, mcfg: dict,
                  llm=None) -> int:
    probe = http_get_json(f"https://www.reddit.com/r/{kw}/hot.json?limit=1", mcfg) if mcfg.get("proxy") else None
    if probe:
        cands = reddit_entries(kw, mcfg)
        cands = rank_candidates(cands, kw, n, repo_id, "03_collect_image.md", llm)
    else:
        cands = mock_image_entries(kw, n)
    seen = known_ids()
    made = 0
    ffmpeg = shutil.which(mcfg.get("ffmpeg") or "ffmpeg")
    for e in cands:
        if e["id"] in seen or not e.get("image_url"):
            continue
        wdir = new_work(repo_id, works_root, kw, e, "image")
        img = wdir / "origin" / "image.jpg"
        if e["image_url"] == "mock":
            img.write_bytes(b"mock-image")
        elif not http_download(e["image_url"], img, mcfg):
            log_step(wdir, "download", json.dumps(e, ensure_ascii=False), "FAIL:图片下载失败")
            meta = load_meta(wdir)
            meta["state"] = "collect_failed"
            save_meta(wdir, meta)
            P("    图片下载失败，标记 collect_failed")
            continue
        if ffmpeg and img.exists():
            try:
                subprocess.run([ffmpeg, "-y", "-i", str(img), "-vf", "scale=1080:-2",
                                str(wdir / "origin" / "image.jpg")],
                               capture_output=True, timeout=120)
            except (subprocess.TimeoutExpired, OSError):
                pass
        thumb, info = inspect_work(wdir, mcfg, entry=e, dlog="OK")
        meta = load_meta(wdir)
        meta["state"] = "collected"
        save_meta(wdir, meta)
        res = f"{info.get('width') or '?'}x{info.get('height') or '?'}"
        kb = (info.get("size_bytes") or 0) // 1024
        P(f"  [入库] {wdir.name}（image · {res} · {kb}KB · r/{e.get('sub', kw)}）")
        made += 1
        if made >= n:
            break
    return made


def cmd_collect(args, cfg):
    mcfg, _ = load_mcfg(cfg)
    rcfg = ensure_repo(args.repo_id)
    src = rcfg.get("source") or {}
    typ = getattr(args, "type", "") or src.get("type", "video")
    kw = (args.keyword or "").strip() or src.get("keyword", "")
    if not kw:
        raise SystemExit("[错误] 请提供关键词（或先在仓库设置里配置默认关键词）")
    n = int(args.n or rcfg.get("per_run", mcfg.get("per_run", 5)))
    min_dur = int(args.min_dur or src.get("min_dur", mcfg.get("min_dur", 15)))
    max_dur = int(args.max_dur or src.get("max_dur", mcfg.get("max_dur", 600)))
    min_chars = int(getattr(args, "min_chars", 0) or src.get("min_chars", 200))
    max_chars = int(getattr(args, "max_chars", 0) or src.get("max_chars", 3000))
    mcfg["min_dur"], mcfg["max_dur"] = min_dur, max_dur
    works_root = repo_dir(args.repo_id) / "works"
    MSTORE.mkdir(parents=True, exist_ok=True)
    snapshot_skills(args.repo_id)   # 旧仓库首次访问补副本
    llm = novel.LLM(cfg)
    P(f"[采集] 仓库「{rcfg.get('title', args.repo_id)}」类型 {typ} 关键词「{kw}」{n} 条")
    if typ == "video":
        made = collect_video(args.repo_id, works_root, kw, n, mcfg, llm)
    elif typ == "article":
        made = collect_article(args.repo_id, works_root, kw, n, mcfg, min_chars, max_chars, llm)
    elif typ == "image":
        made = collect_image(args.repo_id, works_root, kw, n, mcfg, llm)
    else:
        raise SystemExit(f"[提示] 类型 {typ} 暂不支持（video/article/image）")
    P(f"[采集] 完成：入库 {made} 条")


# ---------------------------------------------------------------- 加工（文案 + 转码）

def gen_copy(wdir: Path, meta: dict, llm) -> dict:
    s = meta["source"]
    prompt = skill("04_copy.md", repo_id=meta.get("repo_id", ""),
                   keyword=meta["keyword"], title=s.get("title", ""),
                   desc=(s.get("desc") or "无")[:600], uploader=s.get("uploader", ""),
                   url=s.get("url", ""), duration=s.get("duration", "?"))
    if llm.mock:
        out = {"title": f"【mock】{s.get('title', '')[:12]}笑死我了",
               "body": "(mock 正文)\n😂 这一段真的绷不住了\n猜猜结尾发生了什么？",
               "tags": ["#搞笑", "#海外", "#" + safe_kw(meta["keyword"])]}
        raw = json.dumps(out, ensure_ascii=False)
    else:
        raw = ""
        for attempt in range(3):
            raw = (llm.chat(prompt) or "").strip()
            if raw:
                break
            P(f"  [文案] 模型返回空（第 {attempt + 1} 次），重试 ...")
    log_step(wdir, "gen_copy", prompt, raw)
    try:
        return novel.extract_json(raw)
    except (ValueError, json.JSONDecodeError):
        return None  # 调用方决定：保留已有文案或退占位


def transcode(wdir: Path, mcfg: dict) -> str:
    """转码去元数据（保留画面），返回成品路径；ffmpeg 缺失时直接用原件"""
    src = None
    for c in ("video.mp4", "video.mkv", "video.webm"):
        f = wdir / "origin" / c
        if f.exists():
            src = f
            break
    if src is None:
        g = sorted((wdir / "origin").glob("video.*"))
        src = g[0] if g else None
    if src is None:
        raise SystemExit("[错误] origin 下没有视频文件")
    ffmpeg = shutil.which(mcfg["ffmpeg"])
    dst = wdir / "work" / "video_ready.mp4"
    if not ffmpeg:
        P("  [转码] 未安装 ffmpeg，跳过压制（直接使用原件）")
        shutil.copyfile(src, dst)
        return str(dst)
    cmd = [ffmpeg, "-y", "-i", str(src), "-vf", "scale='min(1080,iw)':-2",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-c:a", "aac", "-map_metadata", "-1", "-movflags", "+faststart",
           str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=900)
    if r.returncode != 0 or not dst.exists():
        P("  [转码] ffmpeg 失败，回退原件")
        shutil.copyfile(src, dst)
    return str(dst)


def attribution_text(meta: dict) -> str:
    s = meta["source"]
    return f"视频来源：YouTube @{s.get('uploader','')} · {s.get('url','')}"


def cmd_prepare(args, cfg):
    llm = novel.LLM(cfg)
    mcfg, _ = load_mcfg(cfg)
    targets = resolve_targets(args.work_id, "collected")
    for wdir in targets:
        meta = load_meta(wdir)
        wid = meta["work_id"]
        P(f"[加工] {wid} ...")
        copy = gen_copy(wdir, meta, llm)
        copy = publish_check(copy, meta, llm)   # 发布 SKILL 终检（小修）
        copy_f = wdir / "work" / "文案.json"
        if copy is None and copy_f.exists():
            copy = json.loads(copy_f.read_text(encoding="utf-8"))
            P("  [文案] 本轮解析失败，保留已有文案")
        if copy is None:
            copy = {"title": (meta["source"].get("title") or "视频分享")[:20],
                    "body": meta["source"].get("title", ""), "tags": ["#" + safe_kw(meta["keyword"])]}
            P("  [文案] 无可保留文案，使用占位")
        title = (copy.get("title") or meta["source"].get("title", ""))[:20]
        body = copy.get("body") or ""
        tags = [t if str(t).startswith("#") else "#" + str(t) for t in (copy.get("tags") or [])][:6]
        if mcfg.get("attribution"):
            body = (body + "\n\n" + attribution_text(meta)).strip()
        (wdir / "work" / "文案.json").write_text(json.dumps(
            {"title": title, "body": body, "tags": tags}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        styp = meta["source"].get("type") or "video"
        video = ""
        media_line = ""
        if styp == "video":
            if not any((wdir / "origin").glob("video.*")):
                P("  [跳过] origin 无视频文件（采集下载失败的工程），不加工")
                continue
            video = transcode(wdir, mcfg)
            media_line = f"视频：{video}"
        elif styp == "image":
            img = wdir / "origin" / "image.jpg"
            media_line = f"图片：{img if img.exists() else '（缺失）'}"
        else:
            art = wdir / "origin" / "article.md"
            media_line = f"文章原文：{art if art.exists() else '（缺失）'}"
        thumb = (next(iter((wdir / "origin").glob("thumb.jpg")), None)
                 or next(iter((wdir / "origin").glob("video.*.jpg")), None)
                 or next(iter((wdir / "origin").glob("*.jpg")), None))
        info = [f"工程：{wid}（类型 {styp}）", f"标题（{len(title)}字）：{title}", f"正文：\n{body}",
                media_line,
                f"封面：{thumb if thumb else '（未取到，平台会自动抽帧）'}",
                f"授权状态：{meta['license']['status']}" + (f"（{meta['license']['proof']}）" if meta['license']['proof'] else ""),
                "来源：" + attribution_text(meta)]
        (wdir / "work" / "发布信息.txt").write_text("\n".join(info), encoding="utf-8")
        set_state(wdir, "ready_review")
        P(f"[加工] 完成 → ready_review（发布信息.txt 已生成）")


# ---------------------------------------------------------------- 授权 / 确认 / 发布

def resolve_targets(work_id: str, expect_state: str = None) -> list:
    if work_id and work_id != "all":
        return [work_dir(work_id)]
    out = []
    for i in load_index():
        try:
            wdir = work_dir(i["work_id"])
        except SystemExit:
            continue
        if expect_state and load_meta(wdir).get("state") != expect_state:
            continue
        out.append(wdir)
    if not out:
        P(f"（没有处于 {expect_state} 状态的工程）" if expect_state else "（没有工程）")
    return out


def cmd_license(args, cfg):
    wdir = work_dir(args.work_id)
    meta = load_meta(wdir)
    meta["license"] = {"status": args.status, "proof": args.proof or ""}
    save_meta(wdir, meta)
    P(f"[授权] {meta['work_id']} 授权状态 → {args.status}（{args.proof or '无凭证'}）")


def cmd_approve(args, cfg):
    wdir = work_dir(args.work_id)
    meta = load_meta(wdir)
    if meta["state"] != "ready_review":
        raise SystemExit(f"[错误] 当前状态 {meta['state']}，只有 ready_review 可确认")
    set_state(wdir, "approved")
    P(f"[确认] {meta['work_id']} 已放行 → approved（进入发布队列）")


def cmd_publish(args, cfg):
    _, xcfg = load_mcfg(cfg)
    wdir = work_dir(args.work_id)
    meta = load_meta(wdir)
    if meta["state"] != "approved":
        raise SystemExit(f"[错误] 当前状态 {meta['state']}，先 approve")
    copy = json.loads((wdir / "work" / "文案.json").read_text(encoding="utf-8"))
    video = wdir / "work" / "video_ready.mp4"
    if not video.exists():
        raise SystemExit("[错误] 缺少成品视频 video_ready.mp4")
    if xcfg.get("enabled"):
        xp = ROOT / "xhs_publish.py"
        if not xp.exists():
            raise SystemExit("[错误] 找不到 xhs_publish.py")
        py = xcfg.get("python") or sys.executable
        bf = wdir / "work" / "_body.txt"
        bf.write_text(copy.get("body", ""), encoding="utf-8")
        cmd = [py, str(xp), "publish",
               "--video", str(video), "--title", copy.get("title", ""),
               "--body-file", str(bf), "--tags", " ".join(copy.get("tags", [])),
               "--profile", xcfg.get("profile") or str(MSTORE / ".xhs_profile"),
               "--cfg", str(ROOT / "config.json"),
               "--proxy", xcfg.get("proxy") or ""]
        P("[发布] 调用小红书发布器（Playwright 独立进程）...")
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900, cwd=str(ROOT))
        if r.returncode != 0:
            raise SystemExit(f"[发布] 失败：{(r.stdout + chr(10) + r.stderr).strip()[-300:]}")
        note_url = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "published"
        meta["publish"] = {"url": note_url, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        set_state(wdir, "published")
        P(f"[发布] 完成 → published  {note_url}")
    else:
        pkg = wdir / "work" / "发布包"
        pkg.mkdir(exist_ok=True)
        ready = wdir / "work" / "video_ready.mp4"
        if ready.exists():
            shutil.copyfile(ready, pkg / "video_ready.mp4")
        for name in ("image.jpg", "article.md"):
            f2 = wdir / "origin" / name
            if f2.exists():
                shutil.copyfile(f2, pkg / name)
        shutil.copyfile(wdir / "work" / "发布信息.txt", pkg / "发布信息.txt")
        set_state(wdir, "ready_publish_manual")
        P(f"[发布] xhs.enabled=false → 已打包人工发布物料：{pkg}")
        P("  打开小红书创作者网页版上传即可；发布后可运行 publish-note 回填链接。")


def cmd_publish_note(args, cfg):
    wdir = work_dir(args.work_id)
    meta = load_meta(wdir)
    if meta["state"] != "ready_publish_manual":
        raise SystemExit(f"[错误] 当前状态 {meta['state']}")
    meta["publish"] = {"url": args.url, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    set_state(wdir, "published")
    P(f"[回填] {meta['work_id']} → published  {args.url}")


REJECT_OK = ("collected", "ready_review", "approved")


def cmd_autopub(args, cfg):
    """一键发布：collected 的工程自动先 AI 加工（prepare），再放行入发布队列。
    用户不需要理解状态机——「放行并发布」对任何状态都成立。"""
    import argparse as _ap
    for wid in args.work_ids:
        meta = load_meta(work_dir(wid))
        if meta["state"] == "collected":
            P(f"[一键] {wid} 还没有文案，先 AI 加工 ...")
            cmd_prepare(_ap.Namespace(work_id=wid), cfg)
            meta = load_meta(work_dir(wid))
        if meta["state"] == "ready_review":
            cmd_approve(_ap.Namespace(work_id=wid, force=False), cfg)
            meta = load_meta(work_dir(wid))
        if meta["state"] == "approved":
            meta["state"] = "queued"
            save_meta(work_dir(wid), meta)
            P(f"[一键] {wid} 已进入发布队列（本机代理会自动发布）")
        elif meta["state"] == "queued":
            P(f"[跳过] {wid} 已在队列")
        else:
            P(f"[跳过] {wid} 状态 {meta['state']} 不适用")


def cmd_queue(args, cfg):
    """批量入发布队列：approved → queued（等待本机 agent 领取）"""
    made = []
    for wid in args.work_ids:
        try:
            wdir = work_dir(wid)
        except SystemExit:
            P(f"  [跳过] {wid} 工程不存在")
            continue
        meta = load_meta(wdir)
        if meta["state"] != "approved":
            P(f"  [跳过] {wid} 状态 {meta['state']}（只有 approved 可入队）")
            continue
        meta["state"] = "queued"
        save_meta(wdir, meta)
        made.append(wid)
    P(f"[队列] 已入队 {len(made)} 条：{', '.join(made) if made else '（无）'}")


def cmd_reject(args, cfg):
    wdir = work_dir(args.work_id)
    meta = load_meta(wdir)
    if meta["state"] not in REJECT_OK:
        raise SystemExit(f"[错误] 当前状态 {meta['state']}，只有 {'/'.join(REJECT_OK)} 可淘汰")
    set_state(wdir, "rejected")
    P(f"[淘汰] {meta['work_id']} → rejected")


def cmd_list(args, cfg):
    idx = load_index()
    if args.keyword:
        idx = [i for i in idx if i["keyword"] == args.keyword]
    if not idx:
        P("（暂无工程。采集：python media.py collect <关键词>）")
        return
    st_txt = {"collected": "待编辑", "ready_review": "待确认", "approved": "发布队列",
              "queued": "队列待发", "publishing": "发布中", "publish_failed": "发布失败",
              "published": "已发布", "rejected": "已淘汰", "collect_failed": "下载失败",
              "ready_publish_manual": "人工发布中"}
    for i in sorted(idx, key=lambda x: x["created_at"], reverse=True):
        P(f"  {i['work_id']:<44} [{st_txt.get(i['state'], i['state'])}] "
          f"授权:{i['license']}  《{i['title'][:24]}》 @{i['uploader']}")


# ---------------------------------------------------------------- 命令

def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="PlanB 视频工厂（采集→加工→确认→发布）")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("collect", help="采集入库：collect <仓库ID> [关键词] [-n 条数] [--type video|article|image]")
    p.add_argument("repo_id")
    p.add_argument("keyword", nargs="?", default="")
    p.add_argument("-n", type=int, default=0)
    p.add_argument("--type", default="", choices=["", "video", "article", "image"])
    p.add_argument("--min-dur", type=int, default=0, help="视频时长下限（秒），覆盖仓库/配置")
    p.add_argument("--max-dur", type=int, default=0, help="视频时长上限（秒），覆盖仓库/配置")
    p.add_argument("--min-chars", type=int, default=0, help="文章文字区间下限，覆盖仓库/配置")
    p.add_argument("--max-chars", type=int, default=0, help="文章文字区间上限，覆盖仓库/配置")
    p.set_defaults(fn=cmd_collect)

    p = sub.add_parser("prepare", help="AI 生成文案+转码：prepare <work_id|all>")
    p.add_argument("work_id")
    p.set_defaults(fn=cmd_prepare)

    p = sub.add_parser("license", help="登记授权台账：license <work_id> --status 已授权 --proof 凭证说明")
    p.add_argument("work_id")
    p.add_argument("--status", required=True, help="待授权/已授权/无需授权(CC0)")
    p.add_argument("--proof", default="")
    p.set_defaults(fn=cmd_license)

    p = sub.add_parser("approve", help="人工放行进发布队列")
    p.add_argument("work_id")
    p.add_argument("--force", action="store_true", help="授权待定也强制放行")
    p.set_defaults(fn=cmd_approve)

    p = sub.add_parser("publish", help="发布（xhs.enabled=true 走 Playwright；否则打人工发布包）")
    p.add_argument("work_id")
    p.set_defaults(fn=cmd_publish)

    p = sub.add_parser("publish-note", help="人工发布后回填笔记链接：publish-note <work_id> <url>")
    p.add_argument("work_id")
    p.add_argument("url")
    p.set_defaults(fn=cmd_publish_note)

    p = sub.add_parser("queue", help="批量入发布队列：queue <work_id...>")
    p.add_argument("work_ids", nargs="+")
    p.set_defaults(fn=cmd_queue)

    p = sub.add_parser("autopub", help="一键发布：collected 自动先加工文案，再放行入队：autopub <work_id...>")
    p.add_argument("work_ids", nargs="+")
    p.set_defaults(fn=cmd_autopub)

    p = sub.add_parser("reject", help="淘汰该工程")
    p.add_argument("work_id")
    p.set_defaults(fn=cmd_reject)

    p = sub.add_parser("list", help="列表（可按关键词过滤）")
    p.add_argument("keyword", nargs="?", default="")
    p.set_defaults(fn=cmd_list)

    args = ap.parse_args()
    cfg = novel.load_config(Path(args.config))
    try:
        args.fn(args, cfg)
    except KeyboardInterrupt:
        P("\n[中断] 已保存进度。")


if __name__ == "__main__":
    main()
