"""AeroWeaver 后端启动器（对齐旧版 server.py L6546-6547 的 AEROWEAVER_HOST/PORT 语义）。

用法：python backend/run_server.py
环境变量：AEROWEAVER_HOST（默认 127.0.0.1）、AEROWEAVER_PORT（默认 5001）。

为什么不直接用 `python -m uvicorn app.main:asgi_app --app-dir backend`：
uvicorn CLI 不读 AEROWEAVER_PORT/HOST，而启动链（run_sead_aw.ps1 等）通过
环境变量注入端口；本包装器保证 `python backend/run_server.py` 与旧版
`python backend/server.py` 的端口语义完全一致。
"""

import os

import uvicorn

from app.main import asgi_app

if __name__ == "__main__":
    host = os.getenv("AEROWEAVER_HOST", "127.0.0.1")
    port = int(os.getenv("AEROWEAVER_PORT", "5001"))
    uvicorn.run(asgi_app, host=host, port=port)
