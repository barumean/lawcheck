"""시험 공용 (check 소유). 법령명 정규화는 여기 하나만 쓴다."""
import importlib.util, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def norm(s):
    """비교용: 가운뎃점·공백·괄호·낫표·구두점 제거"""
    return re.sub(r"[\s　ㆍ·・「」『』()（）\[\]<>,.]", "", str(s))


def script(name):
    """scripts/<name>.py 를 모듈로 읽는다."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    spec.loader.exec_module(m)
    return m
