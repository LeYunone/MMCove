#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PlanB · 闲鱼铺货矩阵（单文件 / 纯标准库 / 复用 goods.py 底座）

原理（卓阳手册模型的数据化落地）：同一份货按不同搜索关键词角度
起 N 个标题变体 → 同账号多链接铺货 → 覆盖不同搜索入口。
合规边界：单账号多链接（允许），不做多号矩阵；标题不用违规极限词。

用法：
  python variants.py gen G0003 --n 5              # 生成 5 个关键词变体
  python variants.py ls G0003                     # 查看变体表
  python variants.py publish G0003 --idx 2         # 上架第 2 个变体（走 fish）
  python variants.py publish G0003 --all           # 逐个上架全部变体（60s 间隔防风控）

发货共用：变体链接的订单仍走 goods.py orders 轮询自动发货
（itemId → gid 映射对多链接同样生效，发货内容一份即可）。
"""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import goods                                    # 复用底座：目录约定/LLM/卡片/台账


def P(msg=""):
    print(msg, flush=True)


# ---------------------------------------------------------------- 变体表

def variants_path(gid: str) -> Path:
    return goods.goods_dir(gid) / "variants.json"


def load_variants(gid: str) -> dict:
    f = variants_path(gid)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save_variants(gid: str, v: dict):
    goods.goods_dir(gid).mkdir(parents=True, exist_ok=True)
    variants_path(gid).write_text(json.dumps(v, ensure_ascii=False, indent=2),
                                 encoding="utf-8")


# ---------------------------------------------------------------- 命令

def _base_info(gid: str) -> dict:
    meta = goods.load_meta(gid)
    pkg_f = goods.goods_dir(gid) / "package" / "product.json"
    pkg = json.loads(pkg_f.read_text(encoding="utf-8")) if pkg_f.exists() else {}
    xy = pkg.get("xianyu") or {}
    price = ((meta.get("listing_plan") or {}).get("xianyu") or {}).get("price") \
        or (pkg.get("pricing") or [{}])[0].get("price", 1.0)
    return {"meta": meta, "title": xy.get("title") or meta.get("topic", ""),
            "desc": xy.get("desc", ""), "price": price,
            "state": meta.get("state", "")}


def cmd_gen(args, cfg):
    info = _base_info(args.gid)
    if info["state"] not in ("reviewed", "listed", "selling"):
        raise SystemExit(f"[{args.gid}] 状态 {info['state']}，先 productize+approve 再铺货")
    llm = goods.LLM(cfg)
    n = args.n
    P(f"[{args.gid}] 生成 {n} 个关键词变体（基标题：{info['title'][:24]}…）")
    prompt = goods.skill("04_variants.md", override="",
                         title=info["title"], desc=info["desc"],
                         topic=info["meta"].get("topic", ""),
                         price=info["price"], n=n)
    for rnd in range(1, 4):
        try:
            data = goods.extract_json(llm.chat(prompt))
            vs = data.get("variants") or []
            if not vs:
                raise ValueError("variants 为空")
            # 清洗：编号/去空
            for i, v in enumerate(vs, 1):
                v["idx"] = i
                v.setdefault("price", info["price"])
                v.setdefault("tags", [])
                v.setdefault("desc", info["desc"])
                v.setdefault("title", info["title"])
            vdata = {"gid": args.gid, "base_title": info["title"],
                     "generated_at": time.strftime("%F %T"), "variants": vs}
            save_variants(args.gid, vdata)
            P(f"  ✓ {len(vs)} 个变体 → {variants_path(args.gid)}")
            for v in vs:
                P(f"   [{v['idx']}] {v.get('angle', '')}｜{v['title'][:32]}")
            return
        except (ValueError, json.JSONDecodeError) as e:
            P(f"  解析失败（第 {rnd} 次）：{e} → 重试")
    raise SystemExit("连续 3 次未产出合法变体表")


def cmd_ls(args, cfg):
    v = load_variants(args.gid)
    if not v:
        P(f"[{args.gid}] 无变体表。先: python variants.py gen {args.gid} --n 5")
        return
    meta = goods.load_meta(args.gid)
    listings = meta.get("listings") or {}
    P(f"== [{args.gid}] {v.get('base_title','')} · {len(v.get('variants', []))} 变体 ==")
    for var in v.get("variants", []):
        key = f"xianyu_v{var['idx']}"
        st = listings.get(key)
        state = f"已上架 {st['url']}" if st else "未上架"
        P(f"  [{var['idx']}] {var.get('angle', ''):<10} {var['title'][:30]:<32} {state}")


def _publish_one(gid: str, var: dict, cfg: dict, qty: int):
    import fish
    info = _base_info(gid)
    meta = info["meta"]
    cover = goods.goods_dir(gid) / "package" / "cover.png"
    if not cover.exists():
        goods.make_cover(cover, var["title"], var.get("desc", "")[:60],
                         f"{var.get('price', info['price']):g}", 0)
    images = [cover] + sorted(goods.goods_dir(gid).glob("package/extra_*.png"))
    cookie = fish.load_session()
    P(f"  上传 {len(images)} 图 → 闲鱼发布（变体{var['idx']} · {var['title'][:24]}）…")
    item_id = fish.publish_item(
        cookie, var["title"], var.get("desc", ""),
        int(round(float(var.get("price", info["price"])) * 100)),
        [str(p) for p in images], quantity=qty,
        cat_id=cfg["goods"].get("xianyu", {}).get("cat_id", ""),
        cat_name=cfg["goods"].get("xianyu", {}).get("cat_name", ""),
        no_shipping=True)
    meta.setdefault("listings", {})[f"xianyu_v{var['idx']}"] = {
        "item_id": item_id, "url": f"https://www.goofish.com/item?id={item_id}",
        "price": var.get("price", info["price"]),
        "listed_at": time.strftime("%F %T"), "account": "默认闲鱼账号",
        "variant_angle": var.get("angle", "")}
    goods.save_meta(gid, meta)
    if meta.get("state") not in ("listed", "selling"):
        goods.set_state(gid, "listed")
    P(f"  ✓ 变体{var['idx']} 已上架: {meta['listings'][f'xianyu_v{var['idx']}']['url']}")
    return item_id


def cmd_publish(args, cfg):
    v = load_variants(args.gid)
    if not v:
        raise SystemExit(f"[{args.gid}] 无变体表，先 gen")
    todo = []
    if args.all:
        meta = goods.load_meta(args.gid)
        listed = {k for k in (meta.get("listings") or {}) if k.startswith("xianyu_v")}
        todo = [x for x in v.get("variants", [])
                if f"xianyu_v{x['idx']}" not in listed]
        skipped = len(v.get("variants", [])) - len(todo)
        if skipped:
            P(f"  [幂等] 跳过已上架变体 {skipped} 个")
        if not todo:
            P("  全部变体均已上架，无事可做")
            return
    else:
        var = next((x for x in v.get("variants", []) if x["idx"] == args.idx), None)
        if not var:
            raise SystemExit(f"变体 {args.idx} 不存在（看 variants.py ls {args.gid}）")
        todo = [var]
    for i, var in enumerate(todo):
        if i:
            P(f"  [防风控] 写操作间隔 60s…")
            time.sleep(60)
        _publish_one(args.gid, var, cfg, args.qty)


def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="PlanB · 闲鱼铺货矩阵")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("gen", help="生成关键词变体表")
    s.add_argument("gid"); s.add_argument("--n", type=int, default=5)
    s.set_defaults(fn=cmd_gen)
    s = sub.add_parser("ls", help="变体与上架状态")
    s.add_argument("gid"); s.set_defaults(fn=cmd_ls)
    s = sub.add_parser("publish", help="上架变体（fish 协议，60s 防风控）")
    s.add_argument("gid")
    s.add_argument("--idx", type=int, default=1, help="变体编号")
    s.add_argument("--all", action="store_true", help="逐个上架全部（60s 间隔）")
    s.add_argument("--qty", type=int, default=1)
    s.set_defaults(fn=cmd_publish)
    args = ap.parse_args()
    cfg = goods.load_config()
    args.fn(args, cfg)


if __name__ == "__main__":
    main()
