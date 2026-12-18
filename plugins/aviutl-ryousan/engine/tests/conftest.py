import sys
from pathlib import Path

# 写したテスト（YMM4 版）は tests の中のモジュールを `from mini_env import …` で読む
sys.path.insert(0, str(Path(__file__).resolve().parent))
