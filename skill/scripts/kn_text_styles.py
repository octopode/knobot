#!/usr/bin/env python3
"""Add paragraph-style variations (font, size, colour) to a Keynote deck, writing a NEW deck.

Keynote stores text formatting as styles in the document stylesheet: a text box's paragraphs
point at a paragraph style, and a direct override ("this box in red Helvetica 24") is an
anonymous *variation* of that style.  Keynote culls unused variations on save, so a deck cut
from a template keeps none of the template's colours.  This script adds new variations,
each copied from the paragraph style of an existing text box (found by its text) with the
given character properties set, so `kn_slide_text.py settext ... para_style=<id>` can apply
them (after a `declare` of the id on the slide).

Usage: kn_text_styles.py SRC.key DST.key SPEC.json  -> prints {key: style id} as JSON
SPEC.json: [{"key": "label_35978f", "like": "<text of a box whose paragraph style to vary>",
             "char": {"fontName": "Helvetica", "fontSize": 24.0, "bold": false,
                      "italic": false, "color": "#35978f"},
             "para": {"alignment": "TATvalue0"}},                  a new variation, or
            {"key": "italic", "named": "Italic"}, ...]           an existing named style

Touches only Index/DocumentStylesheet.iwa (new style archives; the stylesheet's style list,
parent -> children map and reference list) and Index/Metadata.iwa (lastObjectIdentifier);
every other member is copied byte-for-byte.  Run with the python of the conda env that has
keynote-parser (the keynote-files skill's KN_BIN).
"""
import copy
import json
import os
import sys
import warnings
import zipfile

warnings.filterwarnings("ignore")
from keynote_parser.codec import IWAFile

STYLESHEET, METADATA = "Index/DocumentStylesheet.iwa", "Index/Metadata.iwa"


def archives(doc):
    """{identifier: archive entry} of one decoded .iwa member."""
    return {str(a["header"]["identifier"]): a for ch in doc["chunks"] for a in ch["archives"]}


def rgb(hex_color):
    """'#35978f' -> Keynote colour message (sRGB, opaque)."""
    r, g, b = (int(hex_color.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return {"model": "rgb", "r": r, "g": g, "b": b, "a": 1.0, "rgbspace": "srgb"}


def char_properties(spec):
    """Spec character properties -> Keynote charProperties (colour also as the text fill,
    which is how Keynote itself writes a font colour)."""
    props = {k: v for k, v in spec.items() if k != "color"}
    if "color" in spec:
        props["fontColor"] = rgb(spec["color"])
        props["tsdFill"] = {"color": rgb(spec["color"])}
    return props


def main():
    src, dst, spec_path = sys.argv[1:4]
    if os.path.exists(dst):
        raise SystemExit(f"refusing to overwrite {dst}")
    spec = json.load(open(spec_path))
    with zipfile.ZipFile(src) as zf:
        docs = {n: IWAFile.from_buffer(zf.read(n), n).to_dict()
                for n in zf.namelist() if n.startswith("Index/") and n.endswith(".iwa")}

    # the paragraph style of each box named by `like`, wherever its storage lives
    para_style_of = {}
    for doc in docs.values():
        for a in archives(doc).values():
            o = (a.get("objects") or [{}])[0]
            if o.get("_pbtype") == "TSWP.StorageArchive" and o.get("text"):
                para_style_of[o["text"][0]] = o["tableParaStyle"]["entries"][0]["object"]["identifier"]

    sheet_doc = docs[STYLESHEET]
    sheet_arch = archives(sheet_doc)
    meta = docs[METADATA]["chunks"][0]["archives"][0]["objects"][0]
    sheet_entry = next(a for a in sheet_arch.values()
                       if a["objects"] and a["objects"][0].get("_pbtype") == "TSS.StylesheetArchive")
    sheet = sheet_entry["objects"][0]
    next_id = int(meta["lastObjectIdentifier"])
    new_ids = {}
    named = {a["objects"][0]["super"]["name"]: i for i, a in sheet_arch.items()
             if a["objects"] and a["objects"][0].get("super", {}).get("name")}
    for s in spec:
        if "named" in s:
            if s["named"] not in named:
                raise SystemExit(f"no style named {s['named']!r} in the stylesheet")
            new_ids[s["key"]] = named[s["named"]]
            continue
        like = next((sid for text, sid in para_style_of.items() if s["like"] in text), None)
        if like is None:
            raise SystemExit(f"no text box containing {s['like']!r}")
        base = sheet_arch[str(like)]
        next_id += 1
        ident = str(next_id)
        style = copy.deepcopy(base["objects"][0])
        style["super"]["isVariation"] = True
        style["super"].pop("name", None)
        style["super"].pop("styleIdentifier", None)
        if not base["objects"][0]["super"].get("isVariation"):      # vary the named style itself
            style["super"]["parent"] = {"identifier": str(like)}
        style["charProperties"] = {**style.get("charProperties", {}), **char_properties(s["char"])}
        style["paraProperties"] = {**style.get("paraProperties", {}), **s.get("para", {})}
        style["overrideCount"] = len(style["charProperties"]) + len(style.get("paraProperties", {}))
        header = copy.deepcopy(base["header"])
        header["identifier"] = ident
        refs = header["messageInfos"][0].setdefault("objectReferences", [])
        parent = style["super"]["parent"]["identifier"]
        if parent not in refs:
            refs.append(parent)
        sheet_doc["chunks"][0]["archives"].append({"header": header, "objects": [style]})

        # register with the stylesheet: style list, parent -> children map, reference list
        sheet["styles"].append({"identifier": ident})
        family = next((e for e in sheet["parentToChildrenStyleMap"]
                       if e["parent"]["identifier"] == parent), None)
        if family is None:
            sheet["parentToChildrenStyleMap"].append({"parent": {"identifier": parent},
                                                      "children": [{"identifier": ident}]})
        else:
            family["children"].append({"identifier": ident})
        sheet_entry["header"]["messageInfos"][0]["objectReferences"].append(ident)
        new_ids[s["key"]] = ident
    meta["lastObjectIdentifier"] = str(next_id)

    tmp = dst + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename in (STYLESHEET, METADATA):
                zout.writestr(item, IWAFile.from_dict(docs[item.filename]).to_buffer())
            else:
                zout.writestr(item, zin.read(item.filename))
    os.replace(tmp, dst)
    print(json.dumps(new_ids))


if __name__ == "__main__":
    main()
