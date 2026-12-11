from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from pathlib import Path
import json,shutil
root=Path('/home/jh_marc.kim/TestCase/SVG/20261211-test-text')
m=json.loads((root/'scene-metadata.json').read_text());m.update(url='/api/advanced-images/jobs/curvature-test/scene',download_url='/api/advanced-images/jobs/curvature-test/scene.svg',svg=(root/'processed.svg').read_text())
p=Path('/tmp/svg-curvature-scene.json');p.write_text(json.dumps(m,ensure_ascii=False));del m
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  if self.path!='/api/advanced-images/jobs/curvature-test/scene':self.send_error(404);return
  self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(p.stat().st_size));self.end_headers()
  with p.open('rb') as f:shutil.copyfileobj(f,self.wfile)
ThreadingHTTPServer(('127.0.0.1',8000),Handler).serve_forever()
