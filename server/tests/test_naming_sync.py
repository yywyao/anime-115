"""naming 模块唯一真源守卫。

`collector/naming.py` 与 `server/anime115/service/naming.py` 必须保持同一份实现：
采集器以独立进程运行，用 `import naming` 加载；服务端用 `anime115.service.naming`。
两份文件内容一旦分叉，改名/季集解析就会在两条链路上出现行为漂移，且线上很难发现。

本测试是硬性守卫：只改一处、忘记同步另一处时，CI 直接失败。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COLLECTOR = ROOT / "collector" / "naming.py"
SERVER = ROOT / "server" / "anime115" / "service" / "naming.py"


def test_collector_naming_matches_server_naming():
    assert COLLECTOR.is_file(), f"缺少 {COLLECTOR}"
    assert SERVER.is_file(), f"缺少 {SERVER}"
    assert COLLECTOR.read_bytes() == SERVER.read_bytes(), (
        "collector/naming.py 与 server/anime115/service/naming.py 内容不一致；"
        "命名规则只有一份真源，修改后请同步另一份（cp 覆盖即可）"
    )