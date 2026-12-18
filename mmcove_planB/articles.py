#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 图文流量线（单文件 / 纯标准库）

百家号动态（无门槛，广告分成）+ 公众号图文（500粉开流量主）。
素材源：小说线章节边角料 / promptlib 情节库 / 任意 txt。半自动发布：
文件备好 + 发布提示，人工粘贴（百家号/公众号无公开发布 API）。

用法：
  python articles.py topics --n 5 --positioning 职场观察   # 选题池
  python articles.py gen --topic 2                        # 按选题池第2条成文
  python articles.py gen --brief "手写一句选题" --platform baijiahao
  python articles.py gen --from-novel 某章节.txt          # 小说边角料成文
  python articles.py ls

产物：store_articles/<Axxxx>/ topic.json? + <platform>/文.md + 发布卡.txt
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
SKILL_DIR = ROOT / "skills" / "articles"
STORE = ROOT / "store_articles"

PLATFORM_RULES = {
    "baijiahao": "标题≤25字带数字或悬念；全文900-1500字；开头三行必须抓人（冲突现场/反常识断言）；"
                 "小标题分节≥2个；段落短（≤80字/段）；篇末提问引导评论；不站外导流",
    "gzh": "标题≤22字带钩子；全文1800-2800字；3行内开场；小标题3-4节；每节故事段+议论段交替；"
           "金句单句成段全篇≤3处；结尾引导在看/关注",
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


def load_config() -> dict:
    cfg = {"llm": {"provider": "", "base_url": "", "api_key": "", "model": "",
                   "temperature": 0.8, "max_tokens": 16384, "thinking": False,
                   "timeout": 600}}
    if CONFIG_F.exists():
        cfg = deep_merge(cfg, json.loads(CONFIG_F.read_text(encoding="utf-8")))
    return cfg


def skill(name: str, **kw) -> str:
    tpl = (SKILL_DIR / name).read_text(encoding="utf-8")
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
    def __init__(self, cfg: dict):
        self.cfg = cfg["llm"]
        raw = self.cfg.get("api_key") or ""
        self.keys = [k.strip() for k in raw.split(",") if k.strip()]
        self._ki = 0
        self.mock = self.cfg.get("provider", "") in ("", "mock") or not self.keys
        if self.mock:
            P("[提示] mock 干跑模式")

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
                if getattr(e, "code", None) == 429 and len(self.keys) > 1:
                    self._ki += 1
                    continue
                P(f"  [LLM] 第 {attempt} 次失败：{e}，重试...")
                time.sleep(3 * attempt)
        raise RuntimeError(f"LLM 连续失败：{last_err}")

    def _call_openai(self, prompt):
        body = json.dumps({"model": self.cfg["model"],
                           "messages": [{"role": "user", "content": prompt}],
                           "temperature": self.cfg.get("temperature", 0.8)}).encode()
        req = urllib.request.Request(self.cfg["base_url"].rstrip("/") + "/chat/completions",
                                     data=body, headers={"Content-Type": "application/json",
                                     "Authorization": "Bearer " + self.keys[self._ki % len(self.keys)]})
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as r:
            return json.loads(r.read().decode())["choices"][0]["message"]["content"]

    def _call_anthropic(self, prompt):
        payload = {"model": self.cfg["model"], "max_tokens": int(self.cfg.get("max_tokens", 16384)),
                   "temperature": self.cfg.get("temperature", 0.8),
                   "messages": [{"role": "user", "content": prompt}]}
        if not self.cfg.get("thinking", False):
            payload["thinking"] = {"type": "disabled"}
        req = urllib.request.Request(self.cfg["base_url"].rstrip("/") + "/v1/messages",
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json",
                                              "x-api-key": self.keys[self._ki % len(self.keys)],
                                              "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 600)) as r:
            data = json.loads(r.read().decode())
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")

    def _mock(self, prompt):
        if "选题生成" in prompt:
            return json.dumps({"topics": [
                {"title": f"mock选题{i}", "angle": "角度", "emotion": "共鸣",
                 "why_fire": "理由", "brief": "mock写作要求"} for i in range(1, 4)]},
                ensure_ascii=False)
        return json.dumps({"title": "mock标题", "abstract": "mock摘要",
                           "body_md": "## 小标题\n\nmock 正文。" * 5,
                           "word_count_note": "mock",
                           "pub_tips": ["mock提示"]}, ensure_ascii=False)


# ---------------------------------------------------------------- 存储

def new_aid() -> str:
    return "A" + hashlib.md5(time.strftime("%m%d%H%M%S").encode()).hexdigest()[:6]


def work_dir(aid: str) -> Path:
    d = STORE / aid
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- 命令

def cmd_topics(args, cfg):
    llm = LLM(cfg)
    positioning = args.positioning or "职场与生活观察，25-45岁通勤读者"
    material = ""
    if args.from_novel:
        t = Path(args.from_novel).read_text(encoding="utf-8", errors="replace")[:8000]
        material = t
    prompt = skill("00_topics.md", n=args.n, positioning=positioning, material=material)
    for rnd in range(1, 4):
        try:
            data = extract_json(llm.chat(prompt))
            tp = data.get("topics") or []
            if not tp:
                raise ValueError("topics 为空")
            aid = new_aid()
            d = work_dir(aid)
            (d / "topics.json").write_text(json.dumps(
                {"aid": aid, "positioning": positioning,
                 "created": time.strftime("%F %T"), "topics": tp},
                ensure_ascii=False, indent=2), encoding="utf-8")
            P(f"  ✓ {aid} {len(tp)} 个选题 → {d/'topics.json'}")
            for i, t in enumerate(tp, 1):
                P(f"   [{i}] {t['title']}")
            P(f"  成文: python articles.py gen --topic {aid}:2 --platform baijiahao")
            return
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）：{str(e)[:60]} → 重试")
    raise SystemExit("连续 3 次未产出选题")


def cmd_gen(args, cfg):
    llm = LLM(cfg)
    platform = args.platform
    if platform not in PLATFORM_RULES:
        raise SystemExit(f"未知平台（可选：{', '.join(PLATFORM_RULES)}）")
    aid, brief = "", ""
    if args.topic:
        # --topic 格式 aid:N 或纯数字（最新 topics.json 的第 N 条）
        spec = args.topic
        if ":" in spec:
            aid, num = spec.split(":", 1)
        else:
            num = spec
            # 真·最新：按 topics.json 修改时间排序（目录名是哈希，字母序≠创建序）
            dirs = sorted([d for d in STORE.iterdir()
                           if (d / "topics.json").exists()] if STORE.exists() else [],
                          key=lambda d: (d / "topics.json").stat().st_mtime)
            if not dirs:
                raise SystemExit("无选题池，先 topics 或用 --brief")
            aid = dirs[-1].name
        tf = STORE / aid / "topics.json"
        tp = json.loads(tf.read_text(encoding="utf-8"))["topics"]
        t = tp[int(num) - 1]
        brief = (f"标题：{t['title']}\n角度：{t['angle']}\n目标情绪：{t['emotion']}\n"
                 f"写作要求：{t['brief']}")
        work = work_dir(aid)
    elif args.brief:
        brief = args.brief
        aid = new_aid()
        work = work_dir(aid)
    elif args.from_novel:
        t = Path(args.from_novel).read_text(encoding="utf-8", errors="replace")[:15000]
        brief = f"基于以下小说素材写一篇平台图文（取其情节/情绪改写为自媒体视角）：\n{t[:6000]}"
        aid = new_aid()
        work = work_dir(aid)
    else:
        raise SystemExit("需要 --topic aid:N / --brief / --from-novel 之一")
    mode = (getattr(args, "mode", "") or "essay").strip()
    if mode == "story":
        prompt = skill("02_story.md", platform=platform, rules=PLATFORM_RULES[platform],
                       words=("1800-2600" if platform == "gzh" else "1200-1800"),
                       panels=5, brief=brief)
        min_body, need_panels = 800, True
    else:
        prompt = skill("01_gen.md", platform=platform,
                        rules=PLATFORM_RULES[platform], brief=brief)
        min_body, need_panels = 600, False
    art = None
    for rnd in range(1, 4):
        try:
            art = extract_json(llm.chat(prompt))
            if len(art.get("body_md") or "") < min_body:
                raise ValueError(f"正文过短（{len(art.get('body_md') or '')}字）")
            if need_panels and len(art.get("panels") or []) < 4:
                raise ValueError("漫画格不足 4 格")
            break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）：{str(e)[:60]} → 重试")
    if not art:
        raise SystemExit("连续 3 次未成文")
    if mode == "story":
        (work / "panels.json").write_text(json.dumps(
            {"lead": art.get("lead", ""), "panels": art.get("panels", []),
             "at": time.strftime("%F %T")}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    pdir = work / platform
    pdir.mkdir(exist_ok=True)
    fname = re.sub(r'[\\/:*?"<>|]', "_", art.get("title", "文"))[:40] + ".md"
    (pdir / fname).write_text(
        f"# {art['title']}\n\n> {art.get('abstract', '')}\n\n{art['body_md']}\n",
        encoding="utf-8")
    pub = work / "发布卡.txt"
    tips = art.get("pub_tips") or []
    entry = (f"== {platform} · {art['title']} · {time.strftime('%F')} ==\n"
             f"文件：{pdir / fname}\n标题：{art['title']}\n摘要：{art.get('abstract','')}\n"
             + ("".join(f"提示：{t}\n" for t in tips))
             + f"入口：{'百家号App/网页 → 发布动态' if platform=='baijiahao' else '公众号平台 → 图文发表'}\n"
               f"合规：原创声明须本人创作内容；AI辅助按平台规范处理\n\n")
    pub.write_text(pub.read_text(encoding="utf-8") + entry if pub.exists() else entry,
                   encoding="utf-8")
    P(f"  ✓ {aid} [{platform}]《{art['title']}》{len(art['body_md'])}字")
    P(f"    → {pdir / fname}")
    P(f"    发布卡 → {pub}")
    if args.book:
        (work / "source.json").write_text(json.dumps(
            {"book": args.book, "story_file": str(args.from_novel or ""),
             "at": time.strftime("%F %T")}, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        if mode == "story":
            made = comic_images(work, cfg, art)
        else:
            made = imggen_for(work, cfg, art.get("title", ""), art.get("abstract", ""),
                              art.get("body_md", ""), platform)
        P(f"  ✓ {len(made)} 张配图（images/）")
    except Exception as e:
        P(f"  [提示] 配图生成跳过：{str(e)[:80]}")


# ---------------------------------------------------------------- 配图 / 改写 / 视频化

def _latest_piece(work: Path) -> Path:
    cands = sorted(work.glob("*/*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def imggen_for(work: Path, cfg: dict, title: str, abstract: str, body: str, platform: str) -> list:
    """为成文生成 2 张配图（SiliconFlow/Kolors；无 key 或失败自动落意境卡，链路不断）。"""
    llm = LLM(cfg)
    prompt = (f"为下面这篇{platform}自媒体图文设计 2 张配图的文生图提示词。\n"
              f"标题：{title}\n摘要：{abstract}\n正文片段：{body[:600]}\n"
              '输出 JSON：{"images":[{"prompt":"画面描述（中文，含主体/构图/光线/风格）",'
              '"caption":"图注"}]}，正好 2 张，第 1 张适合做封面头图。')
    imgs = []
    for rnd in range(1, 3):
        try:
            data = extract_json(llm.chat(prompt))
            imgs = data.get("images") or []
            if imgs:
                break
        except Exception as e:
            P(f"  配图提示词解析失败（第 {rnd} 次）：{str(e)[:60]}")
    if not imgs:
        imgs = [{"prompt": f"{title}，{abstract[:40]}，自媒体封面插画",
                 "caption": title}]
    import narrative
    idir = work / "images"
    idir.mkdir(exist_ok=True)
    made = []
    for i, im in enumerate(imgs[:2], 1):
        dest = idir / f"{i:02d}.png"
        ok = narrative.img_generate(cfg, im.get("prompt", ""), dest)
        if not ok:
            narrative.fallback_card(dest, im.get("caption") or title, "")
        made.append(dest)
        P(f"  ✓ 配图{i} {'真图' if ok else '意境卡'} → {dest.name}")
    pub = work / "发布卡.txt"
    if pub.exists():
        with open(pub, "a", encoding="utf-8") as fh:
            fh.write("配图：" + "、".join(m.relative_to(work).as_posix() for m in made) + "\n")
    return made


def comic_images(work: Path, cfg: dict, art: dict) -> list:
    """故事文条漫配图：panels 逐格生成简笔小人涂鸦。
    模型用 Z-Image-Turbo（提示词服从度高，实测涂鸦风 8/10；Kolors 画风锁死不可用），
    无 key/失败落意境卡。"""
    import copy
    import narrative
    cfg2 = copy.deepcopy(cfg)
    cfg2.setdefault("narrative", {}).setdefault("imgen", {})
    cfg2["narrative"]["imgen"]["model"] = \
        (cfg2.get("articles") or {}).get("imgen", {}).get("model") or "Tongyi-MAI/Z-Image-Turbo"
    lead = (art.get("lead") or "圆脑袋小人").strip()
    idir = work / "images"
    idir.mkdir(exist_ok=True)
    made = []
    for i, pn in enumerate((art.get("panels") or [])[:6], 1):
        dest = idir / f"{i:02d}.png"
        pr = ("极简白纸涂鸦：火柴人（圆脑袋、火柴四肢、夸张表情），"
              f"主角{lead}，{pn.get('scene', '')}。"
              "纯白背景（无背景细节、无阴影、无纸纹、无灰色调），"
              "粗黑单线勾勒，扁平儿童简笔画，无文字无对白框")
        ok = narrative.img_generate(cfg2, pr, dest)
        if not ok:
            narrative.fallback_card(dest, pn.get("caption") or "", "")
        made.append(dest)
        P(f"  ✓ 漫画格{i} {'真图' if ok else '意境卡'}｜{str(pn.get('caption') or '')[:18]}")
    pub = work / "发布卡.txt"
    if pub.exists():
        with open(pub, "a", encoding="utf-8") as fh:
            fh.write("配图（漫画条，按序上传）：" +
                     "、".join(m.relative_to(work).as_posix() for m in made) + "\n")
    try:
        import diskstore
        urls = [diskstore.upload(m, f"articles/{work.name}/{m.name}") for m in made]
        urls = [u for u in urls if u]
        if urls:
            diskstore.save_remote(work, {"panels": urls})
            P(f"  ✓ 条漫 OSS 外链 {len(urls)}/{len(made)} 格已登记 remote.json")
    except Exception:
        pass
    return made


def cmd_imggen(args, cfg):
    import shutil
    work = STORE / args.aid
    if not work.exists():
        raise SystemExit("无工程")
    piece = _latest_piece(work)
    if not piece:
        raise SystemExit("无成文，先 gen")
    pj = work / "panels.json"
    if pj.exists():
        data = json.loads(pj.read_text(encoding="utf-8"))
        shutil.rmtree(work / "images", ignore_errors=True)
        made = comic_images(work, cfg, data)
        P(f"  ✓ {len(made)} 格条漫已重生成（images/）")
        return
    txt = piece.read_text(encoding="utf-8", errors="replace")
    title = txt.splitlines()[0].lstrip("# ").strip() if txt.startswith("#") else args.aid
    abstract = ""
    for ln in txt.splitlines()[1:8]:
        if ln.startswith(">"):
            abstract = ln.lstrip("> ").strip()
            break
    shutil.rmtree(work / "images", ignore_errors=True)
    made = imggen_for(work, cfg, title, abstract, txt, piece.parent.name)
    P(f"  ✓ {len(made)} 张配图已重生成（images/）")


def cmd_rewrite(args, cfg):
    work = STORE / args.aid
    piece = _latest_piece(work) if work.exists() else None
    if not piece:
        raise SystemExit("无成文，先 gen")
    if not (args.instruction or "").strip():
        raise SystemExit("改写要求为空（--instruction）")
    txt = piece.read_text(encoding="utf-8", errors="replace")
    platform = piece.parent.name
    llm = LLM(cfg)
    prompt = (f"你是资深自媒体编辑。按用户要求改写这篇{platform}图文，"
              f"平台规则：{PLATFORM_RULES.get(platform, '')}。\n"
              f"用户要求：{args.instruction}\n\n原文：\n{txt[:9000]}\n\n"
              "直接输出改写后的完整文章，markdown，以「# 标题」开头，不要输出任何解释。")
    out = (llm.chat(prompt) or "").strip()
    if len(out) < 400:
        raise SystemExit("改写过短，未落盘（可重试）")
    dest = piece.with_name(piece.stem + "_改写.md")
    dest.write_text(out, encoding="utf-8")
    with open(work / "发布卡.txt", "a", encoding="utf-8") as fh:
        fh.write(f"== 改写版（{platform}）要求「{args.instruction[:40]}」 → {dest.name}\n")
    P(f"  ✓ 改写版 → {dest}")


def cmd_video(args, cfg):
    work = STORE / args.aid
    piece = _latest_piece(work) if work.exists() else None
    if not piece:
        raise SystemExit("无成文，先 gen")
    import subprocess as sp
    P(f"[{args.aid}] 视频化本篇《{piece.stem}》：分镜 {args.scenes} 镜 → 生图 → 成片")
    r = sp.run([sys.executable, str(ROOT / "narrative.py"), "board", "--story", str(piece),
                "--scenes", str(args.scenes)], cwd=str(ROOT))
    if r.returncode != 0:
        raise SystemExit("分镜失败（看上方 narrative 输出）")
    time.sleep(1)
    nd = max((ROOT / "store_narrative").glob("N*"), key=lambda p: p.stat().st_mtime)
    nid = nd.name
    P(f"  ✓ 分镜完成 {nid} → 渲染（CogVideoX 动态镜头，失败回落卡点）…")
    r = sp.run([sys.executable, str(ROOT / "narrative.py"), "render", nid, "--compact"],
               cwd=str(ROOT))
    if r.returncode != 0:
        raise SystemExit("渲染失败（看上方 narrative 输出）")
    P(f"  ✓ 成片 → store_narrative/{nid}/video.mp4（渲染中已含压缩）")
    P(f"  发布文案: python narrative.py note {nid}")
    P(f"  图文-视频联动：{args.aid} ↔ {nid}")


def cmd_ls(args, cfg):
    if not STORE.exists():
        P("暂无图文。先: python articles.py topics --n 5")
        return
    for d in sorted(STORE.iterdir()):
        if not d.is_dir():
            continue
        has = [x.name for x in d.iterdir() if x.is_dir()]
        tp = json.loads((d / "topics.json").read_text(encoding="utf-8")) \
            if (d / "topics.json").exists() else {}
        P(f"{d.name:<9} {('选题'+str(len(tp.get('topics',[])))) if tp else '—':<8} "
          f"已发布文件: {', '.join(has) or '—'}")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · 图文流量线")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("topics", help="生成选题池")
    s.add_argument("--n", type=int, default=5)
    s.add_argument("--positioning", default="", help="账号定位（默认职场生活观察）")
    s.add_argument("--from-novel", default="", help="小说章节txt作素材")
    s.set_defaults(fn=cmd_topics)
    s = sub.add_parser("gen", help="成文（--topic aid:N / --brief / --from-novel）")
    s.add_argument("--topic", default="")
    s.add_argument("--brief", default="")
    s.add_argument("--from-novel", default="")
    s.add_argument("--platform", default="baijiahao", choices=list(PLATFORM_RULES))
    s.add_argument("--mode", default="essay", choices=["essay", "story"],
                   help="essay=观点文配图2张 / story=故事文+条漫格")
    s.add_argument("--book", default="", help="书源标记（变现出口书稿成文时自动带上）")
    s.set_defaults(fn=cmd_gen)
    s = sub.add_parser("imggen", help="重生成配图（SiliconFlow，无key意境卡）")
    s.add_argument("aid")
    s.set_defaults(fn=cmd_imggen)
    s = sub.add_parser("rewrite", help="按自然语言要求改写一版")
    s.add_argument("aid")
    s.add_argument("--instruction", default="")
    s.set_defaults(fn=cmd_rewrite)
    s = sub.add_parser("video", help="本篇视频化（分镜→生图→成片）")
    s.add_argument("aid")
    s.add_argument("--scenes", type=int, default=6)
    s.set_defaults(fn=cmd_video)
    s = sub.add_parser("ls", help="图文一览")
    s.set_defaults(fn=cmd_ls)
    args = ap.parse_args()
    cfg = load_config()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
