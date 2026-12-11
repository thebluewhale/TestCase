"""A small, inert SVG vocabulary for the selectable image editor."""

import base64
import copy
import io
import math
import re
import uuid
from xml.etree import ElementTree as ET

from PIL import Image

from .storage import atomic_write

SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG)
TAGS = {
    "svg",
    "g",
    "defs",
    "title",
    "desc",
    "image",
    "text",
    "tspan",
    "textPath",
    "path",
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "use",
    "clipPath",
    "mask",
    "linearGradient",
    "radialGradient",
    "stop",
    "pattern",
    "filter",
    "feGaussianBlur",
    "feOffset",
    "feFlood",
    "feComposite",
    "feBlend",
    "feColorMatrix",
    "feMerge",
    "feMergeNode",
    "feDropShadow",
    "feImage",
    "feComponentTransfer",
    "feFuncR",
    "feFuncG",
    "feFuncB",
    "feFuncA",
    "feDisplacementMap",
}
DRAWABLE = {"image", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "use"}
STYLES = {
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-opacity",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-dasharray",
    "stroke-dashoffset",
    "stroke-miterlimit",
    "opacity",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "font-stretch",
    "text-anchor",
    "dominant-baseline",
    "alignment-baseline",
    "letter-spacing",
    "word-spacing",
    "text-decoration",
    "paint-order",
    "color",
    "clip-path",
    "clip-rule",
    "mask",
    "filter",
    "display",
    "visibility",
    "stop-color",
    "stop-opacity",
    "flood-color",
    "flood-opacity",
    "color-interpolation-filters",
    "vector-effect",
    "mask-type",
}
ATTRS = STYLES | {
    "id",
    "{http://www.w3.org/XML/1998/namespace}space",
    "x",
    "y",
    "x1",
    "y1",
    "x2",
    "y2",
    "dx",
    "dy",
    "cx",
    "cy",
    "r",
    "rx",
    "ry",
    "width",
    "height",
    "viewBox",
    "preserveAspectRatio",
    "transform",
    "d",
    "points",
    "textLength",
    "lengthAdjust",
    "rotate",
    "startOffset",
    "method",
    "spacing",
    "gradientUnits",
    "gradientTransform",
    "spreadMethod",
    "offset",
    "fx",
    "fy",
    "fr",
    "clipPathUnits",
    "maskUnits",
    "maskContentUnits",
    "patternUnits",
    "patternContentUnits",
    "patternTransform",
    "filterUnits",
    "primitiveUnits",
    "in",
    "in2",
    "result",
    "stdDeviation",
    "operator",
    "k1",
    "k2",
    "k3",
    "k4",
    "mode",
    "type",
    "values",
    "tableValues",
    "slope",
    "intercept",
    "amplitude",
    "exponent",
    "scale",
    "xChannelSelector",
    "yChannelSelector",
    "edgeMode",
}
FORMAT_VERSION = 2
REF_VALUE = re.compile(r"url\(\s*['\"]?(#[A-Za-z_][\w:.-]*)['\"]?\s*\)", re.IGNORECASE)
BACKGROUND = re.compile(r"(?:^|[_\s-])(background|backdrop|bg)(?:$|[_\s-])", re.IGNORECASE)
SELECT_PROMPT = (
    "Convert this image into a self-contained editable layered SVG. Preserve the original "
    "composition, aspect ratio and appearance. Return one opaque inpainted background group "
    "with id='background' with all foreground objects and text removed, separate movable "
    "foreground object groups with descriptive IDs, and live editable SVG text elements "
    "for every visible word. Keep the exact original wording and language, positions, "
    "font styles and colors. Do not outline text or bake it into raster plates. Use separate "
    "text elements for independent captions, and tspans for lines of the same caption. "
    "Embed raster plates as PNG data URIs. Use inline presentation attributes for appearance. "
    "Return the editable SVG together with the composite PNG preview."
)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def number(value, fallback=0):
    try:
        result = float(str(value).removesuffix("px"))
        return result if math.isfinite(result) else fallback
    except (TypeError, ValueError):
        return fallback


def safe_value(value):
    if len(value) > 200_000 or re.search(
        r"[\\<>@]|(?:javascript|https?|data):", value, re.IGNORECASE
    ):
        return False
    # All paint/clip/filter references must stay within this SVG document.
    remainder = REF_VALUE.sub("", value)
    return not re.search(r"url\s*\(", remainder, re.IGNORECASE)


def declarations(style):
    result = {}
    for declaration in style.split(";"):
        key, sep, value = declaration.partition(":")
        key, value = key.strip(), value.strip()
        if sep and key in STYLES and safe_value(value):
            result[key] = value
    return result


def text_content(node):
    """Keep positioned tspan lines as newlines while preserving inline text runs."""

    def whitespace(value):
        # XML pretty-print indentation is not visible text. SVG's default
        # whitespace processing collapses it; positioned tspans supply newlines.
        if value and not value.strip() and ("\n" in value or "\r" in value):
            return ""
        return re.sub(r"[\t\r\n ]+", " ", value or "")

    pieces = [whitespace(node.text)]
    last_y = node.get("y")
    for child in node:
        if local(child.tag) == "tspan":
            y = child.get("y")
            dy = re.match(r"[-+]?\d*\.?\d+", child.get("dy", "0"))
            new_line = (y is not None and last_y is not None and y != last_y) or (
                dy is not None and float(dy[0]) != 0
            )
            if new_line and "".join(pieces).strip():
                pieces.append("\n")
            last_y = y if y is not None else last_y
        pieces.append(text_content(child))
        pieces.append(whitespace(child.tail))
    return "".join(pieces)


def prepare_svg(data, *, repair_legacy=False):
    if not data or len(data) > 128 * 1024 * 1024:
        raise ValueError("편집 가능한 SVG가 비어 있거나 너무 큽니다.")
    try:
        source = data.decode("utf-8-sig")
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", source, re.IGNORECASE):
            raise ValueError("외부 문서 선언이 있는 SVG는 지원하지 않습니다.")
        root = ET.fromstring(source)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("편집 가능한 SVG를 읽지 못했습니다.") from error
    if root.tag not in {"svg", f"{{{SVG}}}svg"}:
        raise ValueError("SVG 형식이 아닙니다.")
    nodes = list(root.iter())
    if len(nodes) > 5000:
        raise ValueError("편집 요소가 너무 많은 SVG입니다.")
    if any(local(node.tag).startswith("fe") and local(node.tag) not in TAGS for node in nodes):
        raise ValueError("지원하지 않는 SVG 효과가 포함되어 있습니다. 다시 생성해 주세요.")
    raw_box = re.split(r"[\s,]+", root.get("viewBox", "").strip())
    box = (
        [number(v, float("nan")) for v in raw_box]
        if len(raw_box) == 4
        else [0, 0, number(root.get("width")), number(root.get("height"))]
    )
    if len(box) != 4 or not all(math.isfinite(v) for v in box) or min(box[2:]) <= 0:
        raise ValueError("SVG 캔버스 크기를 확인하지 못했습니다.")
    width, height = (
        round(number(root.get(key), box[i])) for key, i in [("width", 2), ("height", 3)]
    )
    if min(width, height) < 1 or max(width, height) > 16384 or width * height > 2048**2:
        raise ValueError("편집 SVG는 최대 2K 캔버스를 지원합니다.")
    # Resolve simple generated class/id rules into presentation attributes. Never insert CSS.
    rules = []
    for node in nodes:
        if local(node.tag) == "style":
            for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", node.text or ""):
                for selector in selectors.split(","):
                    selector = selector.strip()
                    if re.fullmatch(r"[.#]?[A-Za-z_][\w-]*", selector):
                        rules.append(
                            (
                                2
                                if selector.startswith("#")
                                else 1
                                if selector.startswith(".")
                                else 0,
                                selector,
                                declarations(body),
                            )
                        )
    rules.sort(key=lambda rule: rule[0])
    ids = set()
    image_opaque = {}

    def clean(node, depth=0):
        if depth > 64:
            raise ValueError("SVG 요소의 중첩이 너무 깊습니다.")
        tag = local(node.tag)
        if tag not in TAGS or ("}" in node.tag and not node.tag.startswith(f"{{{SVG}}}")):
            return False
        attributes = dict(node.attrib)
        for _, selector, props in rules:
            if (
                selector == tag
                or selector == "#" + node.get("id", "")
                or (selector.startswith(".") and selector[1:] in node.get("class", "").split())
            ):
                attributes.update(props)
        attributes.update(declarations(node.get("style", "")))
        node.attrib.clear()
        node.tag = f"{{{SVG}}}{tag}"
        for key, value in attributes.items():
            if key in {"href", f"{{{XLINK}}}href"}:
                if value.startswith("#") and re.fullmatch(r"#[A-Za-z_][\w:.-]*", value):
                    node.set("href", value)
                elif tag in {"image", "feImage"}:
                    match = re.fullmatch(
                        r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=\s]+)", value
                    )
                    if not match:
                        raise ValueError("외부 이미지를 참조하는 SVG는 지원하지 않습니다.")
                    try:
                        image_data = base64.b64decode(re.sub(r"\s", "", match[2]), validate=True)
                        if len(image_data) > 32 * 1024 * 1024:
                            raise ValueError()
                        with Image.open(io.BytesIO(image_data)) as image:
                            if image.width * image.height > 2048**2 or image.format not in {
                                "PNG",
                                "JPEG",
                                "WEBP",
                            }:
                                raise ValueError()
                            image_opaque[id(node)] = image.convert("RGBA").getchannel(
                                "A"
                            ).getextrema() == (255, 255)
                    except Exception as error:
                        raise ValueError("SVG 안의 이미지 데이터를 확인하지 못했습니다.") from error
                    node.set(
                        "href",
                        f"data:image/{match[1]};base64," + base64.b64encode(image_data).decode(),
                    )
                continue
            if key not in ATTRS or not safe_value(value):
                continue
            if key == "id":
                if not re.fullmatch(r"[A-Za-z_][\w:.-]{0,100}", value) or value in ids:
                    continue
                ids.add(value)
            node.set(key, value)
        for child in list(node):
            if not clean(child, depth + 1):
                node.remove(child)
        return True

    clean(root)
    warnings = []
    # Filter inputs form a sequential graph. Silently dropping primitives can
    # make a normal/depth-map intermediate cover the actual artwork (blue bottles).
    broken_filters = set()
    for node in root.iter(f"{{{SVG}}}filter"):
        available = {
            "SourceGraphic",
            "SourceAlpha",
            "BackgroundImage",
            "BackgroundAlpha",
            "FillPaint",
            "StrokePaint",
        }
        broken = False
        for primitive in node:
            for part in primitive.iter():
                if any(part.get(key) and part.get(key) not in available for key in ("in", "in2")):
                    broken = True
            if local(primitive.tag) == "feImage" and not primitive.get("href"):
                broken = True
            if primitive.get("result"):
                available.add(primitive.get("result"))
        if broken:
            if not repair_legacy:
                raise ValueError("SVG 효과의 연결 정보가 누락되었습니다. 다시 생성해 주세요.")
            broken_filters.add(node.get("id"))
    if broken_filters:
        # Old jobs no longer contain the removed primitives. Keep their plates
        # and editable text, bypass only damaged effects, and disclose the loss.
        for node in root.iter():
            if any(
                match[1][1:] in broken_filters
                for match in REF_VALUE.finditer(node.get("filter", ""))
            ):
                node.attrib.pop("filter", None)
        for parent in root.iter():
            for node in list(parent):
                if local(node.tag) == "filter" and node.get("id") in broken_filters:
                    parent.remove(node)
        warnings.append(
            "이전 작업의 손상된 입체 효과를 제외하고 이미지와 텍스트를 복구했습니다. "
            "글자의 곡면 왜곡·음영은 원래 미리보기와 다를 수 있습니다."
        )

    # Materialize local <use> instances so text in <defs> can be edited and
    # raster objects can be hit-tested by alpha. Keep the original definitions
    # for filter/paint references, and isolate each instance's IDs.
    definitions = {node.get("id"): node for node in root.iter() if node.get("id")}
    expanded = 0
    expanded_bytes = len(data)
    serial = 0

    def expand(parent, chain=()):
        nonlocal expanded, expanded_bytes, serial
        for child in list(parent):
            tag = local(child.tag)
            if tag in {"defs", "filter", "mask", "clipPath", "pattern"}:
                continue
            if tag != "use":
                expand(child, chain)
                continue
            target_id = child.get("href", "").removeprefix("#")
            target = definitions.get(target_id)
            if target is None or target_id in chain or len(chain) >= 32:
                raise ValueError("SVG 객체 참조가 누락되었거나 순환합니다.")
            if local(target.tag) not in DRAWABLE | {"g", "text"}:
                raise ValueError("지원하지 않는 SVG 객체 참조입니다.")
            expanded += sum(1 for _ in target.iter())
            expanded_bytes += sum(
                len(value) for node in target.iter() for value in node.attrib.values()
            )
            if expanded > 5000:
                raise ValueError("SVG 참조 요소가 너무 많습니다.")
            if expanded_bytes > 128 * 1024 * 1024:
                raise ValueError("SVG 참조 이미지 데이터가 너무 큽니다.")
            instance = copy.deepcopy(target)
            serial += 1
            rename = {}
            for original, clone in zip(target.iter(), instance.iter()):
                if id(original) in image_opaque:
                    image_opaque[id(clone)] = image_opaque[id(original)]
                if clone.get("id"):
                    original_id = clone.get("id")
                    candidate = f"instance-{serial}-{original_id}"
                    while candidate in ids:
                        candidate = "i-" + candidate
                    ids.add(candidate)
                    rename[original_id] = candidate
                    clone.set("id", candidate)
            for node in instance.iter():
                for key, value in list(node.attrib.items()):
                    if key == "href" and value.startswith("#") and value[1:] in rename:
                        node.set(key, "#" + rename[value[1:]])
                    elif "url(" in value:
                        node.set(
                            key,
                            REF_VALUE.sub(
                                lambda m, mapping=rename: (
                                    f"url(#{mapping.get(m[1][1:], m[1][1:])})"
                                ),
                                value,
                            ),
                        )
            child.tag = f"{{{SVG}}}g"
            child.attrib.pop("href", None)
            x, y = child.attrib.pop("x", "0"), child.attrib.pop("y", "0")
            offset = ET.SubElement(
                child, f"{{{SVG}}}g", {"transform": f"translate({number(x)} {number(y)})"}
            )
            offset.append(instance)
            # Expanded nested references now use the isolated instance IDs.
            definitions.update({n.get("id"): n for n in instance.iter() if n.get("id")})
            expand(child, (*chain, target_id))

    expand(root)
    # Expanded raster instances otherwise duplicate large base64 plates in
    # <defs>, slowing both the editor and PNG export. Retain only definitions
    # referenced by remaining hrefs/paint/filter attributes (including nested IDs).
    while True:
        referenced = set()
        for node in root.iter():
            href = node.get("href", "")
            if href.startswith("#"):
                referenced.add(href[1:])
            for value in node.attrib.values():
                if "url(" in value:
                    referenced.update(m[1][1:] for m in REF_VALUE.finditer(value))
        removed = False
        for definitions_node in root.iter(f"{{{SVG}}}defs"):
            for child in list(definitions_node):
                child_ids = {node.get("id") for node in child.iter() if node.get("id")}
                if child_ids and not child_ids & referenced:
                    definitions_node.remove(child)
                    removed = True
        if not removed:
            break
    root.set("width", str(width))
    root.set("height", str(height))
    root.set("viewBox", " ".join(str(v) for v in box))
    root.set("preserveAspectRatio", "xMidYMid meet")
    root.attrib.pop("transform", None)
    elements = []
    seen_background = False

    def full_background(node):
        if local(node.tag) not in {"rect", "image"}:
            return False
        covers = (
            number(node.get("width")) >= box[2]
            and number(node.get("height")) >= box[3]
            and number(node.get("x")) <= box[0]
            and number(node.get("y")) <= box[1]
        )
        return covers and (local(node.tag) == "rect" or image_opaque.get(id(node), False))

    def select(parent, background=False):
        nonlocal seen_background
        for child in list(parent):
            tag = local(child.tag)
            if tag in {"defs", "title", "desc", "clipPath", "mask", "filter", "pattern"}:
                continue
            named_background = bool(BACKGROUND.search(child.get("id", "")))
            is_background = (
                background or named_background or (not seen_background and full_background(child))
            )
            if is_background:
                seen_background = True
            if tag == "text":
                kind = "text"
            elif is_background:
                if tag == "g":
                    select(child, True)
                continue
            elif tag == "g":
                has_text = any(local(e.tag) == "text" for e in child.iter())
                groups = [e for e in child if local(e.tag) == "g"]
                if has_text or len(groups) > 1:
                    select(child)
                    continue
                if not any(local(e.tag) in DRAWABLE for e in child.iter()):
                    continue
                # A background plate may be wrapped in an unnamed group.
                painted = [e for e in child.iter() if local(e.tag) in DRAWABLE]
                if not seen_background and painted and all(full_background(e) for e in painted):
                    seen_background = True
                    continue
                kind = "object"
            elif tag in DRAWABLE:
                kind = "object"
            else:
                continue
            if len(elements) >= 200:
                raise ValueError("편집 요소가 너무 많습니다. 더 단순한 이미지를 사용해 주세요.")
            value = text_content(child).strip() if kind == "text" else ""
            if kind == "text" and not value:
                continue
            edit_id = f"element-{len(elements) + 1}"
            label = (
                value[:48]
                if kind == "text"
                else child.get("id", f"객체 {sum(e['kind'] == 'object' for e in elements) + 1}")
            )
            wrapper = ET.Element(f"{{{SVG}}}g", {"data-edit-id": edit_id, "data-edit-kind": kind})
            position = list(parent).index(child)
            parent.remove(child)
            wrapper.append(child)
            parent.insert(position, wrapper)
            elements.append({"id": edit_id, "kind": kind, "label": label, "text": value})

    select(root)
    if not elements:
        raise ValueError("편집할 텍스트나 객체가 분리되지 않았습니다. 다시 시도해 주세요.")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), {
        "format_version": FORMAT_VERSION,
        "warnings": warnings,
        "width": width,
        "height": height,
        "view_box": box,
        "elements": elements,
        "text_count": sum(e["kind"] == "text" for e in elements),
        "object_count": sum(e["kind"] == "object" for e in elements),
    }


def save_scene(store, job_id, data, metadata):
    uuid.UUID(job_id)
    path = store.root / "editable-images" / job_id / "scene.svg"
    atomic_write(path, data)
    return {
        **metadata,
        "url": f"/api/advanced-images/jobs/{job_id}/scene",
        "download_url": f"/api/advanced-images/jobs/{job_id}/scene.svg",
    }


def scene_path(store, job_id):
    uuid.UUID(job_id)
    return store.root / "editable-images" / job_id / "scene.svg"
