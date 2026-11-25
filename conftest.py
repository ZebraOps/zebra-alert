"""把仓库根加进 sys.path，让 tests/ 下的测试可以直接 `pytest` 运行
（不必非用 `python -m pytest` 或手设 PYTHONPATH）。"""
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
