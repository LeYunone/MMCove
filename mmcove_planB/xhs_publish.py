#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小红书发布器（Playwright + 持久登录会话）。

登录方式：扫码授权一次，会话（cookie）持久化在 profile 目录，自动化全程不接触密码。
  - 服务器无头扫码：python xhs_publish.py login --server --qr-out store_media/xhs_qr.png
    （持续刷新二维码截图；手机小红书 App 扫图确认后自动完成）
  - 本机有头扫码：python xhs_publish.py login --headed
发布：media.py publish 走 publish_video()；也可独立调试：
  python xhs_publish.py publish <视频路径> <标题> <正文文件> [tag1,tag2]
  --cdp on  = 在你已登录的 Chrome（9222 调试端口）里执行
  --dry-run = 走完上传/填表/按钮就绪但不点发布（验证链路，不计限频）
上传全程静默（直接 set_input_files，不弹系统对话框）；发布按钮按文字「发布」精确匹配。

自我保护约束：
- 单账号；发布前必须经过流水线人工确认（media.py approve）
- 限频：每天 ≤5 条（本地计数器）；发布间隔由调用方控制
- 出现滑块/验证码：暂停等待人工处理
- 平台改版时改本文件顶部 SELECTORS
"""
import argparse
import base64
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

CREATOR = "https://creator.xiaohongshu.com/publish/publish?source=official"
HOME = "https://www.xiaohongshu.com"
DAILY_LIMIT = 5

SEL = {
    "video_tab": ['text=上传视频', 'div:has-text("上传视频")'],
    "file_input": ['input[type="file"]'],
    "title": ['input[maxlength="20"]', 'input[placeholder*="标题"]'],
    "desc": ['div[contenteditable="true"]', 'textarea[placeholder*="正文"]',
             'textarea[placeholder*="描述"]'],
    "publish_btn": ['button.publishBtn', 'button:has-text("发布")',
                    '*:text-is("发布")',
                    'div.publishBtn', 'css=button[class*="publish"]'],
    "risk": ['text=安全验证', 'text=滑块', 'iframe[src*="captcha"]'],
}


def _find(page, names, timeout=6000):
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        for sel in names:
            try:
                loc = page.locator(sel).first
                if loc.is_visible():
                    return loc
            except Exception:
                continue
        time.sleep(0.4)
    return None


def _wait_risk(page, timeout=180):
    """出现滑块/验证码时暂停，等人工处理。"""
    risk = _find(page, SEL["risk"], timeout=2500)
    if risk:
        print("  [风控] 检测到安全验证，请在浏览器窗口手动完成（3 分钟内）...")
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not _find(page, SEL["risk"], timeout=800):
                print("  [风控] 已通过")
                return True
            time.sleep(1)
        raise RuntimeError("安全验证超时未完成")
    return False


def _logged_in(ctx) -> bool:
    try:
        cookies = ctx.cookies("https://www.xiaohongshu.com")
        return any(c["name"] == "web_session" and c.get("value") for c in cookies)
    except Exception:
        return False


def _open_context(pw, profile: str, headless: bool, proxy: str = ""):
    pdir = Path(profile)
    pdir.mkdir(parents=True, exist_ok=True)
    kwargs = dict(headless=headless,
                  viewport={"width": 1380, "height": 900},
                  args=["--disable-blink-features=AutomationControlled"])
    if proxy:
        kwargs["proxy"] = {"server": proxy}
    return pw.chromium.launch_persistent_context(str(pdir), **kwargs)


# ---------------------------------------------------------------- 登录

def login_headed(profile: str):
    """本机有头扫码：弹出浏览器扫一次，回车后保存会话。"""
    with sync_playwright() as pw:
        ctx = _open_context(pw, profile, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(HOME, wait_until="domcontentloaded")
        print("[登录] 请在弹出的浏览器里扫码登录小红书；登录成功后回到这里按回车 ...")
        try:
            input()
        except EOFError:
            time.sleep(90)
        ok = _logged_in(ctx)
        ctx.close()
    print("[登录] 会话保存到", profile, "| 登录态:", ok)
    return ok


def login_qr_server(profile: str, qr_png: str, poll_sec=180, proxy: str = ""):
    """服务器无头扫码：持续把二维码截图写到 qr_png，轮询登录态。
    用户用手机小红书 App 扫截图里的码并确认；web_session cookie 出现即成功。
    二维码约 1 分钟会过期，脚本每 40 秒刷新页面重新截图（覆盖同一文件）。
    proxy：机房 IP 被小红书风控（300012）时，走本机 ssh -R 隧道的家宽出口。"""
    from playwright.sync_api import sync_playwright
    deadline = time.time() + poll_sec
    with sync_playwright() as pw:
        ctx = _open_context(pw, profile, headless=True, proxy=proxy)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if _logged_in(ctx):
            ctx.close()
            print("[登录] 会话已存在，无需扫码")
            return True
        while time.time() < deadline:
            try:
                page.goto(HOME, wait_until="domcontentloaded")
                page.wait_for_timeout(3500)
                page.screenshot(path=qr_png, full_page=False)
                if _logged_in(ctx):
                    ctx.close()
                    print("[登录] 扫码成功，会话已保存到", profile)
                    return True
                time.sleep(40)  # 等扫码；二维码过期后循环刷新
            except PWTimeout:
                time.sleep(5)
        ctx.close()
    print("[登录] 超时未完成，重新运行本命令会刷新二维码")
    return False


# ---------------------------------------------------------------- 发布

def _check_limit(profile: str) -> tuple:
    """每日限频计数器。返回 (今日已发, 是否允许)。"""
    f = Path(profile).parent / "publish_log.json"
    today = time.strftime("%Y-%m-%d")
    data = {"date": today, "count": 0}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("date") == today:
            data = d
    except Exception:
        pass
    if data["count"] >= DAILY_LIMIT:
        return data["count"], False
    return data["count"], True


def _bump_limit(profile: str):
    f = Path(profile).parent / "publish_log.json"
    today = time.strftime("%Y-%m-%d")
    data = {"date": today, "count": 0}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("date") == today:
            data = d
    except Exception:
        pass
    data["count"] = data.get("count", 0) + 1
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _find_publish_btn_pos(page, timeout=15000, name="发布"):
    """定位底部操作条按钮（默认「发布」，可传「暂存离开」）的视口坐标（x, y, disabled）。
    小红书把底部按钮条挂在 closed shadow root 里——页面级 DOM 查询全部不可见；
    CDP 可访问性树仍可见，用它拿按钮 BoxModel 中心坐标，之后鼠标坐标点击。
    找不到返回 None。"""
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        try:
            cdp = page.context.new_cdp_session(page)
            try:
                tree = cdp.send("Accessibility.getFullAXTree", {})
                for n in tree.get("nodes", []):
                    if n.get("role", {}).get("value") != "button":
                        continue
                    if n.get("name", {}).get("value") != name:
                        continue
                    nid = n.get("backendDOMNodeId")
                    if not nid:
                        continue
                    dis = any(p.get("name") == "disabled"
                              and p.get("value", {}).get("value") is True
                              for p in n.get("properties", []))
                    bm = cdp.send("DOM.getBoxModel", {"backendNodeId": nid})
                    quad = (bm.get("model", {}).get("content")
                            or bm.get("model", {}).get("border") or [])
                    if len(quad) < 8:
                        continue
                    xs, ys = quad[0::2], quad[1::2]
                    return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2, dis
            finally:
                cdp.detach()
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return None


def _chrome_hwnd_by_title(title_kw: str):
    """按标题关键字找 Chrome 主窗口句柄（Windows）。找不到返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hits = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, lp):
            if user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                if buf.value and title_kw in buf.value:
                    hits.append(hwnd)
            return True

        user32.EnumWindows(cb, 0)
        return hits[0] if hits else None
    except Exception:
        return None


def _window_show(page, hide: bool):
    """把承载此页面的 Chrome 窗口移回屏幕中央(hide=False)或移到屏幕外(hide=True)。"""
    try:
        page.bring_to_front()          # 先激活 tab，让窗口标题同步为当前页标题
        kw = (page.title() or "")[:24]
        if not kw:
            return
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = _chrome_hwnd_by_title(kw)
        if not hwnd:
            return
        if hide:
            user32.SetWindowPos(hwnd, 0, -30000, -30000, 0, 0, 0x0001 | 0x0004)
        else:
            user32.SetWindowPos(hwnd, 0, 140, 70, 1340, 950, 0x0040)
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _find_schedule_btn_pos(page, timeout=15000):
    """定位定时模式下的底部确认按钮「定时发布」（a11y 树里开关同名，靠 checked 属性区分）。"""
    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        try:
            cdp = page.context.new_cdp_session(page)
            try:
                tree = cdp.send("Accessibility.getFullAXTree", {})
                for n in tree.get("nodes", []):
                    if n.get("role", {}).get("value") != "button":
                        continue
                    if n.get("name", {}).get("value") != "定时发布":
                        continue
                    if any(p.get("name") == "checked" for p in n.get("properties", [])):
                        continue          # 开关本体，跳过
                    nid = n.get("backendDOMNodeId")
                    if not nid:
                        continue
                    bm = cdp.send("DOM.getBoxModel", {"backendNodeId": nid})
                    quad = (bm.get("model", {}).get("content")
                            or bm.get("model", {}).get("border") or [])
                    if len(quad) < 8:
                        continue
                    xs, ys = quad[0::2], quad[1::2]
                    return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2
            finally:
                cdp.detach()
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return None


def _do_publish(page, video_path: str, title: str, body: str, tags: list, cnt: int,
                dry_run: bool = False, manual_click: bool = False,
                save_draft: bool = False, manual_wait: int = 1800,
                schedule: bool = False) -> str:
    """在给定页面上完成创作者页发布流程（上传/填表/发布）。
    上传方式：直接对页面隐藏的 input[type=file] set_input_files —— 全程静默，
    不弹系统文件对话框、无需 pywinauto 键盘输入；
    另挂 filechooser 兜底：万一脚本点到上传区域，浏览器文件选择事件也会被
    Playwright 接管并自动填入视频，同样不会弹出系统对话框。
    dry_run=True：走完全流程到发布按钮就绪，但不点击（用于验证链路，不计限频）。"""
    vpath = str(Path(video_path).resolve())
    page.goto(CREATOR, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    _wait_risk(page)
    _window_show(page, hide=True)   # 备料期间窗口收至屏幕外（后台静默）；半自动点发布时再弹出
    # 切上传视频 tab（容错：可能已激活；点击被 filechooser 兜底网保护）
    page.once("filechooser", lambda fc: fc.set_files(vpath))
    tab = _find(page, SEL["video_tab"])
    if tab:
        try:
            tab.click(timeout=4000, force=True)
        except Exception:
            pass
        page.wait_for_timeout(1500)
    # ---------- 上传：优先走「真实点击上传区 + filechooser」标准输入路径 ----------
    # 页面侧信号序列（鼠标移动→可信 click→文件选择器→change）与人工选择一致，
    # 比直接对隐藏 input set_input_files（无 click 前导）更接近真人；
    # 定位不到上传区时回退 set_input_files。
    print(f"  [上传] 提交视频文件（今日第 {cnt + 1} 条）...", flush=True)
    uploaded_via = ""
    try:
        with page.expect_file_chooser() as fc_info:
            page.locator("div.drag-over, .upload-wrapper").first.click(timeout=8000)
        fc_info.value.set_files(vpath)
        uploaded_via = "click+filechooser"
    except Exception:
        fin = page.locator('input[type="file"][accept*="video"]').first
        if fin.count() == 0:
            fin = page.locator('input[type="file"]').first
        if fin.count() > 0:
            fin.set_input_files(vpath)
            uploaded_via = "input"
        else:
            page.locator('text=上传视频').first.click(timeout=10000, force=True)
            uploaded_via = "fallback-click"
    print(f"  [上传] 提交方式 {uploaded_via}，等待平台接收 ...", flush=True)
    # ---------- 等上传完成（表单出现 / 失败提示）----------
    print("  [上传] 视频提交中（家宽上行需数分钟）...", flush=True)
    upload_ok = False
    deadline = time.time() + 600
    while time.time() < deadline:
        page.wait_for_timeout(5000)
        if page.locator('input[maxlength="20"]').count() > 0 or \
                page.locator('input[placeholder*="标题"]').count() > 0:
            upload_ok = True
            break
        try:
            body_txt = page.locator("body").inner_text(timeout=3000)
        except Exception:
            body_txt = ""
        if "上传失败" in body_txt:
            print("  [上传] 平台报上传失败", flush=True)
            break
    _wait_risk(page)
    page.wait_for_timeout(2500)   # 表单渲染稳定后再动（也去掉毫秒级程序衔接感）
    if not upload_ok:
        print("  [警告] 未确认上传成功，继续尝试填写发布 ...")
    # ---------- 标题（为空则用正文前 20 字，避免按钮因缺标题 disabled）----------
    if not title.strip():
        title = (body or "").strip().replace("\n", " ")[:20]
    tinp = page.locator('input[maxlength="20"]').first
    if tinp.count() == 0:
        tinp = page.locator('input[placeholder*="标题"]').first
    if tinp.count() > 0:
        tinp.fill(title[:20])
    # ---------- 正文 ----------
    desc = page.locator('div[contenteditable="true"]').first
    full_text = (body + chr(10) + " ".join(tags)).strip()
    if desc.count() > 0:
        desc.click()
        page.keyboard.insert_text(full_text[:1000])
        page.wait_for_timeout(800)
        page.keyboard.press("Escape")
    else:
        print("  [警告] 未找到正文输入框，仅填写标题")
    _wait_risk(page)
    # ---------- 发布按钮：closed shadow root 内，CDP 可访问性树定位坐标后鼠标点击 ----------
    pos = _find_publish_btn_pos(page, timeout=20000)
    if not pos:
        try:
            page.screenshot(path="publish_debug.png", timeout=10000)
        except Exception:
            pass
        raise RuntimeError("找不到发布按钮（可访问性树无命中，已截图 publish_debug.png，平台可能改版）")
    x, y, dis = pos
    print("  [发布] 已定位发布按钮 @(%.0f,%.0f)%s，等待视频处理/必填项就绪 ..." % (
        x, y, " [disabled]" if dis else ""), flush=True)
    if dry_run:
        try:
            page.screenshot(path="publish_dryrun_ok.png", timeout=10000)
        except Exception:
            pass
        print("  [dry-run] 全链路就绪：上传完成、表单已填、发布按钮已定位（未发布）", flush=True)
        return "DRYRUN_OK"
    if manual_click:
        # ---------- 弹出模式：备好一切，窗口弹出等人工点「发布」 ----------
        for _ in range(60):            # 先等视频处理完（按钮可点）
            if not dis:
                break
            page.wait_for_timeout(5000)
            p2 = _find_publish_btn_pos(page, timeout=3000)
            if p2:
                x, y, dis = p2
        try:
            _window_show(page, hide=False)      # 弹回屏幕中央等用户点发布
        except Exception:
            pass
        print("  [半自动] ✋ 已就绪：视频已上传、文案已填好——请在弹出的浏览器窗口里点「发布」"
              "（等待 %d 分钟）..." % (manual_wait // 60), flush=True)
        deadline = time.time() + manual_wait
        while time.time() < deadline:
            page.wait_for_timeout(3000)
            if "/publish/publish" not in page.url:
                _wait_risk(page)
                _window_show(page, hide=True)   # 发布完成，窗口收回屏幕外
                return page.url
            try:
                if "发布成功" in page.locator("body").inner_text(timeout=2000):
                    _wait_risk(page)
                    _window_show(page, hide=True)
                    return "published"
            except Exception:
                pass
        return "STAGED_TIMEOUT"
    if schedule:
        # ---------- 定时模式：开平台官方「定时发布」（默认 +1h），到点平台服务器自动执行 ----------
        # 发布时刻账号客户端零活动——平台官方功能，非模拟真人。
        for _ in range(60):            # 等视频处理完（发布按钮可点）
            if not dis:
                break
            page.wait_for_timeout(5000)
            p2 = _find_publish_btn_pos(page, timeout=3000)
            if p2:
                x, y, dis = p2
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1500)
        page.evaluate("() => {const c=document.querySelector("
                      "'.post-time-wrapper input[type=checkbox]'); if(c) c.click()}")
        page.wait_for_timeout(2000)
        pt = page.evaluate("() => (document.querySelector('.post-time-wrapper')||{}).innerText")
        print("  [定时] 已开启定时发布：%s（平台默认 1 小时后自动执行）"
              % (pt or "").replace(chr(10), " "), flush=True)
        spos = _find_schedule_btn_pos(page, timeout=20000)
        if not spos:
            try:
                page.screenshot(path="schedule_debug.png", timeout=10000)
            except Exception:
                pass
            raise RuntimeError("找不到「定时发布」确认按钮（已截图 schedule_debug.png）")
        page.mouse.click(*spos)
        ok = ""
        deadline = time.time() + 60
        while time.time() < deadline:
            page.wait_for_timeout(3000)
            if "published=true" in page.url or "/publish/publish" not in page.url:
                ok = page.url
                break
        if not ok:
            raise RuntimeError("定时发布未确认成功（60 秒无跳转）")
        _wait_risk(page)
        print("  [定时] ✅ 定时任务已提交——到点由平台自动发布，全程无需人工", flush=True)
        return "scheduled"
    if save_draft:
        # ---------- 草稿模式：自动上传+填文案后点「暂存离开」存草稿，发布在手机端完成 ----------
        for _ in range(60):            # 先等视频处理完（按钮可点）
            if not dis:
                break
            page.wait_for_timeout(5000)
            p2 = _find_publish_btn_pos(page, timeout=3000)
            if p2:
                x, y, dis = p2
        dpos = _find_publish_btn_pos(page, timeout=15000, name="暂存离开")
        if not dpos:
            try:
                page.screenshot(path="draft_debug.png", timeout=10000)
            except Exception:
                pass
            raise RuntimeError("找不到「暂存离开」按钮（已截图 draft_debug.png）")
        dx, dy, ddis = dpos
        page.once("dialog", lambda d: d.accept())   # 可能的「确定暂存」确认框
        print("  [草稿] 点击「暂存离开」保存草稿 ...", flush=True)
        page.mouse.click(dx, dy)
        saved = ""
        deadline = time.time() + 60
        while time.time() < deadline:
            page.wait_for_timeout(3000)
            if "/publish/publish" not in page.url:
                saved = page.url
                break
            try:
                txt = page.locator("body").inner_text(timeout=2000)
                if "草稿" in txt and ("成功" in txt or "已保存" in txt):
                    saved = "draft"
                    break
            except Exception:
                pass
        if not saved:
            raise RuntimeError("暂存草稿未确认成功（60 秒无跳转/提示）")
        _wait_risk(page)
        print("  [草稿] ✅ 已保存到草稿箱——请在手机小红书 App 草稿箱里检查并发布", flush=True)
        return "draft"
    # 点击并确认结果；视频处理期间按钮点击无效，循环重试（重定位坐标，最多 ~3 分钟）
    note_url = ""
    for attempt in range(36):
        page.mouse.click(x, y)
        for _ in range(6):   # 点击后等 3s×6 再判结果
            page.wait_for_timeout(3000)
            if "/publish/publish" not in page.url:
                note_url = page.url
                break
            try:
                if "发布成功" in page.locator("body").inner_text(timeout=3000):
                    note_url = "published"
                    break
            except Exception:
                pass
        if note_url:
            break
        p2 = _find_publish_btn_pos(page, timeout=3000)
        if p2:
            x, y, dis = p2
            if dis:
                print("  [发布] 按钮仍 disabled（视频处理中），第 %d 次等待 ..." % (attempt + 1), flush=True)
        page.wait_for_timeout(2000)
    _wait_risk(page)
    if not note_url:
        try:
            page.screenshot(path="publish_click_fail.png", timeout=10000)
        except Exception:
            pass
        raise RuntimeError("点击发布后未确认成功（已截图 publish_click_fail.png）")
    return note_url


def publish_video(video_path: str, title: str, body: str, tags: list, xcfg: dict,
                  dry_run: bool = False, manual_click: bool = False) -> str:
    """profile 会话模式发布：用 login 命令扫码保存的会话独立浏览器执行。"""
    profile = xcfg.get("profile") or str(Path(__file__).parent / "store_media" / ".xhs_profile")
    cnt, allowed = _check_limit(profile)
    if not allowed:
        raise RuntimeError(f"今日已发布 {cnt} 条，达到限频上限 {DAILY_LIMIT}，明天再发")
    with sync_playwright() as pw:
        ctx = _open_context(pw, profile, headless=bool(xcfg.get("headless")),
                            proxy=xcfg.get("proxy") or "")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            note_url = _do_publish(page, video_path, title, body, tags, cnt, dry_run,
                                   manual_click)
        finally:
            ctx.close()
    if not dry_run and note_url != "STAGED_TIMEOUT":
        _bump_limit(profile)
    return note_url


def publish_video_cdp(cdp: str, video_path: str, title: str, body: str, tags: list,
                      dry_run: bool = False, manual_click: bool = False,
                      save_draft: bool = False, manual_wait: int = 0,
                      schedule: bool = False) -> str:
    """接管模式：连接用户已打开的 Chrome（--remote-debugging-port），
    在用户自己的浏览器里执行发布（真实环境最友好）。要求该 Chrome 已登录小红书。
    schedule=True 定时模式（推荐）：设平台官方定时发布（+1h），到点平台自动执行。
    manual_click=True 弹出模式：窗口弹出等人工点发布。
    save_draft=True 草稿模式：存草稿（手机 App 不同步网页草稿）。"""
    manual_wait = manual_wait or int(os.environ.get("XHS_MANUAL_WAIT", "1800"))
    cnt, allowed = _check_limit(str(Path(tempfile.gettempdir()) / "xhs_cdp"))
    if not allowed:
        raise RuntimeError(f"今日已发布 {cnt} 条，达到限频上限 {DAILY_LIMIT}，明天再发")
    note_url = "published"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(cdp, timeout=10000)
        except Exception as e:
            raise SystemExit("[错误] 连不上你的 Chrome：先用「启动小红书浏览器.bat」打开浏览器（带调试端口），"
                             "并确认已登录小红书。详情：" + str(e)[:120])
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = ctx.new_page()
        try:
            page.goto(HOME, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            cookies = ctx.cookies("https://www.xiaohongshu.com")
            if not any(c["name"] == "web_session" and c.get("value") for c in cookies):
                page.close()
                raise SystemExit("[错误] 这个 Chrome 里还没有登录小红书：请先在该窗口打开 xiaohongshu.com 手动扫码登录")
            note_url = _do_publish(page, video_path, title, body, tags, cnt, dry_run,
                                   manual_click, save_draft, manual_wait, schedule)
        finally:
            page.close()
        browser.close()
    if not dry_run and note_url != "STAGED_TIMEOUT":
        _bump_limit(str(Path(tempfile.gettempdir()) / "xhs_cdp"))
    return note_url


def _connect_or_launch(pw, cdp: str):
    """连接已开调试端口的 Chrome；连不上则用小红书浏览器.bat 同款 profile 自动拉起。"""
    try:
        return pw.chromium.connect_over_cdp(cdp, timeout=5000)
    except Exception:
        pass
    port = cdp.rsplit(":", 1)[-1].rstrip("/") or "9222"
    import subprocess
    pdir = Path(os.environ.get("LOCALAPPDATA", "")) / "xhs_chrome"
    pdir.mkdir(parents=True, exist_ok=True)
    chrome = None
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(c).exists():
            chrome = c
            break
    if not chrome:
        raise RuntimeError("找不到 Chrome/Edge，请先运行 启动小红书浏览器.bat")
    print("  [CDP] 浏览器未在运行，自动拉起（profile=" + str(pdir) + "）...")
    subprocess.Popen([chrome, f"--remote-debugging-port={port}",
                      "--user-data-dir=" + str(pdir),
                      "--window-size=1340,950",
                      "https://creator.xiaohongshu.com/publish/publish?source=official"])
    for _ in range(25):
        time.sleep(1)
        try:
            return pw.chromium.connect_over_cdp(cdp, timeout=5000)
        except Exception:
            continue
    raise RuntimeError("CDP 端口连不上（" + cdp + "）")


def publish_note_cdp(cdp: str, image_paths: list, title: str, body: str,
                     tags: list = None, dry_run: bool = False) -> str:
    """小红书图文笔记发布（CDP 接管模式）。返回 'published' / 'DRYRUN_OK'。
    图文流程与视频同底座：上传走隐藏 input set_input_files（静默多图），
    发布按钮在 closed shadow root，用 a11y 树定位坐标后鼠标点击。"""
    from pathlib import Path as _P
    tags = tags or []
    imgs = [str(_P(p).resolve()) for p in image_paths]
    with sync_playwright() as pw:
        browser = _connect_or_launch(pw, cdp)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = None
        for pg in ctx.pages:
            if "creator.xiaohongshu.com" in (pg.url or ""):
                page = pg
                break
        if page is None:
            page = ctx.new_page()
        page.bring_to_front()
        page.goto(CREATOR, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        page.reload(wait_until="domcontentloaded")   # 清掉可能残留的未发布草稿
        page.wait_for_timeout(3000)
        if not _logged_in_cdp(page):
            raise RuntimeError("创作者平台未登录：先运行 启动小红书浏览器.bat 扫码登录一次")
        _wait_risk(page)
        # 切到「上传图文」tab：窗口可能在屏幕外（鼠标点击会 viewport 外失败），用 JS 直点
        try:
            page.evaluate("""() => {
              const tabs = [...document.querySelectorAll('div.creator-tab')];
              const t = tabs.find(x => x.textContent.includes('上传图文'));
              if (t) t.click();
            }""")
        except Exception:
            pass
        page.wait_for_timeout(1500)
        # 多图上传：静默 set_input_files
        fin = page.locator('input[type="file"][accept*="image"]').first
        if fin.count() == 0:
            fin = page.locator('input[type="file"]').first
        if fin.count() == 0:
            raise RuntimeError("找不到图片上传入口（平台可能改版）")
        print(f"  [上传] 提交 {len(imgs)} 张图文卡 ...", flush=True)
        fin.set_input_files(imgs)
        ok = False
        deadline = time.time() + 120
        while time.time() < deadline:
            page.wait_for_timeout(3000)
            # 图文表单的标题框无 maxlength 属性，用占位符识别（"填写标题会有更多赞哦"）
            if page.locator('input[placeholder*="标题"]').count() > 0:
                ok = True
                break
            try:
                if "上传失败" in page.locator("body").inner_text(timeout=2000):
                    raise RuntimeError("平台报上传失败")
            except RuntimeError:
                raise
            except Exception:
                pass
        _wait_risk(page)
        page.wait_for_timeout(2000)
        if not ok:
            raise RuntimeError("上传后表单未就绪（超时）")
        tinp = page.locator('input[placeholder*="标题"]').first
        tinp.fill((title or "")[:20])
        desc = page.locator('div[contenteditable="true"]').first
        full_text = (body + "\n" + " ".join(tags)).strip()
        if desc.count() > 0:
            desc.click()
            page.keyboard.insert_text(full_text[:1000])
            page.wait_for_timeout(800)
            page.keyboard.press("Escape")
        _wait_risk(page)
        pos = _find_publish_btn_pos(page, timeout=20000)
        if not pos:
            try:
                page.screenshot(path="note_debug.png", timeout=10000)
            except Exception:
                pass
            raise RuntimeError("找不到发布按钮（已截图 note_debug.png）")
        x, y, dis = pos
        print("  [发布] 已定位发布按钮 @(%.0f,%.0f)%s" % (
            x, y, " [disabled]" if dis else ""), flush=True)
        if dry_run:
            try:
                page.screenshot(path="note_dryrun_ok.png", timeout=10000)
            except Exception:
                pass
            print("  [dry-run] 图文全链路就绪（未发布）", flush=True)
            return "DRYRUN_OK"
        for _ in range(40):     # 等图片处理完（按钮可点）
            if not dis:
                break
            page.wait_for_timeout(3000)
            p2 = _find_publish_btn_pos(page, timeout=3000)
            if p2:
                x, y, dis = p2
        if dis:
            raise RuntimeError("发布按钮仍 disabled（图片未处理完或必填缺失）")
        page.mouse.click(x, y)
        deadline = time.time() + 60
        while time.time() < deadline:
            page.wait_for_timeout(2500)
            try:
                if "发布成功" in page.locator("body").inner_text(timeout=2000):
                    return "published"
            except Exception:
                pass
            if "/publish/publish" not in page.url:
                return "published"
        return "unknown"


def _logged_in_cdp(page) -> bool:
    try:
        for c in page.context.cookies(["https://creator.xiaohongshu.com",
                                       "https://www.xiaohongshu.com"]):
            if c["name"] == "web_session" and c.get("value"):
                return True
    except Exception:
        pass
    return False


def agent(server, user, password, profile, interval=30, headless=False, cdp="",
          manual=False, draft=False, schedule=False):
    """常驻本机发布代理：轮询服务器发布队列，用本机浏览器（家宽 IP）执行发布。
    server 传基础地址（如 https://auto.leyunone.com），user/password 为 UI basic auth。
    --cdp http://localhost:9222 = 接管模式：发布动作在你自己打开并登录的 Chrome 里触发（推荐）。
    --schedule = 定时模式（推荐）：设平台官方定时发布（+1h 自动执行），全程无人。
    --manual = 弹出模式：窗口弹出等人工点「发布」。
    --draft  = 草稿模式：存草稿（手机 App 不同步网页草稿，慎选）。"""
    token = base64.b64encode((user + ":" + password).encode()).decode()

    def api(path, method="GET", body=None):
        url = server.rstrip("/") + "/" + path.lstrip("/")
        req = urllib.request.Request(url, method=method,
                                     data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Basic " + token})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))

    def download(url, dest):
        req = urllib.request.Request(url, headers={"Authorization": "Basic " + token})
        with urllib.request.urlopen(req, timeout=600) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)

    print("[agent] 启动：轮询 " + server + "（每 " + str(interval) + "s，限频 " + str(DAILY_LIMIT) + " 条/天，Ctrl+C 停止）")
    if cdp:
        print("[agent] 接管模式：发布动作在你已登录的 Chrome 里触发（" + cdp + "）")
    else:
        print("[agent] profile 模式：发布动作在独立浏览器里（profile=" + profile + "）")
    if schedule:
        print("[agent] 定时模式：自动上传+填文案+设平台官方定时发布（1 小时后自动执行）——全程无人")
    if manual:
        print("[agent] 弹出模式：自动上传+填文案后窗口弹出，发布由你在电脑上点「发布」")
    if draft:
        print("[agent] 草稿模式：自动上传+填文案+存草稿（注意：手机 App 草稿箱看不到网页版草稿）")
    xcfg = {"profile": profile, "headless": headless}
    while True:
        task = None
        try:
            task = api("/api/media/publish-queue/claim", "POST", {"agent": "local"})
            if task.get("work_id"):
                wid = task["work_id"]
                print("[agent] 领到任务:", wid)
                if task.get("pub_type") == "note":
                    # ---- 图文笔记（货物流水线引流文章）：下载素材 zip → 解包 → 图文发布 ----
                    try:
                        zpath = Path(tempfile.gettempdir()) / ("xhs_%s_ads.zip" % wid)
                        download(task["media_url"], zpath)
                        xdir = Path(tempfile.gettempdir()) / ("xhs_%s_ads" % wid)
                        if xdir.exists():
                            shutil.rmtree(xdir, ignore_errors=True)
                        import zipfile
                        with zipfile.ZipFile(zpath) as z:
                            z.extractall(xdir)
                        imgs = sorted(xdir.glob("*.png"))
                        note_cdp = cdp or "http://localhost:9222"
                        print("  [图文] %d 张卡，CDP %s 发布 ..." % (len(imgs), note_cdp))
                        res = publish_note_cdp(note_cdp, [str(p) for p in imgs],
                                               task.get("title", ""),
                                               task.get("body", ""),
                                               task.get("tags", []))
                        api("/api/media/publish-result", "POST",
                            {"work_id": wid, "ok": res == "published", "url": res})
                        print("[agent] 图文发布完成:", wid, res)
                    except SystemExit as e:
                        print("[agent] 图文发布失败:", str(e)[:150])
                        api("/api/media/publish-result", "POST",
                            {"work_id": wid, "ok": False})
                    except Exception as e:
                        print("[agent] 图文发布异常:", str(e)[:150])
                        try:
                            api("/api/media/publish-result", "POST",
                                {"work_id": wid, "ok": False})
                        except Exception:
                            pass
                    time.sleep(interval)
                    continue
                dest = Path(tempfile.gettempdir()) / ("xhs_%s.mp4" % wid)
                download(task["media_url"], dest)
                print("  [下载] 物料完成")
                if cdp:
                    url = publish_video_cdp(cdp, str(dest), task.get("title", ""),
                                            task.get("body", ""), task.get("tags", []),
                                            manual_click=manual, save_draft=draft,
                                            schedule=schedule)
                else:
                    url = publish_video(str(dest), task.get("title", ""),
                                        task.get("body", ""), task.get("tags", []),
                                        xcfg, manual_click=manual)
                if url == "scheduled":
                    print("[agent] ⏰ %s 定时发布已设置（1 小时后平台自动执行）" % wid)
                    api("/api/media/publish-result", "POST",
                        {"work_id": wid, "ok": True, "url": "scheduled"})
                elif url == "STAGED_TIMEOUT":
                    print("[agent] ⏳ %s 等待人工点击超时——页面仍在浏览器里，可继续手动点发布；"
                          "工程已退回 approved，发完后可在 UI 用「回填链接」登记" % wid)
                    api("/api/media/publish-result", "POST",
                        {"work_id": wid, "ok": False})
                elif url == "draft":
                    print("[agent] 📝 %s 已存草稿——请在手机小红书 App 草稿箱检查并发布；"
                          "发完后可在 UI 回填笔记链接" % wid)
                    api("/api/media/publish-result", "POST",
                        {"work_id": wid, "ok": True, "url": "draft"})
                else:
                    api("/api/media/publish-result", "POST",
                        {"work_id": wid, "ok": True, "url": url})
                    print("[agent] 发布完成:", wid)
            else:
                print("[agent] 队列空，等待 ...")
        except KeyboardInterrupt:
            print("[agent] 已停止")
            break
        except SystemExit as e:
            print("[agent] 发布失败:", str(e)[:150])
            try:
                api("/api/media/publish-result", "POST",
                    {"work_id": task.get("work_id", ""), "ok": False})
            except Exception:
                pass
            time.sleep(interval)
        except Exception as e:
            print("[agent] 轮询错误:", str(e)[:120])
            if task and task.get("work_id"):   # 物料下载/发布异常也要回报，防工程卡 publishing
                try:
                    api("/api/media/publish-result", "POST",
                        {"work_id": task["work_id"], "ok": False})
                except Exception:
                    pass
        time.sleep(interval)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="小红书发布器（登录/发布）")
    ap.add_argument("cmd", choices=["login", "publish", "agent"])
    ap.add_argument("--profile", default=str(Path(__file__).parent / "store_media" / ".xhs_profile"))
    ap.add_argument("--server", action="store_true", help="服务器无头扫码（二维码写到 --qr-out）")
    ap.add_argument("--headed", action="store_true", help="本机有头扫码")
    ap.add_argument("--qr-out", default=str(Path(__file__).parent / "store_media" / "xhs_qr.png"))
    ap.add_argument("--poll", type=int, default=240, help="扫码等待秒数")
    ap.add_argument("--video", default="", help="publish: 视频文件路径")
    ap.add_argument("--title", default="", help="publish: 标题（≤20字）")
    ap.add_argument("--body-file", default="", help="publish: 正文文件路径")
    ap.add_argument("--tags", default="", help="publish: 空格分隔的标签")
    ap.add_argument("--cfg", default=str(Path(__file__).parent / "config.json"))
    ap.add_argument("--server-url", default="", help="agent: 流水线地址（如 https://auto.leyunone.com）")
    ap.add_argument("--user", default="", help="agent: UI basic auth 用户名")
    ap.add_argument("--pass", dest="password", default="", help="agent: UI basic auth 密码")
    ap.add_argument("--interval", type=int, default=30, help="agent: 轮询间隔秒")
    ap.add_argument("--headless", action="store_true", help="agent: 无头发布")
    ap.add_argument("--cdp", default="", help="接管你已登录的 Chrome（填 on = http://localhost:9222）")
    ap.add_argument("--schedule", action="store_true",
                    help="定时模式（推荐）：设平台官方定时发布（+1h 自动执行），全程无人")
    ap.add_argument("--manual", action="store_true",
                    help="弹出模式：自动上传+填文案后窗口弹出，人工点「发布」")
    ap.add_argument("--draft", action="store_true",
                    help="草稿模式：自动上传+填文案后存草稿（手机 App 不同步网页草稿）")
    ap.add_argument("--dry-run", action="store_true",
                    help="publish: 走完上传/填表/按钮就绪但不点发布（验证链路，不计限频）")
    ap.add_argument("--proxy", default="", help="浏览器代理（机房 IP 被风控时走本机 ssh -R 隧道出口）")
    a = ap.parse_args()
    if a.cmd == "login":
        if a.server:
            ok = login_qr_server(a.profile, a.qr_out, a.poll, a.proxy)
            sys.exit(0 if ok else 1)
        login_headed(a.profile)
        sys.exit(0)
    if a.cmd == "agent":
        if not (a.server_url and a.user and a.password):
            print("[错误] agent 需要 --server --user --pass（UI 的 basic auth 凭据）")
            sys.exit(2)
        cdp = "http://localhost:9222" if a.cdp in ("on", "1", "true") else a.cdp
        agent(a.server_url, a.user, a.password, a.profile, a.interval, a.headless, cdp,
              bool(a.manual), bool(a.draft), bool(a.schedule))
        sys.exit(0)
    if a.cmd == "publish":
        body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file else ""
        tags = [t for t in a.tags.split() if t]
        if a.cdp:
            cdp = "http://localhost:9222" if a.cdp in ("on", "1", "true") else a.cdp
            url = publish_video_cdp(cdp, a.video, a.title, body, tags, a.dry_run,
                                    bool(a.manual), bool(a.draft),
                                    schedule=bool(a.schedule))
        else:
            cfg = json.loads(Path(a.cfg).read_text(encoding="utf-8"))
            url = publish_video(a.video, a.title, body, tags, cfg.get("xhs") or {}, a.dry_run,
                                bool(a.manual))
        print(url)


if __name__ == "__main__":
    main()
