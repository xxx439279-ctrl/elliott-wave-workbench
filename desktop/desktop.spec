from pathlib import Path
import json
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, collect_dynamic_libs

base=Path(SPECPATH)
datas=[(str(base/"assets"),"assets"),(str(base/"ui"),"ui")]
datas+=collect_data_files("py_mini_racer")+collect_dynamic_libs("py_mini_racer")
datas+=collect_data_files("akshare")+collect_data_files("webview")+collect_data_files("tzdata")
hidden=collect_submodules("akshare")+collect_submodules("baostock")+collect_submodules("pytdx")
hidden+=["webview.platforms.edgechromium","webview.platforms.winforms","yfinance"]
frozen=json.loads((base/"assets/freeze.json").read_text(encoding="utf-8"))
hidden += [f"elliott_wave.engine.{Path(name).stem}" for name in frozen["engine_modules"]]
analysis=Analysis([str(base/"desktop.py")],pathex=[str(base)],datas=datas,hiddenimports=hidden,
                  excludes=["matplotlib","IPython","tkinter","pytest","PyQt5","PySide6","quantstats","playwright"])
pyz=PYZ(analysis.pure)
exe=EXE(pyz,analysis.scripts,[],exclude_binaries=True,name="WaveWorkbench",console=False,
        version=str(base/"version-resource.txt"),disable_windowed_traceback=False)
delivery=COLLECT(exe,analysis.binaries,analysis.datas,strip=False,upx=False,name="WaveWorkbench")
