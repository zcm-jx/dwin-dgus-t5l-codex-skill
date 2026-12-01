"""Run the self-contained actual-glyph preview without absolute workspace dependencies."""
from pathlib import Path
import runpy,sys

source=Path(__file__).resolve().parents[1]/'assets/tools/layout-preview-source/tools/dgus-layout-preview'
sys.dont_write_bytecode=True
sys.path.insert(0,str(source))
runpy.run_path(str(source/'dgus_layout_preview.py'),run_name='__main__')
