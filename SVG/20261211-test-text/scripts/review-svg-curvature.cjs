const {chromium,expect}=require('/home/jh_marc.kim/Greetings/frontend/node_modules/@playwright/test');
const fs=require('node:fs/promises');
const path=require('node:path');
const dir=process.argv[2];
const BASE='http://127.0.0.1:4173';
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH});
 const page=await browser.newPage({viewport:{width:1600,height:1300},deviceScaleFactor:1});
 page.setDefaultTimeout(60000);const errors=[];page.on('pageerror',e=>errors.push(e.message));
 // Network is local only. All generation endpoints are mocked; no paid request from the browser.
 await page.route('**/*',r=>r.request().url().startsWith(BASE)||r.request().url().startsWith('data:')?r.continue():r.abort());
 const metadata=JSON.parse(await fs.readFile(path.join(dir,'scene-metadata.json'),'utf8'));
 const width=metadata.width,height=metadata.height;
 const font=(await fs.readFile('/home/jh_marc.kim/Greetings/frontend/public/fonts/noto-sans-kr-korean-400.woff2')).toString('base64');
 async function render(file,out,normalize){
  const raw=await fs.readFile(path.join(dir,file),'utf8');
  await page.goto(BASE+'/__svg_review__');await page.setViewportSize({width,height});
  await page.evaluate(async({raw,font,normalize})=>{
   document.head.innerHTML='';document.body.innerHTML='';document.body.style.cssText='margin:0;background:white';
   const style=document.createElement('style');style.textContent=`@font-face{font-family:'CreativeStudio Korean';src:url(data:font/woff2;base64,${font})}body{margin:0}`;document.head.append(style);
   const doc=new DOMParser().parseFromString(raw,'image/svg+xml');
   if(doc.querySelector('parsererror,script,foreignObject'))throw Error('Unexpected SVG content');
   for(const n of doc.querySelectorAll('*'))for(const a of n.attributes)if(/^on/i.test(a.name))throw Error('Event attribute');
   const svg=document.importNode(doc.documentElement,true);document.body.append(svg);
   if(normalize){const ns=[...svg.querySelectorAll('text,tspan')];const families=ns.map(n=>getComputedStyle(n).fontFamily);ns.forEach((n,i)=>{const names=families[i].split(',').map(x=>x.trim()).filter(x=>!['sans-serif','serif','monospace','system-ui'].includes(x));n.setAttribute('font-family',[...names,"'CreativeStudio Korean'",'sans-serif'].join(', '))});}
   await document.fonts.ready;
   await Promise.all([...svg.querySelectorAll('image,feImage')].map(async n=>{const src=n.getAttribute('href')||n.getAttributeNS('http://www.w3.org/1999/xlink','href');if(src?.startsWith('data:')){const im=new Image();im.src=src;await im.decode();}}));
   await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
  },{raw,font,normalize});
  await page.screenshot({path:path.join(dir,out),timeout:60000});
 }
 await page.route('**/api/auth/session',r=>r.fulfill({json:{authenticated:true,configured:true}}));
 await page.route('**/api/generation-status',r=>r.fulfill({json:{observed_at:new Date().toISOString(),items:[]}}));
 await page.route('**/__svg_review__',r=>r.fulfill({contentType:'text/html',body:'<!doctype html><html><head></head><body></body></html>'}));
 await render('model-original.svg','model-original-render.png',false);
 await render('model-original.svg','model-original-fontmatched-render.png',true);
 await render('processed.svg','processed-fontmatched-render.png',true);
 console.log('Raw and processed renders saved');
 await page.setViewportSize({width:1600,height:1300});
 const scene={...metadata,url:'/api/advanced-images/jobs/curvature-test/scene',download_url:'/api/advanced-images/jobs/curvature-test/scene.svg',svg:await fs.readFile(path.join(dir,'processed.svg'),'utf8')};
 let mockedGenerations=0;
 await page.route('**/api/advanced-images/generations',r=>{mockedGenerations++;return r.fulfill({status:202,json:{id:'curvature-test',kind:'image',count:1,image_operation:'select',editor_format:'svg',status:'completed',created_at:new Date().toISOString(),outputs:[],editable_scene:{...scene,svg:undefined}}})});
 await page.route('**/api/advanced-images/jobs/curvature-test/scene',r=>r.fulfill({json:scene}));
 await page.goto(BASE+'/advanced-images/select');
 const region=page.getByRole('region',{name:'탭으로 요소 선택 작업'});
 await region.getByLabel('작업할 이미지 파일').setInputFiles(path.join(dir,'source.png'));
 await region.getByRole('button',{name:'요소 분리',exact:true}).click();
 const stage=region.getByLabel('텍스트 및 객체 편집 영역');
 await expect(stage.locator('.svg-document > svg')).toBeVisible();
 await page.evaluate(()=>document.fonts.ready);
 async function capture(label){
  await stage.scrollIntoViewIfNeeded();
  await page.addStyleTag({content:'.svg-selection{visibility:hidden !important}'});
  await stage.screenshot({path:path.join(dir,label+'-editor.png')});
  await fs.writeFile(path.join(dir,label+'-editor-dom.svg'),await stage.locator('.svg-document > svg').evaluate(n=>new XMLSerializer().serializeToString(n)));
  for(const type of ['SVG','PNG']){
   const waiting=page.waitForEvent('download',{timeout:90000});await region.getByRole('button',{name:type+' 다운로드',exact:true}).click();
   await (await waiting).saveAs(path.join(dir,label+'-download.'+type.toLowerCase()));
  }
 }
 await capture('before');
 const chosen=[];
 for(const [from,to] of [['스파클링','쿨링스파'],['레몬에이드','LEMON']]){
  const candidates=await stage.locator('[data-edit-kind="text"]').evaluateAll((nodes,from)=>nodes.filter(n=>n.querySelector('text')?.textContent?.trim()===from).map(n=>{const r=n.getBoundingClientRect();return{id:n.getAttribute('data-edit-id'),x:r.x,y:r.y,text:n.textContent}}),from);
  candidates.sort((a,b)=>a.x-b.x);if(!candidates.length)throw Error('Missing editable text: '+from);
  const chosenId=candidates[0].id;const index=metadata.elements.findIndex(e=>e.id===chosenId);if(index<0)throw Error('Element ID not found');
  await region.getByLabel('편집 요소 목록').getByRole('button').nth(index).click();
  await expect(region.getByLabel('선택한 텍스트 내용')).toHaveValue(from);
  await region.getByLabel('선택한 텍스트 내용').fill(to);
  chosen.push({from,to,id:chosenId,position:candidates[0],candidateCount:candidates.length});
 }
 await capture('after');
 const final=await stage.locator('text').allTextContents();
 if(!final.includes('쿨링스파')||!final.includes('LEMON'))throw Error('Text edit missing');
 const report={browser:await browser.version(),chosen,finalTexts:final,browserErrors:errors,mockedGenerations,paidBrowserGenerations:0};
 await fs.writeFile(path.join(dir,'browser-review.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report));await browser.close();
})().catch(e=>{console.error(e);process.exit(1)});
