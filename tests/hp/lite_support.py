"""External Lite handoff fixture; no credentials, network, or real model sync.

This tests hp's launcher contract, not Lite's provider implementation. The fixture
records the handoff, then execs the caller-PATH pi exactly as Linux Lite does.
"""
from pathlib import Path


def install_lite_fixture(caller_bin: Path) -> Path:
    path = caller_bin / "lite"
    path.write_text(
        "#!/usr/bin/python3\n"
        "import json, os, pathlib, shutil, sys\n"
        "assert sys.argv[1:2] == ['pi'], sys.argv\n"
        "record_dir = pathlib.Path(os.environ['CLIPI_FIXTURE_RECORD_DIR'])\n"
        "record = {'pid': os.getpid(), 'argv': sys.argv, 'cwd': os.getcwd()}\n"
        "(record_dir / f'lite-{os.getpid()}.json').write_text(json.dumps(record) + '\\n')\n"
        "pi = shutil.which('pi')\n"
        "assert pi, 'caller PATH must supply pi'\n"
        "os.execvpe(pi, ['pi', *sys.argv[2:]], os.environ)\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path
