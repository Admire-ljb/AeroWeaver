"""AeroWeaver 后端启动器（对齐旧版 server.py L6546-6547 的 AEROWEAVER_HOST/PORT 语义）。

用法：python backend/run_server.py
环境变量：AEROWEAVER_HOST（默认 127.0.0.1）、AEROWEAVER_PORT（默认 5001）。

为什么不直接用 `python -m uvicorn app.main:asgi_app --app-dir backend`：
uvicorn CLI 不读 AEROWEAVER_PORT/HOST，而启动链（run_sead_aw.ps1 等）通过
环境变量注入端口；本包装器保证 `python backend/run_server.py` 与旧版
`python backend/server.py` 的端口语义完全一致。
"""

import os
import threading
import time

import uvicorn

from app.main import asgi_app


def _warm_planner():
    """链路启动后台预热 planner 模型（1 token）：指挥官首次"拟制中"不再包含模型冷加载。"""
    time.sleep(8)
    started = time.monotonic()
    try:
        from llm_client import get_client

        get_client(module="planner").chat(
            [{"role": "user", "content": "ok"}], temperature=0.0, max_tokens=1,
        )
        import logging

        logging.getLogger("aeroweaver.warmup").info(
            "planner 预热完成（%.1fs）", time.monotonic() - started
        )
    except Exception:
        pass  # 预热失败静默：模型未就绪时首次真实调用自会加载


if __name__ == "__main__":
    host = os.getenv("AEROWEAVER_HOST", "127.0.0.1")
    port = int(os.getenv("AEROWEAVER_PORT", "5001"))
    threading.Thread(target=_warm_planner, daemon=True).start()
    uvicorn.run(asgi_app, host=host, port=port)
