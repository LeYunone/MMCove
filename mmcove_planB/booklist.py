#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 书单带货线（单文件 / 纯标准库 + Pillow 渲染 + 可选 ffmpeg 视频）

变现逻辑：图书类目带货佣金 30-50%（抖音橱窗/视频号），客单 20-40 元。
小红书图文书单（种草）+ 抖音/视频号卡点视频（挂车）双形态。
版权安全：只输出书名/作者/自写推荐语，不引用任何原文摘录。

用法：
  python booklist.py gen --theme 内耗自救 --n 5          # 选题出单（图文+卡片）
  python booklist.py video Bxxxx                          # 卡片 → 卡点轮播 mp4
  python booklist.py ls
产物：store_booklist/<Bxxxx>/ note.json + cards/*.png + video.mp4
发布：图文 → xhs（走 goods/_push 同款发布代理或手动）；视频 → 抖音/视频号
      发布后挂车（橱窗选品：按 note.json books 的书名搜索挂链接）
"""

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_F = ROOT / "config.json"
SKILL_DIR = ROOT / "skills" / "booklist"
SEED_F = SKILL_DIR / "seed_books.json"
STORE = ROOT / "store_booklist"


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
                   "timeout": 600},
           "media": {"ffmpeg": ""}}
    if CONFIG_F.exists():
        cfg = deep_merge(cfg, json.loads(CONFIG_F.read_text(encoding="utf-8")))
    return cfg


def skill(name: str, **kw) -> str:
    f = SKILL_DIR / name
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
                return json.loads(text[start:i + 1])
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
        if "书单带货笔记" in prompt:
            return json.dumps({"theme": "mock书单", "title": "mock标题：内耗的人先读这5本",
                               "body": "mock 正文。", "tags": ["书单", "阅读"],
                               "books": [{"t": f"mock书{i}", "a": "作者", "rec": "mock推荐",
                                          "card": "mock卡片文案"} for i in range(1, 6)],
                               "tail_card": "完整书单已打包，评论区领取"}, ensure_ascii=False)
        return "mock"


# ---------------------------------------------------------------- 书池

def load_pool() -> list:
    data = json.loads(SEED_F.read_text(encoding="utf-8"))
    return [b for b in data.get("books", [])
            if b.get("t") and b.get("hook") and "占位" not in (b.get("angle") or "")]


def work_dir(bid: str) -> Path:
    d = STORE / bid
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_bid() -> str:
    import hashlib
    stamp = time.strftime("%m%d%H%M%S")
    return "B" + hashlib.md5(stamp.encode()).hexdigest()[:6]


# ---------------------------------------------------------------- 卡片渲染（Pillow，懒加载）

PALETTES = [("#5F8D4E", "#F4F9F0"), ("#B85C38", "#FBF3EC"), ("#4A6FA5", "#F0F4FA"),
            ("#845EF7", "#F5F2FF"), ("#C2255C", "#FDF3F7"), ("#0CA678", "#EDFBF6")]


def _font(size: int, bold=True):
    try:
        from PIL import ImageFont
        for p in (r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
                  r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
            if Path(p).exists():
                return ImageFont.truetype(str(p), size)
    except Exception:
        pass
    try:
        from PIL import ImageFont
        return ImageFont.load_default()
    except Exception:
        return None


def _wrap(draw, text, font, max_w):
    try:
        from PIL import ImageFont
    except Exception:
        return [text]
    lines, cur = [], ""
    for ch in text:
        if draw.textlength(cur + ch, font=font) > max_w:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def make_card(out: Path, title: str, body_lines: list, tag: str = "",
              palette: tuple = None, size=(1080, 1440)):
    from PIL import Image, ImageDraw
    main, bg = palette or PALETTES[0]
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    f_big, f_mid, f_small = _font(72), _font(52), _font(36)
    y = 140
    for ln in _wrap(d, title, f_big, size[0] - 200)[:2]:
        d.text((100, y), ln, font=f_big, fill=main)
        y += 96
    d.line((100, y + 20, size[0] - 100, y + 20), fill=main, width=3)
    y += 100
    for line in body_lines:
        for ln in _wrap(d, line, f_mid, size[0] - 200):
            d.text((100, y), ln, font=f_mid, fill="#333333")
            y += 72
        y += 24
    if tag:
        d.rounded_rectangle((100, size[1] - 160, 100 + d.textlength(tag, font=f_small) + 60,
                             size[1] - 90), radius=30, fill=main)
        d.text((130, size[1] - 148), tag, font=f_small, fill="#FFFFFF")
    img.save(out)


# ---------------------------------------------------------------- 命令

def cmd_gen(args, cfg):
    llm = LLM(cfg)
    pool_all = load_pool()
    if not pool_all:
        raise SystemExit("种子书池为空/全部占位，先补 skills/booklist/seed_books.json")
    pool = pool_all[:60]
    if args.theme and any(args.theme in (b.get("c") or "") for b in pool):
        pool = [b for b in pool if args.theme in (b.get("c") or "")]
    P(f"书池 {len(pool)} 本 · 主题[{args.theme}] → 出单 {args.n} 本")
    bid = new_bid()
    d = work_dir(bid)
    prompt = skill("01_booknote.md", theme=args.theme, n=args.n,
                   pool=json.dumps(pool, ensure_ascii=False))
    note = None
    for rnd in range(1, 4):
        try:
            note = extract_json(llm.chat(prompt))
            if len(note.get("books") or []) < max(3, args.n - 2):
                raise ValueError(f"书目数不足（{len(note.get('books') or [])}）")
            break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）：{str(e)[:60]} → 重试")
    if not note:
        raise SystemExit("连续 3 次未成单")
    note.update({"bid": bid, "theme": note.get("theme") or args.theme,
                 "created": time.strftime("%F %T")})
    (d / "note.json").write_text(json.dumps(note, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    # 渲染卡片：封面 + 每本书一卡 + 尾页
    cards_dir = d / "cards"
    cards_dir.mkdir(exist_ok=True)
    pal = PALETTES[int(time.time()) % len(PALETTES)]
    books = note["books"]
    make_card(cards_dir / "00_cover.png", note["title"],
              [f"{len(books)} 本书 · {note['theme']}", "书单已备好，往下滑"], "书单", pal)
    for i, b in enumerate(books, 1):
        make_card(cards_dir / f"{i:02d}_{b['t'][:8]}.png",
                  f"《{b['t']}》",
                  [b.get("a", ""), "", b.get("card", "") or b.get("rec", "")],
                  b.get("rec", "")[:14], PALETTES[i % len(PALETTES)])
    make_card(cards_dir / f"{len(books)+1:02d}_tail.png", "拿走不谢",
              [note.get("tail_card", "完整书单已打包"), "点赞收藏，慢慢读"],
              "关注不迷路", pal)
    P(f"  ✓ {bid}《{note['title']}》")
    P(f"    卡片 {len(books)+2} 张 → {cards_dir}")
    P(f"    发布: 小红书图文按 00→{len(books)+1:02d} 顺序传卡，正文用 note.json 的 body")
    P(f"    挂车: 抖音/视频号发布后开橱窗选品，按 books 书名逐本挂链（佣金约30-50%）")


def cmd_video(args, cfg):
    d = STORE / args.bid
    if not d.exists():
        raise SystemExit(f"无 {args.bid}（booklist.py ls 查看）")
    cards = sorted((d / "cards").glob("*.png"))
    if not cards:
        raise SystemExit("无卡片，先 gen")
    ffmpeg = cfg.get("media", {}).get("ffmpeg") or "ffmpeg"
    out = d / "video.mp4"
    if len(cards) == 1:
        P("只有 1 张卡，跳过视频")
        return
    P(f"[{args.bid}] {len(cards)} 卡 → 卡点轮播 mp4（每卡 {args.dur}s，缩放缓慢推近）…")
    # d=1：每个输入帧出 1 帧（-loop 已供给 dur×25 帧），避免 zoompan 帧数乘法爆炸
    vf = ("scale=1080:1440,zoompan=z='min(zoom+0.0008,1.12)':d=1"
          ":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1440:fps=25,format=yuv420p")
    P("  生成中（concat 卡点版）…")
    lst = d / "_concat.txt"
    parts = []
    for i, c in enumerate(cards):
        part = d / f"_v{i:02d}.mp4"
        r = subprocess.run([ffmpeg, "-y", "-loop", "1", "-t", str(args.dur), "-i", str(c),
                             "-vf", vf, "-r", "25", "-pix_fmt", "yuv420p", str(part)],
                            capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise SystemExit(f"ffmpeg 失败：{r.stderr[-300:]}")
        parts.append(part)
    lst.write_text("\n".join(f"file '{p.name}'" for p in parts), encoding="utf-8")
    r = subprocess.run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", str(out)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    for p in parts:
        p.unlink()
    if r.returncode != 0:
        raise SystemExit(f"concat 失败：{r.stderr[-300:]}")
    P(f"  ✓ {out}（{len(cards)*args.dur:.0f}s，{out.stat().st_size / 1048576:.1f}MB）")
    if args.compact:
        tmp = d / "_compact.mp4"
        r = subprocess.run([ffmpeg, "-y", "-i", str(out), "-vf", "scale=864:1152",
                           "-r", "25", "-crf", "30", "-preset", "veryfast",
                           "-pix_fmt", "yuv420p", str(tmp)],
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
        if r.returncode == 0 and tmp.exists():
            tmp.replace(out)
            P(f"  ✓ 压码完成（{out.stat().st_size / 1048576:.1f}MB）")
    try:
        import diskstore
        vu = diskstore.upload(out, f"booklist/{args.bid}/video.mp4")
        cu = [diskstore.upload(c, f"booklist/{args.bid}/cards/{c.name}") for c in cards]
        cu = [u for u in cu if u]
        ent = {}
        if vu:
            ent["video"] = vu
        if cu:
            ent["cards"] = cu
        if ent:
            diskstore.save_remote(d, ent)
            P(f"  ✓ OSS 外链已登记 remote.json（{'成片 ' if vu else ''}{len(cu)} 张卡面）")
    except Exception:
        pass
    P("  发布: 抖音/视频号 → 发布后挂车（橱窗按 books 书名选品）")


def cmd_ls(args, cfg):
    if not STORE.exists():
        P("暂无书单。先: python booklist.py gen --theme 内耗自救 --n 5")
        return
    for d in sorted(STORE.iterdir()):
        if not d.is_dir():
            continue
        n = json.loads((d / "note.json").read_text(encoding="utf-8")) \
            if (d / "note.json").exists() else {}
        has_v = "有" if (d / "video.mp4").exists() else "—"
        P(f"{d.name:<9}《{n.get('title', '?')}》 {len(n.get('books', []))}本 视频:{has_v}")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · 书单带货线")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("gen", help="选题出单（图文+卡片）")
    s.add_argument("--theme", required=True, help="书单主题（如：内耗自救 / 低谷期）")
    s.add_argument("--n", type=int, default=5, help="选书数量")
    s.set_defaults(fn=cmd_gen)
    s = sub.add_parser("video", help="卡片→卡点轮播 mp4")
    s.add_argument("bid")
    s.add_argument("--dur", type=float, default=2.5, help="每卡秒数")
    s.add_argument("--compact", action="store_true", help="压码到上传友好体积")
    s.set_defaults(fn=cmd_video)
    s = sub.add_parser("ls", help="书单一览")
    s.set_defaults(fn=cmd_ls)
    args = ap.parse_args()
    cfg = load_config()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
