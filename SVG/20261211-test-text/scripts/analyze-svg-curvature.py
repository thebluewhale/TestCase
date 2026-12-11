from pathlib import Path
import json,sys,hashlib,collections,xml.etree.ElementTree as E
root=Path(sys.argv[1]);local=lambda n:n.tag.split('}')[-1]
report={}
for filename in ['model-original.svg','processed.svg','before-download.svg','after-download.svg']:
 p=root/filename
 if not p.exists(): continue
 tree=E.fromstring(p.read_bytes());parents={c:n for n in tree.iter() for c in n};counts=collections.Counter(local(n) for n in tree.iter())
 filters=[];texts=[]
 for n in tree.iter():
  if local(n)=='filter':
   filters.append({'id':n.get('id'),'primitives':[{'tag':local(c),'attributes':{k:v for k,v in c.attrib.items() if not k.endswith('href')}} for c in n]})
  if local(n)=='text':
   chain=[];cur=n
   while cur is not None:
    effects={k:cur.get(k) for k in ('id','filter','mask','clip-path','transform','textLength','lengthAdjust') if cur.get(k)}
    if effects:chain.append(effects)
    cur=parents.get(cur)
   texts.append({'text':''.join(n.itertext()),'attributes':dict(n.attrib),'ancestors':chain})
 report[filename]={'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'tags':dict(counts),'filters':filters,'texts':texts}
 for n in tree.iter():
  for k,v in list(n.attrib.items()):
   if v.startswith('data:'):n.set(k,'[embedded data '+str(len(v))+' chars; sha256='+hashlib.sha256(v.encode()).hexdigest()+']')
  if local(n)=='style' and n.text and 'base64' in n.text:n.text='[Embedded font CSS omitted from structural inspection copy]'
 E.indent(tree);E.ElementTree(tree).write(root/(p.stem+'-structure.xml'),encoding='utf-8',xml_declaration=True)
(root/'svg-analysis.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
for file,item in report.items():print(file,json.dumps({'text_count':len(item['texts']),'filter_count':len(item['filters']),'displacement_count':item['tags'].get('feDisplacementMap',0)},ensure_ascii=False))
