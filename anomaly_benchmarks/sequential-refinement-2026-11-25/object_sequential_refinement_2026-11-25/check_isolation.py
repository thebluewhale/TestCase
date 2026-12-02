import os, shutil, subprocess, tempfile
from pathlib import Path
src=Path('/home/jh_marc.kim/aic-creative-assurance/backend/review_anomaly_v3')
dst=Path(tempfile.mkdtemp(prefix='anomaly-sequential-isolation-'))
for name in ['review_anomaly_v3','config']:
 shutil.copytree(src/name,dst/name,ignore=shutil.ignore_patterns('__pycache__'))
for name in ['pyproject.toml','uv.lock']:
 shutil.copy2(src/name,dst/name)
(dst/'tests').mkdir()
for name in ['test_objects.py','test_seed_tracking.py','test_object_context_refinement.py','test_object_recovery.py','test_object_reacquisition.py','test_object_onset.py','test_object_guard_review.py','test_object_motion.py','test_object_switch.py','test_whole_part.py','test_object_change_onset.py','test_object_exit.py','test_object_duplicates.py']:
 shutil.copy2(src/'tests'/name,dst/'tests'/name)
env=dict(os.environ)
for k in ['PYTHONPATH','VIRTUAL_ENV','UV_PROJECT_ENVIRONMENT']: env.pop(k,None)
env['UV_PROJECT_ENVIRONMENT']=str(dst/'.venv')
print('Isolated directory:',dst,flush=True)
subprocess.run(['uv','sync','--frozen','--extra','tracking','--offline','--cache-dir',str(src/'.cache/uv')],cwd=dst,env=env,check=True)
subprocess.run([str(dst/'.venv/bin/python'),'-m','pytest','-q'],cwd=dst,env=env,check=True)
print('Only v3 code/config/tests; own v3 dependency cache reused; no cloud/LaSOT/sibling services',flush=True)
