from pathlib import Path
import pytest
from src import runtime_paths

def test_unicode_short_alias_is_not_treated_as_ascii(tmp_path,monkeypatch):
    root=tmp_path/'中文运行目录';safe=tmp_path/'ascii-native'
    monkeypatch.setattr(runtime_paths,'runtime_dir',lambda:root)
    monkeypatch.setattr(runtime_paths,'short_path',lambda path:path)
    monkeypatch.setattr(runtime_paths.os,'name','nt')
    calls=[]
    def fallback(profile):calls.append(profile);return safe
    monkeypatch.setattr(runtime_paths,'_private_ascii_runtime',fallback)
    assert runtime_paths.cache_dir('paddlex')==safe/'cache'/'paddlex'
    assert runtime_paths.temp_dir()==safe/'tmp'
    assert calls==[str(root),str(root)]

def test_ascii_native_paths_keep_explicit_user_runtime(tmp_path,monkeypatch):
    # 测试位置可能含中文用户名，以真实 ASCII 路径字符串验证分流。
    monkeypatch.setattr(runtime_paths,'runtime_dir',lambda:Path('D:/ascii-runtime'))
    monkeypatch.setattr(runtime_paths,'short_path',lambda path:path)
    assert str(runtime_paths.cache_dir('paddlex')).isascii()
    for name in ('../outside','.','..'):
        with pytest.raises(ValueError):runtime_paths.cache_dir(name)
