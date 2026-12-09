"""cdk/ 配下のモジュール（config、stacks）を import できるようにする。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
