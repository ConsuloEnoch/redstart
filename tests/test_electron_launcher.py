from pathlib import Path
import subprocess
from gui.electron_launcher import command, main

def test_launcher_prefers_existing_electron_package(tmp_path: Path):
    exe=tmp_path/'web'/'out'/'ShiliaoKB-win32-x64'/'ShiliaoKB.exe';exe.parent.mkdir(parents=True);exe.touch()
    assert command(tmp_path)==([str(exe)],tmp_path/'web')


def test_launcher_prefers_reader_over_historical_checkpoints(tmp_path: Path):
    for output in (
        'out', 'out-r2-models', 'out-r2-task-flow', 'out-r3-actions', 'out-models-v2',
        'out-models-v2-compat', 'out-cloud-models', 'out-model-services-v3',
        'out-model-services-v3-simple', 'out-model-services-global', 'out-model-services-diagnostics',
        'out-model-services-concurrent', 'out-task-recovery', 'out-task-download', 'out-document-import',
        'out-document-import-review', 'out-document-import-compact', 'out-reader-workspace',
    ):
        exe=tmp_path/'web'/output/'ShiliaoKB-win32-x64'/'ShiliaoKB.exe'
        exe.parent.mkdir(parents=True)
        exe.touch()
        assert command(tmp_path) == ([str(exe)], tmp_path / 'web')


def test_redstart_precedes_old_default_and_last_checkpoint(tmp_path: Path):
    web = tmp_path / 'web'
    for output in ('out', 'out-reader-workspace'):
        old = web / output / 'ShiliaoKB-win32-x64' / 'ShiliaoKB.exe'
        old.parent.mkdir(parents=True)
        old.touch()
    current = web / 'out' / 'Redstart-win32-x64' / 'Redstart.exe'
    current.parent.mkdir(parents=True)
    current.touch()
    assert command(tmp_path) == ([str(current)], web)


def test_dev_skips_redstart_and_checkpoints(tmp_path: Path, monkeypatch):
    web = tmp_path / 'web'
    for output, name in [('out', 'Redstart'), ('out-reader-workspace', 'ShiliaoKB')]:
        exe = web / output / f'{name}-win32-x64' / f'{name}.exe'
        exe.parent.mkdir(parents=True)
        exe.touch()
    forge = web / 'node_modules' / '@electron-forge' / 'cli' / 'dist' / 'electron-forge.js'
    forge.parent.mkdir(parents=True)
    forge.touch()
    (web / 'node_modules' / 'electron').mkdir()
    monkeypatch.setattr('gui.electron_launcher.shutil.which', lambda name: 'node.exe')
    assert command(tmp_path, dev=True) == (['node.exe', str(forge), 'start'], web)


def test_source_launcher_forwards_only_explicit_library_and_demo(monkeypatch):
    captured={}
    monkeypatch.setattr('gui.electron_launcher.command',lambda *_a,**_k: (['electron-test'],Path.cwd()))
    monkeypatch.setattr(subprocess,'Popen',lambda args,**kwargs: captured.update(args=args,kwargs=kwargs))
    assert main(['--library','资料库','--demo'])==0
    assert captured['args'][1:] == ['--library',str(Path('资料库').resolve()),'--demo']
    assert 'ELECTRON_RUN_AS_NODE' not in captured['kwargs']['env']
