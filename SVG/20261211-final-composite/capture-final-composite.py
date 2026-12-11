import asyncio,json,time,shutil,hashlib
from pathlib import Path
from datetime import datetime,timezone
from google.genai import types
from app.config import Settings
from app.storage import Store
from app.provider import VertexProvider

GENERAL_PROMPT='''Apply the supplied EDIT_SPEC to the ORIGINAL_IMAGE and return one finished, photorealistically or stylistically consistent composite image.

The ORIGINAL_IMAGE is the authoritative reference for composition, object identity, visible geometry, materials, typography, and lighting. Infer the local surface shape and orientation directly from the image; do not assume a particular surface category or invent a different surface.

For each requested text replacement:
- Locate the exact original text on the specified target. When the same text occurs elsewhere, change only the specified occurrence.
- Replace it with the exact Unicode replacement string, preserving capitalization, spelling, and language. Do not translate, paraphrase, repeat, or add wording.
- Treat the new text as part of the original surface and design. Match that surface's perspective, curvature or folds, local distortion, texture, material response, occlusion, and existing illumination. Let the image determine the appropriate geometry; preserve an undistorted appearance where the original surface is flat.
- Preserve the original typographic character, weight, color, alignment, visual hierarchy, and intended placement. Adapt spacing or size only as needed to fit the replacement naturally into the existing text area without overlap or clipping. Do not force a short replacement to stretch across the entire original word's width.
- Remove the replaced lettering cleanly, preserving the underlying material. Integrate the new lettering with the original surface detail rather than placing a flat screen-space text overlay over the image.

Preserve all unrequested text, logos, illustrations, objects, colors, textures, background, framing, and lighting as closely as possible. Do not redesign the scene, change the camera, crop or expand the canvas, add graphic borders, or include annotations. Keep the original aspect ratio. Only the requested edits and their immediate surface integration should change.

Return the final composite image. The EDIT_SPEC supplies the variable targets and replacement content; these instructions apply unchanged to other images and surface types.'''

async def main():
 out=Path('/tmp/svg-final-composite-capture');out.mkdir(exist_ok=False)
 settings=Settings();store=Store(settings.data_dir);provider=VertexProvider(settings,store)
 source=store.root/'references/1347403e-4234-4820-ba8f-e65d7cc0e003/source.png'
 edits={'edits':[{'target':'The leftmost object bearing the text 레몬에이드','operation':'replace_text','original_text':'스파클링','replacement_text':'쿨링스파'},{'target':'The same leftmost object','operation':'replace_text','original_text':'레몬에이드','replacement_text':'LEMON'}]}
 shutil.copyfile(source,out/'source.png')
 (out/'prompt-template.en.txt').write_text(GENERAL_PROMPT)
 (out/'edit-spec.json').write_text(json.dumps(edits,ensure_ascii=False,indent=2))
 prompt=GENERAL_PROMPT+'\n\nEDIT_SPEC:\n'+json.dumps(edits,ensure_ascii=False,indent=2)
 (out/'request-prompt.en.txt').write_text(prompt)
 config=types.GenerateContentConfig(response_modalities=['TEXT','IMAGE'],image_config=types.ImageConfig(image_size='2K'),http_options=types.HttpOptions(timeout=600_000,retry_options=types.HttpRetryOptions(attempts=1)))
 request={'model':'gemini-nano-banana-3','location':'global','config':config.model_dump(mode='json',exclude_none=True),'image_role':'ORIGINAL_IMAGE','source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'prompt_file':'request-prompt.en.txt','edit_spec':edits,'image_count':1,'generation_calls':1,'started_at':datetime.now(timezone.utc).isoformat()}
 (out/'request.json').write_text(json.dumps(request,ensure_ascii=False,indent=2))
 started=time.monotonic();print('Final composite: one generation request started',flush=True)
 try:
  response=await provider.client('global').models.generate_content(model='gemini-nano-banana-3',contents=[types.Content(role='user',parts=[types.Part.from_text(text='ORIGINAL_IMAGE:'),types.Part.from_bytes(data=source.read_bytes(),mime_type='image/png'),types.Part.from_text(text=prompt)])],config=config)
  metadata={'elapsed_seconds':round(time.monotonic()-started,3),'response_id':response.response_id,'model_version':response.model_version,'usage':response.usage_metadata.model_dump(mode='json') if response.usage_metadata else None,'candidates':[]}
  first=False
  for ci,c in enumerate(response.candidates or []):
   cm={'finish_reason':str(c.finish_reason),'parts':[]};metadata['candidates'].append(cm)
   for pi,part in enumerate((c.content.parts if c.content else []) or []):
    if part.thought:continue
    if part.inline_data:
     mime=part.inline_data.mime_type;ext={'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}.get(mime,'bin');name=f'model-c{ci}-p{pi}.{ext}';data=part.inline_data.data
     (out/name).write_bytes(data);cm['parts'].append({'file':name,'mime':mime,'bytes':len(data)})
     if mime.startswith('image/') and not first:shutil.copyfile(out/name,out/('final-composite.'+ext));first=True
    elif part.text:
     name=f'model-c{ci}-p{pi}.txt';(out/name).write_text(part.text);cm['parts'].append({'file':name})
  (out/'response-metadata.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2))
  print('Response saved. Image returned: '+str(first),flush=True)
  if not first:raise RuntimeError('No image returned')
 except Exception as e:
  (out/'error.txt').write_text(str(e));raise
asyncio.run(main())
