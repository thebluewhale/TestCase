import asyncio,json,shutil,time,traceback
from pathlib import Path
from datetime import datetime,timezone
from google.genai import types
from app.provider import VertexProvider
from app.config import Settings
from app.storage import Store
from app.editable_svg import prepare_svg

async def main():
 out=Path('/tmp/svg-curvature-capture');out.mkdir(exist_ok=False)
 settings=Settings();store=Store(settings.data_dir);provider=VertexProvider(settings,store)
 job=json.loads((store.root/'jobs/1347403e-4234-4820-ba8f-e65d7cc0e003.json').read_text())
 shutil.copyfile(store.root/job['references'][0]['path'],out/'source.png')
 (out/'prompt.txt').write_text(job['prompt'])
 (out/'edits.json').write_text(json.dumps({'bottle':'leftmost','replacements':[{'from':'스파클링','to':'쿨링스파'},{'from':'레몬에이드','to':'LEMON'}]},ensure_ascii=False,indent=2))
 baseline=out/'previous-job';baseline.mkdir()
 shutil.copyfile(store.root/'editable-images'/job['id']/'scene.svg',baseline/'processed.svg')
 shutil.copyfile(store.root/'outputs/image'/job['outputs'][0]['filename'],baseline/'model-preview.png')
 (baseline/'scene-metadata.json').write_text(json.dumps(job['editable_scene'],ensure_ascii=False,indent=2))
 config=types.GenerateContentConfig(response_modalities=['TEXT','IMAGE'],max_output_tokens=65536,thinking_config=types.ThinkingConfig(thinking_level='HIGH',include_thoughts=False),image_config=types.ImageConfig(image_size='2K'),http_options=types.HttpOptions(timeout=600_000,extra_body={'generationConfig':{'imageConfig':{'task':'SVG_LAYERING'}}}))
 request={'source_job':job['id'],'model':'gemini-nano-banana-3','location':'global','config':config.model_dump(mode='json',exclude_none=True),'prompt':job['prompt'],'started_at':datetime.now(timezone.utc).isoformat(),'generation_calls':1,'retry_attempts':1}
 (out/'request.json').write_text(json.dumps(request,ensure_ascii=False,indent=2))
 start=time.monotonic();print('One generation request started',flush=True)
 try:
  response=await provider.client('global').models.generate_content(model='gemini-nano-banana-3',contents=provider.image_contents(job),config=config)
  meta={'elapsed_seconds':round(time.monotonic()-start,3),'response_id':response.response_id,'model_version':response.model_version,'usage':response.usage_metadata.model_dump(mode='json') if response.usage_metadata else None,'candidates':[]}
  for ci,c in enumerate(response.candidates or []):
   cm={'finish_reason':str(c.finish_reason),'parts':[]};meta['candidates'].append(cm)
   for pi,p in enumerate((c.content.parts if c.content else []) or []):
    if p.thought:continue
    if p.inline_data:
     mime=p.inline_data.mime_type;ext={'image/svg+xml':'svg','image/png':'png'}.get(mime,'bin')
     name=f'model-c{ci}-p{pi}.{ext}';(out/name).write_bytes(p.inline_data.data);cm['parts'].append({'file':name,'mime':mime,'bytes':len(p.inline_data.data)})
     if ci==0 and mime=='image/svg+xml':shutil.copyfile(out/name,out/'model-original.svg')
     if ci==0 and mime=='image/png':shutil.copyfile(out/name,out/'model-preview.png')
    elif p.text:
     name=f'model-c{ci}-p{pi}.txt';(out/name).write_text(p.text);cm['parts'].append({'file':name})
  (out/'response-metadata.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2));print('Raw response saved',flush=True)
  if (out/'model-original.svg').exists():
   try:
    safe,metadata=prepare_svg((out/'model-original.svg').read_bytes());(out/'processed.svg').write_bytes(safe)
    (out/'scene-metadata.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2));print('Service processing completed',flush=True)
   except Exception as e:
    (out/'processing-error.txt').write_text(str(e));print('Service processing failed: '+str(e),flush=True)
 except Exception:
  (out/'generation-error.txt').write_text(traceback.format_exc());raise
 finally:
  print('Capture directory: '+str(out),flush=True)
asyncio.run(main())
