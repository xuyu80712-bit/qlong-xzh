import pytest

from src.core.plugin_manager import PluginBase, PluginLoadError, PluginManager, discover_plugins


class _Dummy(PluginBase):
    name = "dummy"
    version = "1.0"

    def __init__(self):
        self.ready = False
        self.closed = False

    def initialize(self):
        self.ready = True

    def shutdown(self):
        self.closed = True

    def get_dependencies(self):
        return ["missing_plugin"]


def test_load_by_module_name_and_unload():
    pm = PluginManager()
    p = pm.load_plugin("src.plugins.momentum_factor")
    assert p.name == "momentum_factor"
    assert isinstance(p, PluginBase)
    assert pm.unload_plugin("momentum_factor") is p
    assert pm.get_plugin("momentum_factor") is None
    with pytest.raises(KeyError):
        pm.unload_plugin("momentum_factor")


def test_load_both_previously_broken_plugins():
    pm = PluginManager()
    assert pm.load_plugin("src.plugins.tdx_local").name == "tdx_local"
    assert pm.load_plugin("src.plugins.momentum_factor").name == "momentum_factor"


def test_discover_all_six_plugins():
    pm = discover_plugins()
    assert sorted(pm.plugins) == [
        "lazy_load_factor", "market_stage_detector", "momentum_factor", "multi_disk_snapshot",
        "notifier", "tdx_local"]


def test_missing_module_raises(tmp_path):
    with pytest.raises(PluginLoadError):
        PluginManager().load_plugin("src.plugins.does_not_exist")
    with pytest.raises(PluginLoadError):
        PluginManager().load_plugin(str(tmp_path / "nope.py"))


def test_load_from_file_path(tmp_path):
    src = tmp_path / "my_plugin.py"
    src.write_text(
        "from src.core.plugin_manager import PluginBase\n"
        "class P(PluginBase):\n"
        "    name = 'p'; version = '1'\n"
        "    def initialize(self): pass\n"
        "    def get_dependencies(self): return []\n",
        encoding="utf-8")
    assert PluginManager().load_plugin(str(src), "P").name == "p"


def test_dependency_check(tmp_path):
    pm = PluginManager()
    p = _Dummy()
    p.initialize()
    pm.plugins["dummy"] = p
    assert pm.check_dependencies("dummy") is False
    pm.plugins["missing_plugin"] = None
    assert pm.check_dependencies("dummy") is True


def test_same_path_imports_give_same_class():
    import src.core.plugin_manager as a
    assert a.PluginBase is PluginBase
