from pathlib import Path
import sys,json,inspect,types
sys.path.insert(0,'/home/jh_marc.kim/Greetings/backend')
from app import editable_svg
root=Path('/home/jh_marc.kim/TestCase/SVG/20261211-test-text')
source=inspect.getsource(editable_svg)
old='if not data or len(data) > 64 * 1024 * 1024:'
assert source.count(old)==1
new=source.replace(old,'if not data or len(data) > 128 * 1024 * 1024:')
(root/'test-only-editable_svg.py').write_text(new)
ns={'__name__':'app.curvature_offline_test','__package__':'app'}
exec(compile(new,'test-only-editable_svg.py','exec'),ns)
try:
 safe,metadata=ns['prepare_svg']((root/'model-original.svg').read_bytes())
 (root/'processed.svg').write_bytes(safe)
 (root/'scene-metadata.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2))
 (root/'offline-processing.json').write_text(json.dumps({'production_limit_bytes':64*1024**2,'test_limit_bytes':128*1024**2,'only_change':'input SVG byte limit; other validations unchanged','source_bytes':(root/'model-original.svg').stat().st_size,'processed_bytes':len(safe),'status':'success'},indent=2))
 print(json.dumps({'processed_bytes':len(safe),'texts':metadata['text_count'],'objects':metadata['object_count'],'warnings':metadata.get('warnings')},ensure_ascii=False))
except Exception as e:
 (root/'offline-processing-error.txt').write_text(str(e));raise
