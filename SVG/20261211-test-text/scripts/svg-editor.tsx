import { useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { Download, RotateCcw } from "lucide-react";
import { api } from "./api";
import "./svg-editor.css";

const NS = "http://www.w3.org/2000/svg";
type ElementInfo = { id: string; kind: "text" | "object"; label: string; text: string };
export type EditableScene = {
  url: string; download_url: string; width: number; height: number;
  view_box: [number, number, number, number]; elements: ElementInfo[]; text_count: number; object_count: number;
  warnings?: string[];
};
type Scene = EditableScene & { svg: string };
const FALLBACK_FONT = "CreativeStudio Korean";
let embeddedFont: Promise<{uri:string; license:string}> | undefined;
function exportFont() {
  if (!embeddedFont) embeddedFont = Promise.all([fetch("/fonts/noto-sans-kr-korean-400.woff2"),fetch("/fonts/OFL-NotoSansKR.txt")]).then(async ([font,license]) => {
    if (!font.ok || !license.ok) throw new Error("한글 폰트를 불러오지 못했습니다. 다시 다운로드해 주세요.");
    const uri = await new Promise<string>((resolve,reject) => {
      const reader = new FileReader(); reader.onload = () => resolve(String(reader.result)); reader.onerror = reject;
      void font.blob().then(blob => reader.readAsDataURL(blob)).catch(reject);
    });
    return {uri,license:await license.text()};
  }).catch(error => {embeddedFont = undefined; throw error;});
  return embeddedFont;
}
type Bounds = { x: number; y: number; width: number; height: number };
type Pixels = {data:Uint8ClampedArray; width:number; height:number; bounds:Bounds};
const errorMessage = (e: unknown) => e instanceof Error ? e.message : "편집 결과를 처리하지 못했습니다.";
function save(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob), link = document.createElement("a");
  link.href = url; link.download = filename; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function localPoint(node: SVGGraphicsElement, x: number, y: number) {
  const matrix = node.getScreenCTM();
  return matrix ? new DOMPoint(x, y).matrixTransform(matrix.inverse()) : new DOMPoint();
}
function bounds(node: SVGGraphicsElement, root: SVGSVGElement, localBounds?: Bounds): Bounds {
  const box = localBounds ?? node.getBBox(), screen = node.getScreenCTM(), rootScreen = root.getScreenCTM();
  if (!screen || !rootScreen) return box;
  const matrix = rootScreen.inverse().multiply(screen);
  const points = [[box.x, box.y], [box.x + box.width, box.y], [box.x, box.y + box.height], [box.x + box.width, box.y + box.height]].map(([x,y]) => new DOMPoint(x,y).matrixTransform(matrix));
  const xs = points.map(p => p.x), ys = points.map(p => p.y);
  return {x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys)};
}

function imageArea(leaf: SVGImageElement, pixels: Pixels) {
  const box = leaf.getBBox(), aspect = leaf.preserveAspectRatio.baseVal;
  let {width, height, x, y} = box;
  if (aspect.align !== SVGPreserveAspectRatio.SVG_PRESERVEASPECTRATIO_NONE) {
    const scale = aspect.meetOrSlice === SVGPreserveAspectRatio.SVG_MEETORSLICE_SLICE ? Math.max(width/pixels.width,height/pixels.height) : Math.min(width/pixels.width,height/pixels.height);
    width = pixels.width*scale; height = pixels.height*scale;
    const align = aspect.align-2; x += (box.width-width)*(align%3)/2; y += (box.height-height)*Math.floor(align/3)/2;
  }
  return {width,height,x,y};
}

// Prefix local fragment IDs so two mounted workspaces cannot share paints or clip paths.
function parse(svg: string) {
  const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
  if (doc.querySelector("parsererror") || doc.documentElement.localName !== "svg") throw new Error("편집 이미지를 읽지 못했습니다.");
  const root = document.importNode(doc.documentElement, true) as unknown as SVGSVGElement;
  // The API returns an allowlisted document; keep this guard at the DOM insertion boundary too.
  if (root.querySelector("script,foreignObject,style,animate,set,iframe")) throw new Error("지원하지 않는 SVG 요소입니다.");
  const prefix = `edit-${crypto.randomUUID()}-`;
  for (const node of [root, ...root.querySelectorAll("*")]) {
    for (const attr of [...node.attributes]) {
      if (/^on/i.test(attr.name)) throw new Error("지원하지 않는 SVG 속성입니다.");
      if (attr.localName === "href" && !attr.value.startsWith("#") && !(["image","feImage"].includes(node.localName) && /^data:image\/(png|jpeg|webp);base64,/.test(attr.value))) throw new Error("외부 SVG 리소스는 지원하지 않습니다.");
      if (attr.name === "id") node.setAttribute(attr.name, prefix + attr.value);
      else if (attr.value.startsWith("#") && attr.localName === "href") node.setAttribute(attr.name, "#" + prefix + attr.value.slice(1));
      else if (attr.value.includes("url(")) node.setAttribute(attr.name, attr.value.replace(/url\(\s*['"]?#([\w:.-]+)['"]?\s*\)/g, `url(#${prefix}$1)`));
    }
  }
  root.setAttribute("role", "img"); root.setAttribute("aria-label", "편집 가능한 이미지");
  return root;
}

export function SvgEditor({ scene: reference, visible = true }: { scene: EditableScene; visible?: boolean }) {
  const [scene, setScene] = useState<Scene | null>(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0), [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [values, setValues] = useState<Record<string,string>>({});
  const [outline, setOutline] = useState<Bounds | null>(null);
  const [exporting, setExporting] = useState(false);
  const host = useRef<HTMLDivElement>(null), stage = useRef<HTMLDivElement>(null);
  const root = useRef<SVGSVGElement | null>(null);
  const originals = useRef(new Map<string, SVGTextElement>());
  const offsets = useRef(new Map<string, {x:number; y:number}>());
  const alpha = useRef(new Map<SVGImageElement, Pixels>());
  const drag = useRef<{id:string; start:DOMPoint; x:number; y:number; pointer:number} | null>(null);
  const element = (id: string) => root.current?.querySelector<SVGGElement>(`[data-edit-id="${id}"]`) ?? null;
  const refresh = (id: string | null) => {
    const node = id && element(id);
    if (!node || !root.current) {setOutline(null); return;}
    const boxes = [...node.querySelectorAll<SVGGraphicsElement>("text,image,path,rect,circle,ellipse,line,polyline,polygon,use")].map(leaf => {
      const pixels = leaf instanceof SVGImageElement ? alpha.current.get(leaf) : null;
      if (!pixels || !(leaf instanceof SVGImageElement)) return bounds(leaf,root.current!);
      const area = imageArea(leaf,pixels), b = pixels.bounds;
      return bounds(leaf,root.current!,{x:area.x+b.x/pixels.width*area.width,y:area.y+b.y/pixels.height*area.height,width:b.width/pixels.width*area.width,height:b.height/pixels.height*area.height});
    });
    if (!boxes.length) {setOutline(null); return;}
    const x = Math.min(...boxes.map(b => b.x)), y = Math.min(...boxes.map(b => b.y));
    setOutline({x,y,width:Math.max(...boxes.map(b => b.x+b.width))-x,height:Math.max(...boxes.map(b => b.y+b.height))-y});
  };
  useEffect(() => {
    const controller = new AbortController(); setError(""); setScene(null);
    api<Scene>(reference.url, {signal:controller.signal}).then(setScene).catch(e => {if (!controller.signal.aborted) setError(errorMessage(e));});
    return () => controller.abort();
  }, [reference.url, reload]);
  useEffect(() => {
    if (!scene || !host.current) return;
    let active = true;
    try {
      const svg = parse(scene.svg); root.current = svg; host.current.replaceChildren(svg);
      // Resolve inherited families before adding a locally bundled Hangul fallback.
      const textNodes = [...svg.querySelectorAll<SVGTextElement>("text,tspan")];
      const families = textNodes.map(node => getComputedStyle(node).fontFamily);
      textNodes.forEach((node,index) => {
        const original = families[index].split(",").map(value => value.trim()).filter(value => !["sans-serif","serif","monospace","system-ui"].includes(value));
        node.setAttribute("font-family", [...original, `'${FALLBACK_FONT}'`, "sans-serif"].join(", "));
      });
      originals.current.clear(); offsets.current.clear(); alpha.current.clear(); drag.current = null;
      setSelected(null); setOutline(null); setValues(Object.fromEntries(scene.elements.filter(e => e.kind === "text").map(e => [e.id, e.text])));
      for (const item of scene.elements) {
        const text = element(item.id)?.querySelector("text");
        if (text) originals.current.set(item.id, text.cloneNode(true) as SVGTextElement);
      }
      // SVG raster plates may cover the full canvas. Hit-test their alpha, not their rectangle.
      for (const node of svg.querySelectorAll<SVGImageElement>("image")) {
        const image = new Image(); image.src = node.getAttribute("href") || "";
        void image.decode().then(() => {
          if (!active) return;
          const canvas = document.createElement("canvas"); canvas.width = image.naturalWidth; canvas.height = image.naturalHeight;
          const context = canvas.getContext("2d", {willReadFrequently:true})!; context.drawImage(image,0,0);
          const data = context.getImageData(0,0,canvas.width,canvas.height).data;
          let left = canvas.width, top = canvas.height, right = -1, bottom = -1;
          for (let y=0; y<canvas.height; y++) for (let x=0; x<canvas.width; x++) if (data[(y*canvas.width+x)*4+3]>32) {
            left = Math.min(left,x); top = Math.min(top,y); right = Math.max(right,x); bottom = Math.max(bottom,y);
          }
          alpha.current.set(node,{data,width:canvas.width,height:canvas.height,bounds:{x:left,y:top,width:Math.max(0,right-left+1),height:Math.max(0,bottom-top+1)}});
        }).catch(() => {if (active) setError("일부 레이어 이미지를 읽지 못했습니다.");});
      }
    } catch (e) { setError(errorMessage(e)); }
    return () => {active = false; root.current = null; host.current?.replaceChildren();};
  }, [scene, revision]);
  useEffect(() => {
    if (!visible) return;
    const frame = requestAnimationFrame(() => refresh(selected));
    const observer = new ResizeObserver(() => refresh(selected));
    if (stage.current) observer.observe(stage.current);
    return () => {cancelAnimationFrame(frame); observer.disconnect();};
  }, [visible, selected, scene, revision]);

  function hit(id: string, x:number, y:number) {
    const wrapper = element(id); if (!wrapper) return false;
    for (const leaf of wrapper.querySelectorAll<SVGGraphicsElement>("text,image,path,rect,circle,ellipse,line,polyline,polygon,use")) {
      const style = getComputedStyle(leaf);
      if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") continue;
      const point = localPoint(leaf,x,y);
      if (leaf instanceof SVGGeometryElement) {
        if ((style.fill !== "none" && leaf.isPointInFill(point)) || (style.stroke !== "none" && leaf.isPointInStroke(point))) return true;
        continue;
      }
      const box = leaf.getBBox();
      if (point.x < box.x || point.y < box.y || point.x > box.x + box.width || point.y > box.y + box.height) continue;
      if (leaf instanceof SVGImageElement) {
        const pixels = alpha.current.get(leaf); if (!pixels) continue;
        const {width,height,x:left,y:top} = imageArea(leaf,pixels);
        const px = Math.floor((point.x-left) / width * pixels.width), py = Math.floor((point.y-top) / height * pixels.height);
        if (px >= 0 && py >= 0 && px < pixels.width && py < pixels.height && pixels.data[(py*pixels.width+px)*4+3] > 32) return true;
      } else return true;
    }
    return false;
  }
  function choose(id: string | null) { setSelected(id); refresh(id); }
  function down(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || !scene) return;
    const item = [...scene.elements].reverse().find(e => hit(e.id,event.clientX,event.clientY));
    choose(item?.id ?? null); if (!item) return;
    const node = element(item.id)!, parent = node.parentElement as unknown as SVGGraphicsElement;
    const offset = offsets.current.get(item.id) || {x:0,y:0};
    drag.current = {id:item.id,start:localPoint(parent,event.clientX,event.clientY),...offset,pointer:event.pointerId};
    event.currentTarget.focus(); event.currentTarget.setPointerCapture(event.pointerId); event.preventDefault();
  }
  function move(id:string, x:number,y:number) {
    const node = element(id); if (!node) return;
    offsets.current.set(id,{x,y}); node.setAttribute("transform",`translate(${x} ${y})`); refresh(id);
  }
  function pointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    const current = drag.current; if (!current || current.pointer !== event.pointerId) return;
    const node = element(current.id); if (!node) return;
    const point = localPoint(node.parentElement as unknown as SVGGraphicsElement,event.clientX,event.clientY);
    move(current.id,current.x + point.x-current.start.x,current.y + point.y-current.start.y);
  }
  function edit(value: string) {
    if (!selected) return;
    const wrapper = element(selected), original = originals.current.get(selected); if (!wrapper || !original) return;
    const text = original.cloneNode(true) as SVGTextElement, first = text.querySelector("tspan");
    // Preserve the original first-line baseline and style when replacing styled runs.
    if (first) for (const attr of [...first.attributes]) {
      if (["x","y","dx","dy","fill","font-family","font-size","font-weight","font-style","letter-spacing"].includes(attr.name)) text.setAttribute(attr.name,attr.value);
    }
    text.removeAttribute("textLength"); text.removeAttribute("lengthAdjust"); text.replaceChildren();
    text.setAttributeNS("http://www.w3.org/XML/1998/namespace","xml:space","preserve");
    value.split("\n").forEach((line,index) => {
      const span = document.createElementNS(NS,"tspan"); span.textContent = line || "\u00a0";
      span.setAttribute("x",text.getAttribute("x") || "0");
      if (index) span.setAttribute("dy","1.2em");
      text.appendChild(span);
    });
    wrapper.querySelector("text")?.replaceWith(text);
    setValues(previous => ({...previous,[selected]:value})); refresh(selected);
  }
  async function serialized(raster = false) {
    if (!root.current || !scene) throw new Error("편집 이미지를 먼저 불러와 주세요.");
    const svg = root.current.cloneNode(true) as SVGSVGElement;
    svg.setAttribute("width",String(scene.width)); svg.setAttribute("height",String(scene.height));
    svg.removeAttribute("role"); svg.removeAttribute("aria-label");
    for (const node of svg.querySelectorAll("[data-edit-id]")) {node.removeAttribute("data-edit-id"); node.removeAttribute("data-edit-kind");}
    const font = await exportFont();
    const style = document.createElementNS(NS,"style");
    style.textContent = `@font-face {font-family:'${FALLBACK_FONT}';font-style:normal;font-weight:400;src:url('${font.uri}') format('woff2');}`;
    const license = document.createElementNS(NS,"metadata"); license.textContent = font.license;
    svg.prepend(license,style);
    let documentRoot = svg;
    if (raster) {
      // A probe outside the exported crop lets us wait for this SVG image's own
      // embedded font, which can load after HTMLImageElement.decode() resolves.
      const outer = document.createElementNS(NS,"svg");
      outer.setAttribute("width",String(scene.width)); outer.setAttribute("height",String(scene.height+32));
      outer.setAttribute("viewBox",`0 0 ${scene.width} ${scene.height+32}`);
      svg.setAttribute("x","0"); svg.setAttribute("y","0"); svg.setAttribute("overflow","hidden");
      const probe = document.createElementNS(NS,"text"); probe.textContent = "한";
      probe.setAttribute("x","0"); probe.setAttribute("y",String(scene.height+25));
      probe.setAttribute("font-family",`'${FALLBACK_FONT}'`); probe.setAttribute("font-size","24"); probe.setAttribute("fill","black");
      outer.append(svg,probe); documentRoot = outer;
    }
    return new Blob([new XMLSerializer().serializeToString(documentRoot)],{type:"image/svg+xml"});
  }
  async function download(format: "svg" | "png") {
    if (exporting || !scene) return;
    setExporting(true); setError("");
    try {
      await document.fonts.ready;
      const svg = await serialized(format === "png");
      if (format === "svg") save(svg,"CreativeStudio-edited.svg");
      else {
        const image = new Image();
        image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(await svg.text())}`;
        await image.decode();
        const probe = document.createElement("canvas"); probe.width = probe.height = 32;
        const probeContext = probe.getContext("2d",{willReadFrequently:true})!, deadline = performance.now()+5000;
        while (true) {
          probeContext.clearRect(0,0,32,32); probeContext.drawImage(image,0,scene.height,32,32,0,0,32,32);
          const pixels = probeContext.getImageData(0,0,32,32).data;
          if (pixels.some((value,index) => index%4 === 3 && value>32)) break;
          if (performance.now()>deadline) throw new Error("PNG의 텍스트 렌더링이 완료되지 않았습니다. 다시 다운로드해 주세요.");
          await new Promise(resolve => setTimeout(resolve,32));
        }
        const canvas = document.createElement("canvas"); canvas.width = scene.width; canvas.height = scene.height;
        canvas.getContext("2d")!.drawImage(image,0,0,scene.width,scene.height,0,0,scene.width,scene.height);
        const png = await new Promise<Blob>((resolve,reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("PNG를 저장하지 못했습니다.")),"image/png"));
        save(png,"CreativeStudio-edited.png");
      }
    } catch (e) {setError(errorMessage(e));} finally {setExporting(false);}
  }
  const selectedItem = scene?.elements.find(item => item.id === selected);
  return <div className="svg-editor">
    {!scene && !error && <p role="status">편집 이미지를 불러오고 있습니다…</p>}
    {error && <p role="alert" className="advanced-error">{error} {!scene && <button onClick={() => setReload(r => r+1)}>다시 불러오기</button>}</p>}
    {scene && <>
      {scene.warnings?.map(warning => <p key={warning} role="status" className="svg-help">{warning}</p>)}
      <p className="svg-help">{scene.text_count}개 텍스트 · {scene.object_count}개 객체. 텍스트를 선택하면 문구를 수정할 수 있습니다. 텍스트와 객체를 드래그해 이동하세요.</p>
      <div className="svg-edit-layout">
        <div ref={stage} className="svg-edit-stage checkerboard" style={{aspectRatio:`${scene.width} / ${scene.height}`}} tabIndex={0} role="group" aria-label="텍스트 및 객체 편집 영역"
          onPointerDown={down} onPointerMove={pointerMove} onPointerUp={() => {drag.current = null;}} onPointerCancel={() => {drag.current = null;}} onLostPointerCapture={() => {drag.current = null;}}
          onKeyDown={event => {
            if (!selected || !["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(event.key)) return;
            event.preventDefault(); const offset = offsets.current.get(selected) || {x:0,y:0}, step = event.shiftKey ? 1 : 10;
            move(selected, offset.x + (event.key === "ArrowLeft" ? -step : event.key === "ArrowRight" ? step : 0),offset.y + (event.key === "ArrowUp" ? -step : event.key === "ArrowDown" ? step : 0));
          }}>
          <div ref={host} className="svg-document" />
          <svg className="svg-selection" viewBox={scene.view_box.join(" ")} aria-hidden="true">
            {outline && <rect x={outline.x-3} y={outline.y-3} width={outline.width+6} height={outline.height+6} />}
          </svg>
        </div>
        <aside className="svg-properties">
          <h3>선택한 요소</h3>
          {selectedItem?.kind === "text" ? <label>텍스트 내용<textarea aria-label="선택한 텍스트 내용" value={values[selected!] ?? ""} onChange={event => edit(event.target.value)} maxLength={10000} rows={4} /><small>줄바꿈을 사용할 수 있습니다. 원본 폰트가 기기에 없으면 대체 폰트로 표시됩니다.</small></label> : <p>{selectedItem ? "객체를 드래그하거나 방향키로 이동할 수 있습니다." : "이미지 또는 아래 목록에서 요소를 선택해 주세요."}</p>}
          {!scene.text_count && <p>편집 가능한 텍스트가 없습니다. 글자가 이미지로 반환된 경우 다시 분리해야 합니다.</p>}
          <div className="svg-element-list" aria-label="편집 요소 목록">{scene.elements.map(item => <button key={item.id} aria-pressed={selected === item.id} onClick={() => choose(item.id)}>{item.kind === "text" ? "텍스트" : "객체"} · {item.kind === "text" ? values[item.id] || "빈 텍스트" : item.label}</button>)}</div>
        </aside>
      </div>
      <div className="svg-actions"><button onClick={() => {setError(""); setRevision(n => n+1);}}><RotateCcw size={16} />편집 초기화</button><button disabled={exporting} onClick={() => void download("svg")}><Download size={16} />SVG 다운로드</button><button disabled={exporting} onClick={() => void download("png")}><Download size={16} />PNG 다운로드</button></div>
      <p className="svg-help">편집 내용은 이 화면에서 유지됩니다. 새 이미지로 작업하거나 페이지를 새로고침하기 전에 다운로드해 주세요.</p>
    </>}
  </div>;
}
