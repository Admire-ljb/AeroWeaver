# -*- coding: utf-8 -*-
"""pytest 全局配置：在任何测试模块导入 brain.commander 之前生效。

取证日志降噪（2026-12-09）：_log_raw_reply 会把 LLM 原始输出写进 logs/<日期>.log，
单测的 FakeClient 输出走同一入口——不关掉，每天日志里混入一批
"Search three separate sectors" 之类的测试噪声，污染真实任务的取证记录。
"""
import os

os.environ["AEROWEAVER_LOG_LLM_RAW"] = "0"
# LLM IO 取证（2026-12-14）：单测不写 logs/llm_io_*.txt。
os.environ["AEROWEAVER_LOG_LLM_IO"] = "0"
