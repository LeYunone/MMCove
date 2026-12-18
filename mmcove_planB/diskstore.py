#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · OSS 外链存储层（单文件 / 纯标准库）

产物（视频/漫画格/卡面）生成后自动传阿里云 OSS，外链登记到工程目录 remote.json。
上传失败只提示不阻断（与意境卡同一哲学：本地文件始终是兜底）。

config.json 可选节：
  "storage": {"oss": {"bucket": "leyunone-img",
                      "endpoint": "oss-cn-hangzhou.aliyuncs.com",
                      "access_key_id": "", "access_key_secret": "",
                      "prefix": "planb"}}     # 空节=完全旁路

用法：
  python diskstore.py put <本地文件> [--key 自定义路径]   # 上传并打印外链
  python diskstore.py test                              # 上传探针并验证公开可读
"""
import argparse
import base64
import hashlib
import hmac
import json
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
CONFIG_F = ROOT / "config.json"
CTYPE = {".mp4": "video/mp4", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".gif": "image/gif", ".txt": "text/plain",
         ".md": "text/markdown", ".webp": "image/webp"}


def P(msg=""):
    print(msg, flush=True)


def load_cfg() -> dict:
    if not CONFIG_F.exists():
        return {}
    return ((json.loads(CONFIG_F.read_text(encoding="utf-8")).get("storage") or {})
            .get("oss")) or {}


def _sign_put(secret: str, ctype: str, date: str, resource: str) -> str:
    sts = f"PUT\n\n{ctype}\n{date}\n{resource}"
    return base64.b64encode(
        hmac.new(secret.encode(), sts.encode(), hashlib.sha1).digest()).decode()


def _guess_ct(name: str) -> str:
    return CTYPE.get(Path(name).suffix.lower(), "application/octet-stream")


def upload(local, key: str = "") -> str:
    """PUT 到 OSS。成功返回公开 URL；未配置/失败返回空串（绝不抛错）。"""
    o = load_cfg()
    if not (o.get("access_key_id") and o.get("access_key_secret") and o.get("bucket")):
        return ""
    local = Path(local)
    if not local.exists():
        return ""
    bucket = o["bucket"]
    ep = (o.get("endpoint") or "oss-cn-hangzhou.aliyuncs.com").strip("/")
    prefix = (o.get("prefix") or "planb").strip("/")
    key = (key or f"{prefix}/{local.name}").strip("/")
    if not key.startswith(prefix + "/"):
        key = f"{prefix}/{key}"
    ctype = _guess_ct(local.name)
    date = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())
    resource = f"/{bucket}/{key}"
    sig = _sign_put(o["access_key_secret"], ctype, date, resource)
    req = urllib.request.Request(
        f"https://{bucket}.{ep}/{quote(key)}", data=local.read_bytes(), method="PUT",
        headers={"Date": date, "Content-Type": ctype,
                 "Authorization": "OSS " + o["access_key_id"] + ":" + sig})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            if r.status != 200:
                return ""
    except Exception as e:
        P(f"  [oss] 上传失败 {local.name}: {str(e)[:90]}")
        return ""
    return f"https://{bucket}.{ep}/{quote(key)}"


def save_remote(work_dir, entry: dict):
    """工程目录 remote.json 累加登记（供 UI 出外链按钮）。"""
    f = Path(work_dir) / "remote.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        d.update(entry)
        f.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        return d
    except Exception:
        return {}


def cmd_put(args):
    url = upload(args.file, args.key)
    if url:
        P("  ✓ OSS 外链: " + url)
    else:
        P("  ✗ 未上传（检查 config storage.oss / 网络）")
        sys.exit(1)


def cmd_test(args):
    probe = Path(__file__).parent / "store_monetize"
    probe.mkdir(exist_ok=True)
    f = probe / "_oss_probe.txt"
    f.write_text("planb-oss-probe " + time.strftime("%F %T"), encoding="utf-8")
    url = upload(f)
    if not url:
        P("✗ 上传失败")
        sys.exit(1)
    P("✓ 已上传: " + url)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            body = r.read().decode(errors="replace")
        P(f"✓ 匿名可读（{len(body)}B）：桶是公开读，外链可直接分享")
    except Exception as e:
        P("✗ 匿名读取失败（桶可能是私有读）: " + str(e)[:80])
        P("  → 私有桶也能用：后续外链改发带签名的 GET 链接，或把桶权限设为公共读")


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · OSS 外链存储层")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("put", help="上传文件到 OSS")
    s.add_argument("file")
    s.add_argument("--key", default="")
    s.set_defaults(fn=cmd_put)
    s = sub.add_parser("test", help="上传探针并验证公开可读")
    s.set_defaults(fn=cmd_test)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
