#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 闲鱼协议客户端（goofish.com 网页端 MTop 直调）
零外部依赖（stdlib + websocket-client，后者的发货 IM 用）。

协议要点（参考 goofish-auto-ops，MIT）：
  - MTop: POST https://h5api.m.goofish.com/h5/{api}/{v}/?jsv=2.7.2&appKey=34839810&t=..&sign=..
    sign = md5("{token}&{t}&{appKey}&{data}")，token = cookie _m_h5_tk 前段
  - 令牌过期(TOKEN_EXOIRED/EMPTY)：合并响应 Set-Cookie 后重试一次
  - 商品图上传: POST stream-upload.goofish.com/api/upload.api (multipart, appkey=xy_chat)
  - 发布: mtop.idle.pc.idleitem.publish → data.itemId
  - 待发货订单: mtop.taobao.idle.trade.merchant.sold.get (seller origin, queryCode=NOT_SHIP)
  - 虚拟发货确认: mtop.taobao.idle.logistic.consign.dummy
  - IM 发文本: mtop.taobao.idlemessage.pc.login.token 拿 accessToken
    → wss://wss-goofish.dingtalk.com/ WS: /reg → /r/SingleChatConversation/create
      → /r/MessageSend/sendByReceiverScope（uuid 幂等去重）
  - 写操作（上架/改/下架）强制 ≥60s 间隔防风控

命令：
  python fish.py login                 # 弹浏览器扫码，回车后保存 Cookie
  python fish.py whoami                # 测会话有效性
  python fish.py orders                # 列待发货订单
  python fish.py send --buyer 123 --text "链接:xx 提取码:yy"
  python fish.py consign --order 789   # 确认虚拟发货
"""

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
SESSION_F = ROOT / "store_goods" / "_xianyu_session.json"
SLOT_F = ROOT / "store_goods" / "_xianyu_write_slot.json"

APP_KEY = "34839810"
HOST = "https://h5api.m.goofish.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "Chrome/151.0 Safari/537.36")
UPLOAD_ENDPOINT = "https://stream-upload.goofish.com/api/upload.api"
SELLER_ORIGIN = "https://seller.goofish.com"
WRITE_INTERVAL_S = 60
RENEWABLE = ["_m_h5_tk", "_m_h5_tk_enc", "cookie2", "sgcookie", "t", "_tb_token_",
             "cna", "unb", "uc1", "cookie17", "lgc", "tracknick", "havana_lgc",
             "havana_lgc2_77", "havana_login", "csg", "last_u_xianyeb_web",
             "last_u_xianyu_web", "last_cc", "_uab_collina", "isg", "l", "tfstk",
             "xlly_s", "thw"]

IM_APP_KEY = "444e9908a51d1cb236a27862abc769c9"
IM_WS_URL = "wss://wss-goofish.dingtalk.com/"
IM_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "Chrome/151.0 Safari/537.36 NetType/WIFIMgo")


def P(msg=""):
    print(msg, flush=True)


# ---------------------------------------------------------------- 会话

def load_session() -> str:
    if not SESSION_F.exists():
        raise SystemExit("[错误] 无闲鱼会话。先运行: python fish.py login")
    return json.loads(SESSION_F.read_text(encoding="utf-8"))["cookie"]


def save_session(cookie: str):
    SESSION_F.parent.mkdir(parents=True, exist_ok=True)
    SESSION_F.write_text(json.dumps(
        {"cookie": cookie, "updated": time.strftime("%F %T")},
        ensure_ascii=False, indent=2), encoding="utf-8")


def cookie_map(cookie: str) -> dict:
    out = {}
    for part in cookie.split(";"):
        part = part.strip()
        i = part.find("=")
        if i > 0:
            out[part[:i]] = part[i + 1:]
    return out


def cookie_get(cookie: str, name: str) -> str:
    return cookie_map(cookie).get(name, "")


def merge_cookie(cookie: str, updates: dict) -> str:
    m = cookie_map(cookie)
    for k, v in updates.items():
        if v is None:
            m.pop(k, None)
        elif v:
            m[k] = v
    return "; ".join(f"{k}={v}" for k, v in m.items())


def self_uid(cookie: str) -> str:
    return cookie_get(cookie, "unb")


# ---------------------------------------------------------------- MTop 核心

class MTopError(RuntimeError):
    pass


def _absorb_set_cookies(cookie: str, resp) -> tuple:
    """从响应头合并可续期 cookie。返回 (新cookie, updates)"""
    updates = {}
    raw_values = resp.headers.get_all("Set-Cookie") or []
    blob = "\n, ".join(raw_values)
    for name in RENEWABLE:
        m = re.search(r"(?:^|,)\s*" + re.escape(name) + r"=([^;]*)", blob)
        if m:
            v = (m.group(1) or "").strip()
            updates[name] = None if (not v or v.lower() in ("deleted", "null")) else v
    new_cookie = merge_cookie(cookie, updates)
    return new_cookie, updates


def mtop(cookie: str, api: str, data: dict, version="1.0", spm="a21ybx.home.0.0",
         origin=None, referer=None, value_type=None, extra_headers=None):
    """MTop 调用（令牌过期自动续期重试一次；cookie 刷新自动回写会话文件）。"""
    cur = cookie
    for attempt in range(2):
        token = cookie_get(cur, "_m_h5_tk").split("_")[0]
        t = str(int(time.time() * 1000))
        body = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        sign = hashlib.md5(f"{token}&{t}&{APP_KEY}&{body}".encode()).hexdigest()
        q = {
            "jsv": "2.7.2", "appKey": APP_KEY, "t": t, "sign": sign,
            "v": version, "type": "originaljson", "accountSite": "xianyu",
            "dataType": "json", "timeout": "20000", "api": api,
            "sessionOption": "AutoLoginOnly", "spm_cnt": spm,
        }
        if value_type:
            q["valueType"] = value_type
        org = origin or "https://www.goofish.com"
        headers = {
            "accept": "application/json",
            "content-type": "application/x-www-form-urlencoded",
            "origin": org, "referer": referer or (org + "/"),
            "cookie": cur, "user-agent": UA,
        }
        if extra_headers:
            headers.update(extra_headers)
        url = f"{HOST}/h5/{api}/{version}/?" + "&".join(
            f"{k}={urllib.request.quote(v, safe='')}" for k, v in q.items())
        form = urllib.parse.urlencode({"data": body}).encode("utf-8")
        req = urllib.request.Request(url, data=form,
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                new_cur, updates = _absorb_set_cookies(cur, resp)
        except urllib.error.HTTPError as e:
            raise MTopError(f"HTTP {e.code}: {e.read()[:200]}")
        if new_cur != cur:
            cur = new_cur
            save_session(cur)
        ret = " | ".join(raw.get("ret") or [])
        if not ret or "SUCCESS" in ret:
            return raw
        if attempt == 0 and re.search(r"TOKEN_(?:EXOIRED|EXPIRED|EMPTY)|令牌过期|令牌为空",
                                      ret, re.I) and \
                (updates.get("_m_h5_tk") or updates.get("_m_h5_tk_enc")):
            continue
        raise MTopError(_human_error(ret))
    raise MTopError("令牌续期后仍失败")


def _human_error(ret: str) -> str:
    if re.search(r"SESSION_EXPIRED|ILLEGAL_ACCESS|登录失效|会话过期", ret, re.I):
        return f"闲鱼长期登录已失效，重新扫码采集 Cookie（python fish.py login）：{ret}"
    return ret


# ---------------------------------------------------------------- 写操作限速

def write_throttle(slot_f=SLOT_F, interval=WRITE_INTERVAL_S):
    slot_f.parent.mkdir(parents=True, exist_ok=True)
    last = 0.0
    if slot_f.exists():
        try:
            last = float(json.loads(slot_f.read_text(encoding="utf-8"))["t"])
        except Exception:
            last = 0.0
    wait = last + interval - time.time()
    if wait > 0:
        P(f"  [风控] 写操作限速：等待 {int(wait) + 1}s（≥60s 间隔）")
        time.sleep(wait)
    slot_f.write_text(json.dumps({"t": time.time()}), encoding="utf-8")


# ---------------------------------------------------------------- 图片上传

def _detect_image_type(b: bytes):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    if b[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None, None


def upload_image(cookie: str, path: str, appkey="xy_chat") -> dict:
    data = Path(path).read_bytes()
    if not data or len(data) > 5 * 1024 * 1024:
        raise MTopError("图片须在 5MB 以内")
    ext, mime = _detect_image_type(data)
    if not ext:
        raise MTopError("仅支持 PNG/JPEG/WebP")
    filename = "publish_" + uuid.uuid4().hex[:16] + "." + ext
    boundary = "----PlanB" + uuid.uuid4().hex
    body = (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {mime}\r\n\r\n").encode() + data + \
        f"\r\n--{boundary}--\r\n".encode()
    url = (UPLOAD_ENDPOINT + "?floderId=0&appkey=" + appkey
           + "&_input_charset=utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "accept": "application/json, text/javascript, */*; q=0.01",
        "origin": "https://www.goofish.com", "referer": "https://www.goofish.com/",
        "cookie": cookie, "content-type": f"multipart/form-data; boundary={boundary}",
        "user-agent": UA, "x-requested-with": "XMLHttpRequest",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        new_cookie, _ = _absorb_set_cookies(cookie, resp)
        text = resp.read().decode("utf-8", errors="replace")
    if new_cookie != cookie:
        save_session(new_cookie)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        raise MTopError(f"上传响应异常: {text[:200]}")
    obj = raw.get("object") or raw.get("data") or {}
    url_out = str(obj.get("url") or raw.get("url") or "")
    if url_out.startswith("//"):
        url_out = "https:" + url_out
    pix = str(obj.get("pix") or "0x0").lower().split("x")
    w = int(obj.get("width") or pix[0] or 0)
    h = int(obj.get("height") or (pix[1] if len(pix) > 1 else 0))
    if not url_out or w <= 0 or h <= 0:
        raise MTopError(f"上传失败: {text[:200]}")
    return {"url": url_out, "width": w, "height": h}


# ---------------------------------------------------------------- 类目/地址

LOC_F = ROOT / "store_goods" / "_xianyu_location.json"


def recommend_category(cookie: str, title: str, desc: str, image_infos: list) -> dict:
    """按标题推荐发布类目（返回 catId/catName/channelCatId/leafId/tbCatId）。"""
    raw = mtop(cookie, "mtop.taobao.idle.kgraph.property.recommend", {
        "title": title, "lockCpv": False, "multiSKU": False,
        "publishScene": "mainPublish", "scene": "newPublishChoice",
        "description": desc or title,
        "imageInfos": [
            {"extraInfo": {"isH": "false", "isT": "false", "raw": "false"},
             "isQrCode": False, "url": im["url"], "heightSize": im["height"],
             "widthSize": im["width"], "major": i == 0, "type": 0, "status": "done"}
            for i, im in enumerate(image_infos)],
        "uniqueCode": uuid.uuid4().hex,
    }, version="2.0", spm="a21ybx.publish.0.0")
    cat = (raw.get("data") or {}).get("categoryPredictResult") or {}
    if not str(cat.get("catId") or ""):
        # 2026-12 结构变更：类目移到 cardList[].cardData.valuesList[]
        for card in (raw.get("data") or {}).get("cardList") or []:
            vals = ((card.get("cardData") or {}).get("valuesList")) or []
            if vals and vals[0].get("catId"):
                v = vals[0]
                tp = v.get("transportData") or {}
                cat = {"catId": v.get("catId"), "catName": v.get("catName"),
                       "channelCatId": tp.get("channelCateId") or v.get("channelCat1Id") or "",
                       "leafId": v.get("leafId") or "", "tbCatId": v.get("tbCatId") or tp.get("tbCatId") or ""}
                break
    if not str(cat.get("catId") or ""):
        raise MTopError("闲鱼未能识别商品类目（标题太模糊？）")
    out = {"catId": str(cat.get("catId") or "")}
    for k in ("catName", "channelCatId", "leafId", "tbCatId"):
        if cat.get(k):
            out[k] = str(cat[k])
    return out


def default_location(cookie: str) -> dict:
    """默认发货地址（本地缓存，拿一次就够）。"""
    if LOC_F.exists():
        return json.loads(LOC_F.read_text(encoding="utf-8"))
    raw = mtop(cookie, "mtop.taobao.idle.local.poi.get",
               {"longitude": 121.4737, "latitude": 31.2304},
               spm="a21ybx.publish.0.0")
    data = raw.get("data") or {}
    common = data.get("commonAddresses") if isinstance(
        data.get("commonAddresses"), list) else []
    sel = data.get("selectedPoi") or (common[0] if common else {}) or {}
    if not sel:
        return {}
    loc = {
        "area": str(sel.get("area") or ""), "city": str(sel.get("city") or ""),
        "divisionId": str(sel.get("divisionId") or ""),
        "gps": f"{sel.get('latitude', '')},{sel.get('longitude', '')}",
        "poiId": str(sel.get("poiId") or ""),
        "poiName": str(sel.get("poi") or sel.get("poiName") or ""),
        "prov": str(sel.get("prov") or ""),
    }
    LOC_F.parent.mkdir(parents=True, exist_ok=True)
    LOC_F.write_text(json.dumps(loc, ensure_ascii=False, indent=2), encoding="utf-8")
    return loc


# ---------------------------------------------------------------- 发布

def build_listing_payload(title, desc, price_cents, image_infos, quantity=1,
                          orig_price_cents=None, cat_id="", cat_name="",
                          free_shipping=True):
    post_fee = ({"onlyTakeSelf": False, "canFreeShipping": True, "supportFreight": True}
                if free_shipping else
                {"onlyTakeSelf": False, "canFreeShipping": False, "supportFreight": True,
                 "templateId": "-100"})   # -100 = 不邮寄（虚拟品常用）
    price_dto = {"priceInCent": str(price_cents)}
    if orig_price_cents:
        price_dto["origPriceInCent"] = str(orig_price_cents)
    return {
        "freebies": False,
        "itemTypeStr": "b",
        "quantity": str(quantity),
        "simpleItem": "true",
        "imageInfoDOList": [
            {"extraInfo": {"isH": "false", "isT": "false", "raw": "false"},
             "isQrCode": False, "url": im["url"], "heightSize": im["height"],
             "widthSize": im["width"], "major": i == 0, "type": 0, "status": "done"}
            for i, im in enumerate(image_infos)],
        "itemTextDTO": {"desc": desc, "title": title, "titleDescSeparate": True},
        "itemLabelExtList": [],
        "itemPriceDTO": price_dto,
        "userRightsProtocols": [{"enable": False, "serviceCode": "SKILL_PLAY_NO_MIND"}],
        "itemPostFeeDTO": post_fee,
        "itemAddrDTO": {},
        "defaultPrice": False,
        "itemCatDTO": {"catId": str(cat_id or ""), "catName": str(cat_name or "")},
        "uniqueCode": uuid.uuid4().hex,
        "sourceId": "pcMainPublish",
        "bizcode": "pcMainPublish",
        "publishScene": "pcMainPublish",
    }


def publish_item(cookie: str, title, desc, price_cents, image_paths,
                 quantity=1, orig_price_cents=None, cat_id="", cat_name="",
                 no_shipping=True):
    write_throttle()
    infos = []
    for p in image_paths:
        infos.append(upload_image(cookie, p))
        cookie = load_session()   # 上传可能刷新 cookie
    # 类目：未指定则按标题自动推荐；地址：默认地址缓存
    if not cat_id:
        cat = recommend_category(cookie, title, desc, infos)
        cat_id = cat["catId"]
        cat_name = cat.get("catName", "")
    else:
        cat = {"catId": cat_id, "catName": cat_name}
    payload = build_listing_payload(title, desc, price_cents, infos, quantity,
                                    orig_price_cents, cat_id, cat_name,
                                    not no_shipping)
    payload["itemCatDTO"] = cat
    payload["itemAddrDTO"] = default_location(cookie)
    raw = mtop(cookie, "mtop.idle.pc.idleitem.publish", payload,
               spm="a21ybx.publish.0.0")
    item_id = str((raw.get("data") or {}).get("itemId") or "")
    if not item_id:
        raise MTopError(f"发布响应缺 itemId: {json.dumps(raw, ensure_ascii=False)[:300]}")
    return item_id


# ---------------------------------------------------------------- 订单

def sold_orders(cookie: str, page=1, rows=50) -> dict:
    # 实测（2026-12-09）：goofish 默认 origin 即可查自家待发货订单；
    # seller.goofish.com origin + idle_site_biz_code 头反而 PERMISSION_EXCEPTION
    raw = mtop(cookie, "mtop.taobao.idle.trade.merchant.sold.get",
               {"pageNumber": page, "rowsPerPage": rows, "orderIds": "",
                "queryCode": "NOT_SHIP", "orderSearchParam": "{}"},
               spm="a21ybx.order.0.0")
    module = (raw.get("data") or {}).get("module") or {}
    if isinstance(module, str):
        module = json.loads(module)
    out = []
    for it in module.get("items") or []:
        common = it.get("commonData") or {}
        buyer = (it.get("buyerInfoVO") or {})
        item = (it.get("itemVO") or {})
        price = (it.get("priceVO") or {})
        sku = it.get("skuVO") or {}
        out.append({
            "orderId": str(common.get("orderId") or ""),
            "itemId": str(common.get("itemId") or ""),
            "title": str(item.get("title") or item.get("itemTitle") or ""),
            "buyerId": str(buyer.get("buyerId") or ""),
            "buyerNick": str(buyer.get("userNick") or ""),
            "quantity": max(1, int(price.get("buyNum") or 1)),
            "priceText": str(price.get("displayFee") or price.get("totalFee")
                             or price.get("price") or ""),
            "status": str(common.get("orderStatus") or ""),
            "inRefund": bool(common.get("inRefund")),
        })
    return {"orders": out, "nextPage": bool(module.get("nextPage"))}


def _order_price(price: dict) -> float:
    # 平台价格字段单位不稳定，不做换算：记账金额以自家商品上架价为准（见 goods.py orders）
    return 0.0


def consign(cookie: str, order_id: str) -> dict:
    """确认虚拟发货（幂等：已发货视为成功）。"""
    write_throttle()
    try:
        mtop(cookie, "mtop.taobao.idle.logistic.consign.dummy",
             {"orderId": order_id, "tradeText": "", "picList": [],
              "newUnconsign": True},
             spm="a21ybx.order-detail.0.0")
        return {"ok": True, "already": False}
    except MTopError as e:
        if re.search(r"ORDER_ALREADY_DELIVERY|已发货成功|已经发货", str(e), re.I):
            return {"ok": True, "already": True}
        raise


# ---------------------------------------------------------------- IM 发文本

def _ws_request(ws, lwp, body=None, headers=None, mid=[0], timeout=12):
    mid[0] += 1
    env = {"lwp": lwp, "headers": dict(headers or {}, mid=mid[0])}
    if body is not None:
        env["body"] = body
    ws.send(json.dumps(env))
    deadline = time.time() + timeout
    while time.time() < deadline:
        ws.settimeout(max(1, deadline - time.time()))
        frame = ws.recv()
        if not isinstance(frame, str):
            continue
        try:
            msg = json.loads(frame)
        except json.JSONDecodeError:
            continue   # ping 等协议帧
        if msg.get("lwp") == "/s/sync":
            ws.send(json.dumps({"code": 200, "headers": msg.get("headers") or {}}))
            continue
        if str((msg.get("headers") or {}).get("mid") or "") == str(mid[0]):
            code = msg.get("code")
            if code is None or code == 200:
                return msg
            raise MTopError(f"IM {lwp} 失败: {code} {json.dumps(msg.get('body') or {}, ensure_ascii=False)[:200]}")
    raise MTopError(f"IM 请求超时: {lwp}")


def _b64_utf8(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode()


def im_send_text(cookie: str, buyer_id: str, item_id: str, order_id: str, text: str,
                 chunk_tag: str = "", msg_uuid: str = ""):
    """给买家发发货文本（uuid 幂等：重试不会重复发出内容）。"""
    me = self_uid(cookie)
    if not me:
        raise MTopError("cookie 缺少 unb（闲鱼账号字段）")
    if not buyer_id:
        raise MTopError("订单缺少买家账号，无法发送发货内容")
    device_id = str(uuid.uuid4()) + "-" + str(int(time.time() * 1000))
    tok = mtop(cookie, "mtop.taobao.idlemessage.pc.login.token",
               {"appKey": IM_APP_KEY, "deviceId": device_id},
               spm="a21ybx.im.0.0")
    access_token = str((tok.get("data") or {}).get("accessToken") or "")
    if not access_token:
        raise MTopError("IM 登录令牌为空")

    import websocket as wslib
    ws = wslib.create_connection(
        IM_WS_URL, header={
            "Origin": "https://www.goofish.com",
            "User-Agent": IM_UA,
        }, timeout=13)
    try:
        _ws_request(ws, "/reg", None, {
            "cache-header": "app-key token ua wv", "app-key": IM_APP_KEY,
            "token": access_token, "ua": IM_UA, "dt": "j",
            "wv": "im:3,au:3,sy:6", "sync": "0,0;0;0;", "did": device_id,
        })
        first, second = sorted([me, buyer_id], key=int)
        conv = _ws_request(ws, "/r/SingleChatConversation/create", [{
            "pairFirst": first + "@goofish", "pairSecond": second + "@goofish",
            "bizType": "1",
            "extension": {"itemId": item_id, "orderId": order_id, "source": "order"},
            "ctx": {"appVersion": "1.0", "platform": "web"},
        }])
        body = conv.get("body") or {}
        detail = (body.get("singleChatConversation")
                  or ((body.get("singleChatUserConversation") or {})
                      .get("singleChatConversation")) or {})
        cid = str(detail.get("cid") or "")
        if not cid:
            raise MTopError("IM 未返回会话编号")
        receivers = [str(detail.get("pairFirst") or first + "@goofish"),
                     str(detail.get("pairSecond") or second + "@goofish")]
        msg_uuid = msg_uuid or str(uuid.uuid5(
            uuid.NAMESPACE_URL, "planb-delivery-" + order_id + "-" + chunk_tag))
        inner = json.dumps({"contentType": 1, "text": {"text": text}},
                           ensure_ascii=False)
        _ws_request(ws, "/r/MessageSend/sendByReceiverScope", [{
            "message": {
                "uuid": msg_uuid, "cid": cid, "conversationType": 1,
                "content": {"contentType": 101,
                            "custom": {"type": 1, "data": _b64_utf8(inner)}},
                "redPointPolicy": 0, "extension": {"extJson": "{}"},
                "ctx": {"appVersion": "1.0", "platform": "web"},
                "mtags": {}, "msgReadStatusSetting": 1,
            },
            "receivers": {"actualReceivers": receivers},
        }])
        return {"ok": True, "uuid": msg_uuid}
    finally:
        try:
            ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------- IM 监听（自动回复用）

def _iter_msg_objects(obj):
    """递归找出帧里带 content.custom 的消息对象（对协议结构变化宽容）。"""
    if isinstance(obj, dict):
        c = obj.get("content")
        if isinstance(c, dict) and isinstance(c.get("custom"), dict):
            yield obj
        for v in obj.values():
            yield from _iter_msg_objects(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iter_msg_objects(v)


def parse_sync_messages(frame_body, me_uid: str) -> list:
    """从 /s/sync 帧里解出买家发来的文本消息。"""
    out = []
    me = str(me_uid or "")
    for m in _iter_msg_objects(frame_body):
        try:
            sender = str(m.get("senderId") or m.get("from") or "")
            if not sender or (me and (sender == me or sender.startswith(me + "@"))):
                continue          # 自己发的（或系统回显）不处理
            custom = (m.get("content") or {}).get("custom") or {}
            data = custom.get("data")
            if not data:
                continue
            try:
                inner = json.loads(base64.b64decode(data).decode("utf-8"))
            except Exception:
                continue
            text = str(((inner.get("text") or {}).get("text")) or "")
            if not text:
                continue
            ext = m.get("extension") or {}
            out.append({"sender": sender.replace("@goofish", ""),
                        "text": text[:500],
                        "item_id": str(ext.get("itemId") or ""),
                        "order_id": str(ext.get("orderId") or ""),
                        "cid": str(m.get("cid") or "")})
        except Exception:
            continue
    return out


def im_connect(cookie: str):
    """建一条已注册的 IM 长连接（供监听/发送复用），返回 (ws, device_id)。"""
    me = self_uid(cookie)
    if not me:
        raise MTopError("cookie 缺少 unb（闲鱼账号字段）")
    device_id = str(uuid.uuid4()) + "-" + str(int(time.time() * 1000))
    tok = mtop(cookie, "mtop.taobao.idlemessage.pc.login.token",
               {"appKey": IM_APP_KEY, "deviceId": device_id},
               spm="a21ybx.im.0.0")
    access_token = str((tok.get("data") or {}).get("accessToken") or "")
    if not access_token:
        raise MTopError("IM 登录令牌为空")
    import websocket as wslib
    ws = wslib.create_connection(
        IM_WS_URL, header={"Origin": "https://www.goofish.com", "User-Agent": IM_UA},
        timeout=13)
    try:
        _ws_request(ws, "/reg", None, {
            "cache-header": "app-key token ua wv", "app-key": IM_APP_KEY,
            "token": access_token, "ua": IM_UA, "dt": "j",
            "wv": "im:3,au:3,sy:6", "sync": "0,0;0;0;", "did": device_id,
        })
        # 拿同步状态并 ack 差异，避免连上瞬间被历史消息淹没
        st = _ws_request(ws, "/r/SyncStatus/getState", [{"topic": "sync"}])
        body = st.get("body")
        if isinstance(body, dict) and body:
            try:
                _ws_request(ws, "/r/SyncStatus/ackDiff", [body])
            except MTopError:
                pass
    except Exception:
        try:
            ws.close()
        except Exception:
            pass
        raise
    return ws, device_id, me


def im_listen(cookie: str, on_message, idle_reconnect_s: int = 10):
    """常驻监听买家消息：on_message(sender, text, item_id, order_id, cid)。
    连接断开/出错自动重连（退避 idle_reconnect_s 秒），永不正常返回。"""
    while True:
        try:
            ws, _did, me = im_connect(cookie)
            P("[IM] 监听已连接")
            while True:
                ws.settimeout(None)
                frame = ws.recv()
                if not isinstance(frame, str):
                    continue        # ping 等二进制协议帧
                try:
                    msg = json.loads(frame)
                except json.JSONDecodeError:
                    continue
                if msg.get("lwp") != "/s/sync":
                    continue
                # 必须先应答，否则服务端不再推送
                try:
                    ws.send(json.dumps({"code": 200, "headers": msg.get("headers") or {}}))
                except Exception:
                    break
                for m in parse_sync_messages(msg.get("body"), me):
                    try:
                        on_message(m["sender"], m["text"], m["item_id"], m["order_id"], m["cid"])
                    except Exception as e:
                        P(f"[IM] 回调出错: {e}")
        except KeyboardInterrupt:
            P("\n[IM] 监听已停止")
            return
        except Exception as e:
            P(f"[IM] 连接断开（{e}），{idle_reconnect_s}s 后重连")
        time.sleep(idle_reconnect_s)


# ---------------------------------------------------------------- 登录（Playwright 扫码）

def login(profile_dir=None, wait_sec=300, port=9333):
    """弹系统 Chrome（CDP 模式，同小红书发布器套路）开 goofish.com，
    轮询登录态，扫码后自动保存 Cookie。"""
    import subprocess
    pdir = Path(profile_dir or (ROOT / "store_goods" / "_xianyu_profile"))
    pdir.mkdir(parents=True, exist_ok=True)
    chrome = None
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(c).exists():
            chrome = c
            break
    if not chrome:
        raise SystemExit("[错误] 找不到 Chrome/Edge，请安装或手动指定路径")
    P("[登录] 启动浏览器打开 goofish.com ...")
    proc = subprocess.Popen([chrome, f"--remote-debugging-port={port}",
                             "--user-data-dir=" + str(pdir),
                             "--window-size=1380,940",
                             "https://www.goofish.com/"])
    ok, cookie = False, ""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = None
            for _ in range(20):   # 等 CDP 端口就绪
                time.sleep(1)
                try:
                    browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                    break
                except Exception:
                    continue
            if browser is None:
                raise SystemExit("[错误] CDP 连不上浏览器（端口 9333）")
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            P(f"[登录] 请在弹出的浏览器里登录闲鱼（扫码/账密均可），检测到登录后自动保存（{wait_sec}s 窗口）...")
            deadline = time.time() + wait_sec
            while time.time() < deadline:
                cookies = ctx.cookies(["https://www.goofish.com",
                                       "https://h5api.m.goofish.com",
                                       "https://seller.goofish.com"])
                m = {}
                for c in cookies:
                    m[c["name"]] = c["value"]
                if m.get("unb") and m.get("cookie2"):
                    ok = True
                    cookie = "; ".join(f"{k}={v}" for k, v in m.items())
                    break
                time.sleep(3)
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
    if ok:
        save_session(cookie)
        P("[登录] 检测到登录态，会话已保存: " + str(SESSION_F))
    else:
        P("[登录] 超时未检测到登录态（缺 unb/cookie2），未保存。重新运行再扫")
    return ok


def whoami():
    cookie = load_session()
    r = sold_orders(cookie, page=1, rows=5)
    P("卖家接口状态: SUCCESS（签名/令牌/登录态全部有效）")
    P("账号 unb: " + self_uid(cookie))
    P("待发货订单: " + str(len(r["orders"])) + " 笔")


def refresh(wait_sec=60, port=9334):
    """已登录后补采 Cookie：开浏览器访问卖家中心，生成 seller 域 Cookie。
    用持久 profile，无需重新扫码。"""
    import subprocess
    pdir = ROOT / "store_goods" / "_xianyu_profile"
    if not pdir.exists():
        raise SystemExit("[错误] 无登录 profile，先 python fish.py login")
    chrome = None
    for c in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(c).exists():
            chrome = c
            break
    proc = subprocess.Popen([chrome, f"--remote-debugging-port={port}",
                             "--user-data-dir=" + str(pdir),
                             "--window-size=1380,940",
                             "https://seller.goofish.com/?site=COMMONPRO"])
    ok, cookie = False, ""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = None
            for _ in range(20):
                time.sleep(1)
                try:
                    browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                    break
                except Exception:
                    continue
            if browser is None:
                raise SystemExit("[错误] CDP 连不上浏览器")
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            P("[刷新] 正在生成卖家域 Cookie（窗口会打开卖家中心，几秒即可）...")
            deadline = time.time() + wait_sec
            while time.time() < deadline:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                if "seller.goofish.com" in (page.url or ""):
                    cookies = ctx.cookies(["https://www.goofish.com",
                                           "https://h5api.m.goofish.com",
                                           "https://seller.goofish.com"])
                    m = {}
                    for c in cookies:
                        m[c["name"]] = c["value"]
                    if m.get("unb") and m.get("cookie2") and m.get("sgcookie"):
                        ok = True
                        cookie = "; ".join(f"{k}={v}" for k, v in m.items())
                        break
                time.sleep(3)
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
    if ok:
        save_session(cookie)
        P("[刷新] 卖家 Cookie 已补采保存 ✓")
    else:
        P("[刷新] 未采齐（缺 sgcookie 等），可能需要在窗口里确认卖家协议")
    return ok


# ---------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description="闲鱼协议客户端")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="弹浏览器扫码登录，保存 Cookie")
    sub.add_parser("refresh", help="补采卖家域 Cookie（已登录后用，免扫码）")
    sub.add_parser("whoami", help="测会话有效性")
    s = sub.add_parser("orders", help="列待发货订单")
    s.add_argument("--pages", type=int, default=2)
    s = sub.add_parser("send", help="IM 给买家发文本")
    s.add_argument("--buyer", required=True, help="买家 buyerId")
    s.add_argument("--item", default="", help="商品 itemId")
    s.add_argument("--order", default="", help="订单号")
    s.add_argument("--text", required=True)
    s = sub.add_parser("consign", help="确认虚拟发货")
    s.add_argument("--order", required=True)
    args = ap.parse_args()

    if args.cmd == "login":
        login()
    elif args.cmd == "refresh":
        refresh()
    elif args.cmd == "whoami":
        whoami()
    elif args.cmd == "orders":
        cookie = load_session()
        seen = set()
        for p in range(1, max(1, args.pages) + 1):
            r = sold_orders(cookie, page=p)
            for o in r["orders"]:
                if o["orderId"] in seen:
                    continue
                seen.add(o["orderId"])
                P(f"{o['orderId']}  {o['title'][:24]:<26} 买:{o['buyerNick']}"
                  f"({o['buyerId']})  {o['quantity']}件  {o['price']}元")
            if not r["nextPage"]:
                break
        if not seen:
            P("暂无待发货订单")
    elif args.cmd == "send":
        im_send_text(load_session(), args.buyer, args.item, args.order, args.text)
        P("已发送")
    elif args.cmd == "consign":
        r = consign(load_session(), args.order)
        P("已确认发货" + ("（原本已发）" if r["already"] else ""))


if __name__ == "__main__":
    main()
