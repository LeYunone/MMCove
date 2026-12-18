#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · AI 图像叙事视频引擎（单文件 / 纯标准库 + Pillow + ffmpeg）

一套生产骨架跑两条内容产品线：
  民间故事/聊斋国风动画（小红书涨粉引流 + 西瓜中视频分成）
  漫剧/短剧卡点（抖音/快手，换 style_prefix 即可）

链路：故事文本 → 分镜表(LLM) → 每镜头生图(SiliconFlow 可选，无key渲染意境卡)
      → 字幕烧图 → 镜头视频(CogVideoX-Flash 可选，失败回落 zoompan 卡点)
      → 拼合成片 → 素材包（mp4 + 发布文案）

用法：
  python narrative.py board --story 故事.txt --scenes 8
  python narrative.py render <Nxxx> [--imgen]
  python narrative.py note <Nxxx>          # 生成发布文案（小红书/抖音）
  python narrative.py ls

config.json 可选节：
  "narrative": {"imgen": {"provider": "siliconflow", "api_key": "",
                          "model": "Kwai-Kolors/Kolors", "size": "1024x1024"},
                "video": {"provider": "zhipu",          # 填 zhipu 即启用真动态视频
                          "model": "cogvideox-flash",    # 免费（CogVideoX-3 ¥1/次 可升级）
                          "size": "1024x1024", "quality": "speed",
                          "with_audio": false, "max_wait": 900}}
  （video 的 api_key 留空自动复用 llm.api_key 智谱 key；重渲染先删 frames/clip_*.mp4）
"""

import argparse
import base64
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
SKILL_DIR = ROOT / "skills" / "narrative"
STORE = ROOT / "store_narrative"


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
           "narrative": {"imgen": {"provider": "", "api_key": "",
                                    "model": "Kwai-Kolors/Kolors", "size": "1024x1024"},
                         # 真动态视频层：provider="zhipu" 即启用（CogVideoX-Flash 免费，
                         # key 复用 llm.api_key；单镜头失败自动回落 zoompan 卡点）
                         "video": {"provider": "", "model": "cogvideox-flash",
                                   "size": "1024x1024", "quality": "speed",
                                   "with_audio": False, "max_wait": 900}},
           "media": {"ffmpeg": ""}}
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
        if "分镜表" in prompt:
            return json.dumps({"style_prefix": "国风水墨插画，",
                               "title": "mock故事",
                               "shots": [{"no": i, "desc": f"画面{i}",
                                          "img_prompt": f"国风水墨插画，镜头{i}",
                                          "sub": f"mock 字幕第{i}句，故事推进。",
                                          "dur": 3} for i in range(1, 6)]},
                              ensure_ascii=False)
        return json.dumps({"title": "mock发布标题", "body": "mock 文案。",
                           "tags": ["民间故事"]}, ensure_ascii=False)


# ---------------------------------------------------------------- 生图（SiliconFlow / 意境卡兜底）

def img_generate(cfg: dict, prompt: str, dest: Path) -> bool:
    im = (cfg.get("narrative") or {}).get("imgen") or {}
    key = (im.get("api_key") or "").split(",")[0].strip()
    if not key:
        return False
    body = json.dumps({"model": im.get("model", "Kwai-Kolors/Kolors"),
                       "prompt": prompt, "image_size": im.get("size", "1024x1024"),
                       "batch_size": 1, "num_inference_steps": 20,
                       "guidance_scale": 7.5}).encode()
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request("https://api.siliconflow.cn/v1/images/generations",
                                         data=body, headers={"Content-Type": "application/json",
                                                             "Authorization": "Bearer " + key,
                                                             "X-Enable-Watermark": "0"})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read().decode())
            url = (data.get("images") or [{}])[0].get("url", "")
            if not url:
                return False
            with urllib.request.urlopen(url, timeout=120) as r:
                dest.write_bytes(r.read())
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                P(f"  [imgen] 限流，{15 * attempt}s 后重试（第 {attempt}/3 次）")
                time.sleep(15 * attempt)
                continue
            return False
        except Exception:
            time.sleep(5)
    return False


def video_generate(cfg: dict, prompt: str, image_f: Path, dest: Path) -> bool:
    """CogVideoX 图生视频（智谱开放平台，cogvideox-flash 免费）：烧好字幕的帧
    → 约5s 动态镜头。返回 True=dest 已写。失败/超时 False（调用方回落 zoompan）。
    异步接口：POST /paas/v4/videos/generations → GET /paas/v4/async-result/{id}。"""
    vd = (cfg.get("narrative") or {}).get("video") or {}
    if (vd.get("provider") or "").strip() != "zhipu":
        return False
    key = ((vd.get("api_key") or "").strip() or
           ((cfg.get("llm") or {}).get("api_key") or "").split(",")[0].strip())
    if not key:
        return False
    try:
        b64 = base64.b64encode(Path(image_f).read_bytes()).decode()
    except Exception:
        return False
    if len(b64) > 5 * 1024 * 1024:      # 官方上限：图 ≤5M（base64 后）
        return False
    body = json.dumps({"model": vd.get("model") or "cogvideox-flash",
                       "prompt": (prompt or "")[:512],
                       "image_url": "data:image/png;base64," + b64,
                       "size": vd.get("size") or "1024x1024",
                       "quality": vd.get("quality") or "speed",
                       "with_audio": bool(vd.get("with_audio", False)),
                       "user_id": "planb-narrative"}).encode()
    hdr = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    try:
        req = urllib.request.Request(
            "https://open.bigmodel.cn/api/paas/v4/videos/generations",
            data=body, headers=hdr)
        with urllib.request.urlopen(req, timeout=30) as r:
            j = json.loads(r.read().decode())
        vid = j.get("id") or j.get("request_id")
        if not vid or j.get("task_status") == "FAIL":
            P(f"    [video] 提交失败：{str(j)[:140]}")
            return False
        t0 = time.time()
        while time.time() - t0 < int(vd.get("max_wait") or 900):
            time.sleep(10)
            rq = urllib.request.Request(
                f"https://open.bigmodel.cn/api/paas/v4/async-result/{vid}",
                headers={"Authorization": "Bearer " + key})
            with urllib.request.urlopen(rq, timeout=30) as r:
                j2 = json.loads(r.read().decode())
            st = j2.get("task_status")
            if st == "SUCCESS":
                url = ((j2.get("video_result") or [{}])[0].get("url") or "")
                if not url:
                    return False
                with urllib.request.urlopen(url, timeout=120) as r:
                    dest.write_bytes(r.read())
                return True
            if st == "FAIL":
                P(f"    [video] 生成失败：{str(j2)[:140]}")
                return False
        P(f"    [video] 超时（>{vd.get('max_wait') or 900}s），回落卡点")
        return False
    except Exception as e:
        P(f"    [video] 异常：{str(e)[:140]}")
        return False


def _dur_of(f: Path, ffmpeg: str) -> str:
    """实测成片时长（自报时长曾出过 34 分钟事故，一律实测）。
    ffprobe 缺席时退回解析 ffmpeg -i 的 Duration: 行。"""
    try:
        fp = Path(ffmpeg or "ffmpeg")
        probe = str(fp.with_name(fp.name.replace("ffmpeg", "ffprobe"))) if fp.name != "ffmpeg" else "ffprobe"
        r = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", str(f)],
                           capture_output=True, text=True, timeout=20)
        return f"实测 {float(r.stdout.strip()):.0f}s"
    except Exception:
        pass
    try:
        r = subprocess.run([ffmpeg or "ffmpeg", "-i", str(f)],
                           capture_output=True, text=True, timeout=20)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+)", r.stderr or "")
        if m:
            h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
            return f"实测 {h * 3600 + mi * 60 + s}s"
    except Exception:
        pass
    return "时长未测"


def _font(size: int):
    try:
        from PIL import ImageFont
        for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
            if Path(p).exists():
                return ImageFont.truetype(str(p), size)
    except Exception:
        pass
    return None


def fallback_card(dest: Path, desc: str, sub: str, size=(1080, 1440)):
    """无生图 key 时：渲染国风意境卡（大字+底纹），保证链路可交付。"""
    from PIL import Image, ImageDraw, ImageFilter
    import random
    pal = random.choice([("#3D4A3E", "#F2F5EE"), ("#54452E", "#F8F4EA"), ("#40506B", "#EFF3F9")])
    main, bg = pal
    img = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(img)
    for i in range(14):     # 淡墨点染
        x, y = random.randint(60, size[0]-60), random.randint(80, size[1]-260)
        r = random.randint(30, 120)
        d.ellipse((x-r, y-r, x+r, y+r), fill=main, outline=None)
    img = img.filter(ImageFilter.GaussianBlur(28))
    d = ImageDraw.Draw(img)
    f_big = _font(64)
    lines, y = _wrap_cn(d, desc, f_big, size[0]-200), 200
    for ln in lines[:5]:
        d.text((100, y), ln, font=f_big, fill=main)
        y += 84
    f_sub = _font(46)
    d.rounded_rectangle((70, size[1]-250, size[0]-70, size[1]-90), radius=24,
                        fill="#FFFFFF")
    sy = size[1] - 225
    for ln in _wrap_cn(d, sub, f_sub, size[0]-220)[:2]:
        d.text((110, sy), ln, font=f_sub, fill="#333333")
        sy += 62
    img.save(dest)


def _wrap_cn(d, text, font, max_w):
    lines, cur = [], ""
    for ch in text:
        if d.textlength(cur + ch, font=font) > max_w:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def burn_subtitle(src: Path, sub: str, dest: Path):
    """字幕烧进画面底部（带底条，视频清晰可读）。"""
    from PIL import Image, ImageDraw
    img = Image.open(src).convert("RGB").resize((1080, 1440))
    d = ImageDraw.Draw(img)
    f = _font(48)
    lines = _wrap_cn(d, sub, f, 1080 - 160)
    box_h = 70 * len(lines) + 40
    y0 = 1440 - 130 - box_h
    d.rounded_rectangle((60, y0, 1020, y0 + box_h), radius=20, fill=(255, 255, 255))
    y = y0 + 24
    for ln in lines[:2]:
        d.text((100, y), ln, font=f, fill="#222222")
        y += 70
    img.save(dest)


# ---------------------------------------------------------------- 命令

def new_nid() -> str:
    import hashlib
    return "N" + hashlib.md5(time.strftime("%m%d%H%M%S").encode()).hexdigest()[:6]


def cmd_board(args, cfg):
    f = Path(args.story)
    if not f.exists():
        raise SystemExit(f"故事文件不存在：{args.story}")
    story = f.read_text(encoding="utf-8", errors="replace")[:12000]
    llm = LLM(cfg)
    P(f"拆分镜：{len(story)} 字 → {args.scenes} 镜头…")
    prompt = skill("01_storyboard.md", story=story, scenes=args.scenes)
    board = None
    for rnd in range(1, 4):
        try:
            board = extract_json(llm.chat(prompt))
            if len(board.get("shots") or []) < max(4, args.scenes - 2):
                raise ValueError(f"镜头数不足（{len(board.get('shots') or [])}）")
            break
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）：{str(e)[:60]} → 重试")
    if not board:
        raise SystemExit("连续 3 次未成分镜")
    nid = new_nid()
    d = STORE / nid
    d.mkdir(parents=True, exist_ok=True)
    board.update({"nid": nid, "source": str(f),
                  "created": time.strftime("%F %T")})
    (d / "shots.json").write_text(json.dumps(board, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    P(f"  ✓ {nid}《{board.get('title', '?')}》{len(board['shots'])} 镜头 → {d/'shots.json'}")
    P(f"  渲染: python narrative.py render {nid}")


def cmd_render(args, cfg):
    d = STORE / args.nid
    shots_f = d / "shots.json"
    if not shots_f.exists():
        raise SystemExit(f"无分镜 {args.nid}（narrative.py ls 查看）")
    board = json.loads(shots_f.read_text(encoding="utf-8"))
    frames = d / "frames"
    frames.mkdir(exist_ok=True)
    ffmpeg = cfg.get("media", {}).get("ffmpeg") or "ffmpeg"
    imgen_on = args.imgen
    if not imgen_on:
        im = (cfg.get("narrative") or {}).get("imgen") or {}
        imgen_on = bool((im.get("api_key") or "").strip())
    P(f"[{args.nid}] {len(board['shots'])} 镜头 · 生图={'SiliconFlow' if imgen_on else '意境卡兜底'}")
    for s in board["shots"]:
        img_f = frames / f"{s['no']:02d}.png"
        if not img_f.exists():
            ok = img_generate(cfg, s["img_prompt"], img_f) if imgen_on else False
            if not ok:
                fallback_card(img_f, s["desc"], "")
            time.sleep(0.5 if ok else 0.05)
        sub_f = frames / f"sub_{s['no']:02d}.png"
        burn_subtitle(img_f, s["sub"], sub_f)
    # 合成：优先 CogVideoX 动态镜头，失败/未启用回落 zoompan 卡点 → concat
    vd = (cfg.get("narrative") or {}).get("video") or {}
    video_on = (vd.get("provider") or "").strip() == "zhipu"
    P(f"  镜头视频={'CogVideoX 图生视频（失败回落卡点）' if video_on else 'zoompan 静图卡点'}")
    parts, n_ai = [], 0
    for s in board["shots"]:
        part = frames / f"clip_{s['no']:02d}.mp4"
        if not part.exists():
            ok = video_generate(cfg, s.get("img_prompt") or s.get("desc"),
                                frames / f"sub_{s['no']:02d}.png", part) if video_on else False
            if ok:
                n_ai += 1
            if not ok:
                dur = s.get("dur", 3)
                # d=1：每个输入帧出 1 帧（-loop 已供给 dur×25 帧）；zoom 逐帧累积实现慢推近
                vf = ("scale=1080:1440,zoompan=z='min(zoom+0.0009,1.15)':d=1"
                      ":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1440:fps=25,"
                      "format=yuv420p")
                r = subprocess.run([ffmpeg, "-y", "-loop", "1", "-t", str(dur), "-i",
                                    str(frames / f"sub_{s['no']:02d}.png"),
                                    "-vf", vf, "-r", "25", "-crf", "28",
                                    "-pix_fmt", "yuv420p", str(part)],
                                   capture_output=True, text=True,
                                   encoding="utf-8", errors="replace")
                if r.returncode != 0:
                    raise SystemExit(f"ffmpeg 失败：{r.stderr[-300:]}")
        parts.append(part)
    lst = d / "_concat.txt"
    lst.write_text("\n".join(f"file '{p.relative_to(d).as_posix()}'" for p in parts),
                   encoding="utf-8")
    out = d / "video.mp4"
    if n_ai:
        # 动态镜头(方)与卡点(1080x1440)混排：统一归一到 1024x1024@30 再拼（黑边不裁字幕）
        vf = ("scale=1024:1024:force_original_aspect_ratio=decrease,"
              "pad=1024:1024:(ow-iw)/2:(oh-ih)/2,fps=30")
        r = subprocess.run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                            "-vf", vf, "-r", "30", "-crf", "28",
                            "-pix_fmt", "yuv420p", str(out)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    else:
        r = subprocess.run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                            "-c", "copy", str(out)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit(f"concat 失败：{r.stderr[-300:]}")
    P(f"  ✓ {out}（{_dur_of(out, ffmpeg)}，{out.stat().st_size / 1048576:.1f}MB，"
      f"AI 动态镜头 {n_ai}/{len(parts)}）")
    if args.compact:
        tmp = d / "_compact.mp4"
        cvf = "scale=810:810" if n_ai else "scale=810:1080"
        r = subprocess.run([ffmpeg, "-y", "-i", str(out), "-vf", cvf,
                           "-r", "25", "-crf", "32", "-preset", "veryfast",
                           "-pix_fmt", "yuv420p", str(tmp)],
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
        if r.returncode == 0 and tmp.exists():
            tmp.replace(out)
            P(f"  ✓ 压码完成（{out.stat().st_size / 1048576:.1f}MB）")
    try:
        import diskstore
        u = diskstore.upload(out, f"narrative/{args.nid}/video.mp4")
        if u:
            diskstore.save_remote(d, {"video": u})
            P(f"  ✓ 成片 OSS 外链: {u}")
    except Exception:
        pass
    P(f"  发布文案: python narrative.py note {args.nid}")


def cmd_note(args, cfg):
    d = STORE / args.nid
    shots_f = d / "shots.json"
    if not shots_f.exists():
        raise SystemExit(f"无分镜 {args.nid}")
    board = json.loads(shots_f.read_text(encoding="utf-8"))
    llm = LLM(cfg)
    subs = "。".join(s["sub"] for s in board["shots"])
    prompt = (f"为一条民间故事AI动画短视频写发布文案。标题《{board['title']}》，"
              f"故事梗概：{subs[:600]}。\n"
              f"输出 JSON：{{\"title\": \"小红书标题≤20字\", \"body\": \"正文120-200字\", "
              f"\"dy_title\": \"抖音标题≤18字\", \"tags\": [\"5-6个\"]}}。"
              f"不编造故事外情节，不极限词。")
    copy = extract_json(llm.chat(prompt))
    (d / "note.json").write_text(json.dumps(copy, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    P(f"  ✓ 发布文案 → {d/'note.json'}")
    P(f"    小红书: {copy.get('title')}｜抖音: {copy.get('dy_title')}")


def cmd_ls(args, cfg):
    if not STORE.exists():
        P("暂无叙事工程。先: python narrative.py board --story 故事.txt")
        return
    for d in sorted(STORE.iterdir()):
        if not d.is_dir():
            continue
        b = json.loads((d / "shots.json").read_text(encoding="utf-8")) \
            if (d / "shots.json").exists() else {}
        has_v = "有" if (d / "video.mp4").exists() else "—"
        P(f"{d.name:<9}《{b.get('title', '?')}》 {len(b.get('shots', []))}镜头 视频:{has_v}")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · AI 图像叙事视频引擎")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("board", help="故事 → 分镜表")
    s.add_argument("--story", required=True)
    s.add_argument("--scenes", type=int, default=8)
    s.set_defaults(fn=cmd_board)
    s = sub.add_parser("render", help="分镜 → 生图 → 卡点视频")
    s.add_argument("nid")
    s.add_argument("--imgen", action="store_true", help="强制用 SiliconFlow 生图（默认有key就用）")
    s.add_argument("--compact", action="store_true", help="压码到上传友好体积")
    s.set_defaults(fn=cmd_render)
    s = sub.add_parser("note", help="生成发布文案")
    s.add_argument("nid"); s.set_defaults(fn=cmd_note)
    s = sub.add_parser("ls", help="工程一览")
    s.set_defaults(fn=cmd_ls)
    args = ap.parse_args()
    cfg = load_config()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
