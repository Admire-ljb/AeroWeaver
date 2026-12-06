"""AeroWeaver FastAPI 应用包（自 backend/server.py 一次性迁移而来）。

``WEB_READY`` 由 app.main 在模块加载完成时置 True：skills/online_skill_bootstrap
的 install() 据此判断是否对运行中的应用打补丁（等价旧版"找到 server 模块才
install"的语义；纯 import skills 的场景——例如 pytest——不触发）。
"""

WEB_READY = False
