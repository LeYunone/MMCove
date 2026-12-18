#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SSH 反向隧道：服务器 127.0.0.1:17891 → 本机 Clash 7897。
用途：让服务器上的小红书流量从家宽出口出去（绕机房 IP 风控 300012）。
断线自动重连。先决：本机 Clash/代理在 LOCAL_PORT 监听。"""
import os
import socket
import threading
import time

import paramiko
paramiko.util.log_to_file("paramiko_dbg.log", "DEBUG")

HOST, USER = "106.75.166.14", "ubuntu"
PW = os.environ.get("DEPLOY_PW", "")
REMOTE_PORT, LOCAL_PORT = 17891, 7897


def pump(src, dst):
    try:
        while True:
            data = src.recv(32768)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass
    try:
        dst.shutdown(2)
    except Exception:
        pass


def handle(chan):
    print("[隧道] 新连接进入转发 ...", flush=True)
    try:
        sock = socket.create_connection(("127.0.0.1", LOCAL_PORT), timeout=10)
        print("[隧道] 已连到本机", LOCAL_PORT, flush=True)
    except Exception as e:
        print("[隧道] 本地转发失败:", e, flush=True)
        chan.close()
        return
    t1 = threading.Thread(target=pump, args=(chan, sock), daemon=True)
    t2 = threading.Thread(target=pump, args=(sock, chan), daemon=True)
    t1.start(); t2.start()
    t1.join(); t2.join()
    chan.close(); sock.close()


def _chan_handler(chan, origin=None, dest=None):
    open("chan_tap.log", "a").write("called " + str(time.time()) + chr(10))
    threading.Thread(target=handle, args=(chan,), daemon=True).start()


def main():
    while True:
        try:
            t = paramiko.Transport((HOST, 22))
            t.connect(username=USER, password=PW)
            def _wrapped(chan, origin=None, dest=None):
                print("[wrap] handler 被调用", flush=True)
                try:
                    _chan_handler(chan, origin, dest)
                except Exception as ex:
                    print("[wrap] handler 异常:", repr(ex)[:120], flush=True)
            t._tcp_handler = _wrapped  # 内部属性：让 paramiko 接受 forwarded-tcpip 通道
            t.request_port_forward("127.0.0.1", REMOTE_PORT)
            print("[隧道] 建立：服务器 127.0.0.1:%d → 本机 127.0.0.1:%d" % (REMOTE_PORT, LOCAL_PORT), flush=True)
            while t.is_active():
                time.sleep(2)
            print("[隧道] 连接断开，10 秒后重连 ...", flush=True)
        except Exception as e:
            print("[隧道] 错误:", str(e)[:100], "10 秒后重连 ...", flush=True)
        time.sleep(10)

if __name__ == "__main__":
    print("[隧道] 目标:", HOST, "| 本机代理端口:", LOCAL_PORT, flush=True)
    main()
