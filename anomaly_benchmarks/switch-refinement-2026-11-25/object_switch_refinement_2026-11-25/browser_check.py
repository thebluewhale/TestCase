import asyncio, base64, json, subprocess, tempfile, time, urllib.request
from pathlib import Path
from websockets.asyncio.client import connect

async def main():
    profile = tempfile.TemporaryDirectory(prefix='object-review-browser-', ignore_cleanup_errors=True)
    log = open('/tmp/object-review-browser.log','w')
    proc = subprocess.Popen(['/home/jh_marc.kim/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome','--headless','--no-sandbox','--disable-dev-shm-usage','--no-first-run','--remote-debugging-port=0','--user-data-dir='+profile.name,'about:blank'],stdout=log,stderr=log)
    try:
        active = Path(profile.name)/'DevToolsActivePort'
        for _ in range(100):
            if active.exists():break
            await asyncio.sleep(.1)
        port=int(active.read_text().splitlines()[0])
        pages=json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list'))
        async with connect(next(p for p in pages if p['type']=='page' and p['url']=='about:blank')['webSocketDebuggerUrl'],max_size=20_000_000) as ws:
            seq=0;errors=[]
            async def send(method,params=None):
                nonlocal seq
                seq+=1; ident=seq
                await ws.send(json.dumps({'id':ident,'method':method,'params':params or {}}))
                while True:
                    result=json.loads(await ws.recv())
                    if result.get('method')=='Runtime.exceptionThrown':errors.append(result)
                    if result.get('id')==ident:
                        if 'error' in result:raise RuntimeError(result['error'])
                        return result.get('result',{})
            async def js(code):
                r=await send('Runtime.evaluate',{'expression':code,'returnByValue':True,'awaitPromise':True})
                if 'exceptionDetails' in r:raise RuntimeError(r['exceptionDetails'])
                return r['result'].get('value')
            await send('Page.enable');await send('Runtime.enable')
            await send('Emulation.setDeviceMetricsOverride',{'width':1500,'height':1050,'deviceScaleFactor':1,'mobile':False})
            path=Path('/home/jh_marc.kim/TestCase/anomaly_benchmarks/index.html')
            await send('Page.navigate',{'url':path.as_uri()})
            for _ in range(100):
                if await js("document.querySelectorAll('#files tr').length===18"):break
                await asyncio.sleep(.1)
            assert await js("document.querySelectorAll('#files tr').length") == 18
            ids=await js("cases.map(c=>c.id)")
            for sid in ids:
                await js("document.querySelector('[data-id=\""+sid+"\"] button').click()")
                assert await js("document.querySelector('#input-name').textContent") == sid+'.mp4'
            await js("document.querySelector('[data-id=\"synthetic-cup-1-disappear\"] button').click()")
            for _ in range(100):
                if await js("input.readyState>=2 && pair.readyState>=2 && Array.from(document.querySelectorAll('.evidence img')).every(i=>i.complete && i.naturalWidth>0)"):break
                await asyncio.sleep(.1)
            assert await js("input.readyState>=2 && pair.readyState>=2")
            assert await js("document.querySelector('#selected-status').textContent.includes('찾음')")
            assert await js("document.querySelectorAll('.candidate').length") >= 1
            await js("seek(2.9)");await asyncio.sleep(.2)
            assert await js("Math.abs(input.currentTime-pair.currentTime)<.06")
            await js("play()");await asyncio.sleep(.35)
            assert await js("!input.paused && !pair.paused")
            await js("document.querySelector('#pause').click();seek(2.9)");await asyncio.sleep(.2)
            assert await js("document.querySelector('#region').style.display==='block'")
            assert await js("Array.from(document.querySelectorAll('.evidence img')).every(i=>i.complete && i.naturalWidth>0)")
            shot=await send('Page.captureScreenshot',{'format':'png','captureBeyondViewport':False})
            Path('/tmp/fresh-object-review-desktop.png').write_bytes(base64.b64decode(shot['data']))
            for sid in ('synthetic-hand-2-disappear','synthetic-hand-2-area'):
                await js("document.querySelector('[data-id=\""+sid+"\"] button').click()")
                for _ in range(100):
                    if await js("input.readyState>=2 && pair.readyState>=2 && Array.from(document.querySelectorAll('.evidence img')).every(i=>i.complete && i.naturalWidth>0)"):break
                    await asyncio.sleep(.1)
                assert await js("input.readyState>=2 && pair.readyState>=2")
                assert await js("document.querySelector('#selected-status').textContent.includes('찾음')")
                assert await js("document.querySelector('#candidates').textContent.includes('3.10초')")
                assert await js("document.querySelector('#candidates').textContent.includes('2.97–3.00초')")
                assert await js("Array.from(document.querySelectorAll('.evidence img')).every(i=>i.complete && i.naturalWidth>0)")
            assert await js("document.querySelector('#candidates').textContent.includes('크기가')")
            assert await js("document.querySelector('#candidates').textContent.includes('종료 뒤 다시 찾은 외형')")
            assert await js("cases.filter(c=>c.result.includes('놓침')).length") == 0
            assert await js("cases.filter(c=>c.result.includes('변화 위치와 유형을 찾음')).length") == 8
            await js("document.querySelector('[data-id=\"synthetic-cup-1-position\"] button').click()")
            assert await js("document.querySelector('#selected-status').textContent.includes('찾음')")
            assert await js("document.querySelectorAll('.candidate').length") == 1
            for sid in ('synthetic-cup-1-position','synthetic-hand-2-position','synthetic-hand-2-aspect'):
                await js("document.querySelector('[data-id=\""+sid+"\"] button').click()")
                for _ in range(100):
                    if await js("input.readyState>=2 && pair.readyState>=2 && Array.from(document.querySelectorAll('.evidence img')).every(i=>i.complete && i.naturalWidth>0)"):break
                    await asyncio.sleep(.1)
                assert await js("input.readyState>=2 && pair.readyState>=2")
                assert await js("document.querySelector('#selected-status').textContent.includes('찾음')")
                assert await js("document.querySelector('#candidates').textContent.includes('처음에는 장면 전환 경계 또는 겹친 추적 기록')")
                assert await js("document.querySelector('#candidates').textContent.includes('배경은 유지')")
                assert await js("document.querySelector('#candidates').textContent.includes('종료 뒤 다시 찾은 외형')")
                assert await js("Array.from(document.querySelectorAll('.evidence img')).every(i=>i.complete && i.naturalWidth>0)")
            assert await js("document.querySelector('#candidates').textContent.includes('가로·세로 비율')")
            await js("document.querySelector('[data-id=\"synthetic-cup-1-exit\"] button').click()")
            for _ in range(100):
                if await js("input.readyState>=2 && pair.readyState>=2 && document.querySelectorAll('.motion-evidence img').length===3 && Array.from(document.querySelectorAll('.motion-evidence img')).every(i=>i.complete && i.naturalWidth>0)"):break
                await asyncio.sleep(.1)
            assert await js("document.querySelectorAll('.candidate').length") == 0
            assert await js("document.querySelectorAll('.motion-evidence img').length") == 3
            assert await js("Array.from(document.querySelectorAll('.motion-evidence img')).every(i=>i.complete && i.naturalWidth>0)")
            assert await js("cases.find(c=>c.id==='synthetic-cup-1-exit').observation.includes('13개 연속 프레임')")
            await js("document.querySelectorAll('.motion-evidence button')[2].click()")
            await asyncio.sleep(.3)
            assert await js("Math.abs(input.currentTime-2.3)<.06 && Math.abs(input.currentTime-pair.currentTime)<.06")
            assert await js("document.querySelector('#region').style.display==='none'")
            shot=await send('Page.captureScreenshot',{'format':'png','captureBeyondViewport':False})
            Path('/tmp/motion-object-review-desktop.png').write_bytes(base64.b64decode(shot['data']))
            await js("document.querySelector('[data-id=\"original-cup-1\"] button').click()")
            for _ in range(100):
                if await js("input.readyState>=2 && document.querySelectorAll('.switch-evidence img').length===4 && Array.from(document.querySelectorAll('.switch-evidence img')).every(i=>i.complete && i.naturalWidth>0)"):break
                await asyncio.sleep(.1)
            assert await js("document.querySelectorAll('.candidate').length") == 0
            assert await js("document.querySelectorAll('.switch-evidence img').length") == 4
            assert await js("Array.from(document.querySelectorAll('.switch-evidence img')).every(i=>i.complete && i.naturalWidth>0)")
            assert await js("cases.find(c=>c.id==='original-cup-1').observation.includes('각각 따로 유지')")
            assert await js("document.querySelector('#pair-player').hidden")
            await js("document.querySelectorAll('.switch-evidence button')[2].click()")
            await asyncio.sleep(.3)
            for _ in range(100):
                if await js("!input.seeking && input.readyState>=2"):break
                await asyncio.sleep(.1)
            assert await js("!input.seeking && input.readyState>=2")
            assert await js("Math.abs(input.currentTime-5.0666667)<.02")
            assert await js("document.querySelector('#region').style.display==='none'")
            shot=await send('Page.captureScreenshot',{'format':'png','captureBeyondViewport':False})
            Path('/tmp/switch-object-review-desktop.png').write_bytes(base64.b64decode(shot['data']))
            for sid in ('original-cup-1','original-hand-2'):
                await js("document.querySelector('[data-id=\""+sid+"\"] button').click()")
                assert await js("document.querySelector('#pair-player').hidden")
                assert await js("document.querySelector('#expected').textContent.includes('사람 검수:')")
                assert await js("document.querySelector('#selected-status').textContent.includes('사람 확인 정상')")
            await js("document.querySelector('[data-id=\"synthetic-hand-2-steady\"] button').click()")
            assert await js("document.querySelector('#no-pair').textContent.includes('자체가')")
            for label,count in [('합성 결함',8),('정상 대조',8),('원본',2)]:
                await js("document.querySelector('#filter').value="+json.dumps(label)+";document.querySelector('#filter').dispatchEvent(new Event('change'))")
                assert await js("document.querySelectorAll('#files tr').length") == count
            await send('Emulation.setDeviceMetricsOverride',{'width':390,'height':844,'deviceScaleFactor':1,'mobile':True})
            assert await js("document.documentElement.scrollWidth<=390")
            assert await js("cases.filter(c=>c.expected.startsWith('사람 검수:')).length")==8
            assert await js("cases.filter(c=>c.result.includes('오탐 1건')).length")==0
            for sid in ('synthetic-cup-1-steady','synthetic-cup-1-occlusion'):
                assert not await js("cases.find(c=>c.id==="+json.dumps(sid)+").result.includes('사람 확인')")
            assert not errors,errors
            print(json.dumps({'file_selection':18,'positive_filter':8,'control_filter':8,'original_filter':2,'paired_video_play_seek_pause':'passed','candidate_evidence':'passed','all_eight_defects_presented':'passed','human_normal_original_presentation':'passed','prior_onset_evidence':'passed','three_guard_recoveries_and_evidence':'passed','mobile_overflow':'none','continuous_motion_evidence_and_seek':'passed','human_normal_false_positives':0,'distinct_objects_evidence_and_seek':'passed','javascript_errors':len(errors)}))
    finally:
        proc.terminate();proc.wait(timeout=10);log.close();profile.cleanup()
asyncio.run(main())
